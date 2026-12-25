import io
import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .policy import safe_path

IMAGE = "ai-factory-fixture:local"
ARCHITECTURE = "ai-factory-architecture:local"
CODEX_VOLUME = "ai-factory-codex-home"
CODEX_HOME = f"type=volume,src={CODEX_VOLUME},dst=/home/node"
CLAUDE = "ai-factory-claude:local"
CLAUDE_VOLUME = "ai-factory-claude-home"
CLAUDE_HOME = f"type=volume,src={CLAUDE_VOLUME},dst=/home/node"
# Image and login volume stay separate per provider.
WORKERS = {"codex": (ARCHITECTURE, CODEX_HOME), "claude": (CLAUDE, CLAUDE_HOME)}
LIMIT = 8 * 1024 * 1024


def docker(*args, data=None, output=None):
    command = ["docker", *args]
    if not shutil.which("docker"):
        raise RuntimeError("Docker-CLI fehlt")
    try:
        proc = subprocess.run(command, input=data, stdout=output or subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Docker-Zeitlimit überschritten") from None
    if proc.returncode:
        error = proc.stderr.lower()
        if b"permission denied" in error or b"password" in error:
            raise RuntimeError("Docker-Zugriff auf Socket verweigert")
        if b"no such image" in error or b"unable to find image" in error:
            raise RuntimeError("Docker-Image fehlt. Build siehe docs/OPERATIONS.md.")
        if b"no such container" in error or b"no such object" in error:
            raise FileNotFoundError("Container verschwunden")
        raise RuntimeError(f"Docker {args[0]} fehlgeschlagen. Daemon und Kontext prüfen.")
    return (proc.stdout or b"").decode().strip()


def doctor(providers=False):
    tools = {name: shutil.which(name) for name in ("git", "gh", "python3", "docker",
                                                  "codex", "claude")}
    report = {"tools": tools, "ready": False}
    try:
        report["context"] = docker("context", "show")
        report["server"] = docker("version", "--format", "{{.Server.Version}}")
        docker("image", "inspect", IMAGE, "--format", "{{.Id}}")
        report["ready"] = True
        if providers:
            from .providers import cli
            report["providers"] = {name: cli.probe(name) for name in cli.VERSIONS}
            report["ready"] = all(item["available"] for item in report["providers"].values())
    except (RuntimeError, FileNotFoundError) as exc:
        report["ready"] = False
        report["error"] = str(exc) if isinstance(exc, RuntimeError) else "Fixture-Image fehlt"
    return report


def create(run_id, timeout, provider="fake", mode="fixture"):
    if provider == "fake":
        worker = ["--network=none", "--user=10001:10001", IMAGE]
    else:
        image, home = WORKERS[provider]
        worker = ["--network=bridge", "--user=1000:1000", "--mount", home, image]
    return docker("create", "--pull=never", "--name", "factory-" + run_id,
                  "--label", f"ai-factory.mode={mode}", "--label", "ai-factory.run=" + run_id,
                  "--cap-drop=ALL", "--security-opt=no-new-privileges",
                  "--cpus=2", "--memory=2g", "--pids-limit=256",
                  "--log-driver=json-file", "--log-opt=max-size=1m", "--log-opt=max-file=1",
                  *worker, str(timeout))


def start(cid, source):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        def readable(entry):
            entry.mode = 0o755 if entry.isdir() else 0o644
            return entry

        for path in source.iterdir():
            archive.add(path, arcname=path.name, filter=readable)
    docker("cp", "-", cid + ":/input/", data=buffer.getvalue())
    docker("start", cid)


def inspect(cid, run_id, mode="fixture"):
    info = json.loads(docker("inspect", "--type=container", "--format", "{{json .}}", cid))
    labels = info["Config"]["Labels"]
    if labels.get("ai-factory.run") != run_id or labels.get("ai-factory.mode") != mode:
        raise RuntimeError("Container-Identität stimmt nicht überein")
    return info["State"]


def logs(cid):
    lines = docker("logs", "--tail=20", cid).splitlines()
    return "\n".join(line for line in lines if line in {
        "fixture started", "fixture finished", "fixture failed",
        "codex profile verified", "codex finished",
        "claude profile verified", "claude finished"
    })


def stop(cid):
    docker("stop", "--timeout=2", cid)


def remove(cid):
    docker("rm", cid)


def collect(cid, target):
    with tempfile.TemporaryFile() as output:
        docker("cp", cid + ":/job/.", "-", output=output)
        if output.tell() > LIMIT:
            raise ValueError("Ausgabe zu groß")
        output.seek(0)
        unpack(output, target)


def unpack(stream, target):
    seen = set()
    size = 0
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for entry in archive:
            name = entry.name.removeprefix("./")
            if name in ("", ".") and entry.isdir():
                continue
            safe_path(name)
            if (name in seen or len(seen) >= 500 or entry.mode & 0o7000
                    or name.split("/")[0] not in ("tree", "result.json")):
                raise ValueError("Unerwarteter Archivinhalt")
            seen.add(name)
            dest = target / name
            if entry.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif entry.isfile() and not entry.issparse() and not entry.mode & 0o111:
                size += entry.size
                if size > LIMIT:
                    raise ValueError("Ausgabe zu groß")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as file:
                    shutil.copyfileobj(archive.extractfile(entry), file)
                dest.chmod(entry.mode & 0o777)
            else:
                raise ValueError("Link oder Dateityp unzulässig")
    if not (target / "tree").is_dir() or not (target / "result.json").is_file():
        raise ValueError("Ergebnis fehlt")


def backend(run):
    """Select the frozen job adapter. Only historical document jobs may omit backend."""
    kind = run.get("backend", "docker")
    if run["mode"] == "github" and (run["role"] == "coding" or kind == "sbx"):
        if kind != "sbx" or run["role"] not in ("coding", "architecture"):
            raise ValueError("Scheduled Coding requires sbx")
        from .coding import SandboxJob
        return SandboxJob(run)
    if kind != "docker":
        raise ValueError("Unknown or incompatible worker backend")
    return DockerJob(run)


class DockerJob:
    """One container per job. start transfers inputs before invoking the entry point."""
    def __init__(self, run):
        self.run = run
        self.cid = run.get("container") or "factory-" + run["id"]

    def ready(self):
        if self.run["profile"]["provider"] != "fake":
            from .providers import cli
            cli.verify(self.run["profile"])

    def create(self):
        r = self.run
        self.cid = create(r["id"], r["timeout"], provider=r["profile"]["provider"], mode=r["mode"])
        return self.cid

    def start(self, source):
        start(self.cid, source)

    def inspect(self):
        return inspect(self.cid, self.run["id"], self.run["mode"])

    def cancel(self):
        stop(self.cid)

    def collect(self, output):
        if not output.exists():
            with tempfile.TemporaryDirectory(dir=output.parent) as temp:
                stage = Path(temp) / "output"
                stage.mkdir()
                collect(self.cid, stage)
                stage.rename(output)

    def cleanup(self):
        remove(self.cid)
