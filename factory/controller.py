"""Trusted subscription client. Only framed messages cross the VM boundary."""
import contextlib
import json
import os
import re
import subprocess
import time
import uuid

from . import relay, runtime
from .providers import cli


class ProviderExit(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(cli.ERRORS.get(code, "Provider exited without a verified response"))


def check_host(settings):
    endpoint = runtime.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if os.getenv("DOCKER_HOST") or endpoint != "unix:///var/run/docker.sock":
        raise ValueError("Local default Docker engine required for provider")
    image = settings.get("provider_image", "")
    if not isinstance(image, str) or not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ValueError("Pin the reviewed provider image ID")
    if runtime.docker("image","inspect","--format","{{.Id}}",image) != image:
        raise ValueError("Provider image mismatch")
    if runtime.docker("volume","inspect","--format","{{.Name}}",runtime.CODEX_VOLUME) != runtime.CODEX_VOLUME:
        raise ValueError("Unexpected provider volume")


def owned(run):
    name = "bf-provider-" + run["id"]
    try:
        # Docker inspect can also resolve names. Mutations use only the immutable ID.
        info = json.loads(runtime.docker("inspect","--type=container","--format","{{json .}}",name))
    except FileNotFoundError:
        return None
    labels = info["Config"]["Labels"]
    if (info["Name"] != "/"+name or labels.get("ai-factory.run") != run["id"]
            or labels.get("ai-factory.owner") != run["owner_key"]
            or info["Image"] != run["sbx"]["provider_image"]):
        raise RuntimeError("Foreign provider container")
    return info


def cleanup(run):
    info = owned(run)
    if info:
        if info["State"]["Running"]:
            runtime.stop(info["Id"])
        runtime.remove(info["Id"])


def validate(info):
    host = info["HostConfig"]
    mounts = info["Mounts"]
    if (host["NetworkMode"] != "none" or host["Privileged"] or not host["ReadonlyRootfs"]
            or info["Config"]["User"] != "1000:1000" or "ALL" not in host["CapDrop"]
            or len(mounts) != 1 or mounts[0]["Type"] != "volume" or mounts[0]["RW"]
            or mounts[0]["Destination"] != "/home/node"
            or mounts[0]["Name"] != runtime.CODEX_VOLUME):
        raise ValueError("Unsafe provider container")


def exchange(proc, frame):
    data = json.dumps(frame).encode()
    if len(data) > 1024**2:
        raise ValueError("Provider input too large")
    proc.stdin.write(data+b"\n")
    proc.stdin.flush()
    reply = proc.stdout.readline(65538)
    if not reply:
        raise ProviderExit(proc.wait(timeout=5))
    if len(reply)>65537 or not reply.endswith(b"\n"):
        raise ValueError("Provider output too large")
    return json.loads(reply)


@contextlib.contextmanager
def session(run):
    check_host(run["sbx"])
    if owned(run):
        raise RuntimeError("Provider launch already recorded")
    cid = runtime.docker(
        "create", "-i", "--name", "bf-provider-"+run["id"], "--pull=never",
        "--label", "ai-factory.run="+run["id"], "--label", "ai-factory.owner="+run["owner_key"],
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=1g", "--cpus=1", "--pids-limit=96", "--user=1000:1000",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777", "--log-driver=none",
        "--mount", runtime.CODEX_HOME+",readonly", run["sbx"]["provider_image"],
        str(max(1, int(run["deadline"]-time.time()))), "coding")
    info = owned(run)
    if not info or info["Id"] != cid:
        raise RuntimeError("Provider identity changed")
    validate(info)
    proc = subprocess.Popen(["docker","start","-ai",cid], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            if owned(run)["State"]["Running"]:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Provider container did not start")
        with relay.tunnel(cid):
            catalog = exchange(proc, {"check":True})
            profile = run["profile"]
            if (catalog["authentication"] != "chatgpt" or profile["provider"] != "codex"
                    or profile["service_tier"] != "default"
                    or not any(m["model"] == profile["model"] and profile["effort"] in m["efforts"]
                               for m in catalog["models"])):
                raise ValueError("Unverified subscription or profile")
            yield lambda request: exchange(proc,request)
            proc.stdin.close()
            code = proc.wait(timeout=5)
            if code:
                raise ProviderExit(code)
            if proc.stdout.read(1):
                raise ValueError("Unexpected trailing provider output")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        proc.stdin.close()
        proc.stdout.close()


def check_profile(settings, profile):
    """Subscription catalog only. Closing stdin ends the bridge before thread/start."""
    run = dict(id=uuid.uuid4().hex, owner_key=uuid.uuid4().hex, sbx=settings,
               profile=profile, deadline=time.time()+30)
    check_host(settings)
    try:
        with session(run):
            return dict(available=True, authentication="chatgpt", profile=profile)
    finally:
        cleanup(run)
