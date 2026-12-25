"""Trusted subscription client. Only framed messages cross the VM boundary."""
import contextlib
import json
import os
import re
import select
import subprocess
import time
import uuid

from . import relay, runs, runtime
from .providers import cli


class ProviderExit(RuntimeError):
    def __init__(self, code, provider="codex"):
        self.code = code
        super().__init__(cli.explain(provider, code, "Provider exited without a verified response"))


# Trusted configuration key of the pinned image and the login volume per provider.
CLIENTS = {"codex": ("provider_image", runtime.CODEX_VOLUME),
           "claude": ("claude_image", runtime.CLAUDE_VOLUME)}


# A model may think for a long time, but its open stream still carries keep-alive data.
SILENCE = 600


def client(run):
    provider = run["profile"]["provider"]
    key, volume = CLIENTS[provider]
    return provider, run["sbx"][key], volume


def check_host(settings, provider="codex"):
    key, volume = CLIENTS[provider]
    endpoint = runtime.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if os.getenv("DOCKER_HOST") or endpoint != "unix:///var/run/docker.sock":
        raise ValueError("Local default Docker engine required for provider")
    image = settings.get(key, "")
    if not isinstance(image, str) or not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ValueError("Pin the reviewed provider image ID")
    if runtime.docker("image","inspect","--format","{{.Id}}",image) != image:
        raise ValueError("Provider image mismatch")
    if runtime.docker("volume","inspect","--format","{{.Name}}",volume) != volume:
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
            or info["Image"] != client(run)[1]):
        raise RuntimeError("Foreign provider container")
    return info


def cleanup(run):
    info = owned(run)
    if info:
        if info["State"]["Running"]:
            runtime.stop(info["Id"])
        runtime.remove(info["Id"])


def validate(info, volume=runtime.CODEX_VOLUME):
    host = info["HostConfig"]
    mounts = info["Mounts"]
    if (host["NetworkMode"] != "none" or host["Privileged"] or not host["ReadonlyRootfs"]
            or info["Config"]["User"] != "1000:1000" or "ALL" not in host["CapDrop"]
            or len(mounts) != 1 or mounts[0]["Type"] != "volume" or mounts[0]["RW"]
            or mounts[0]["Destination"] != "/home/node"
            or mounts[0]["Name"] != volume):
        raise ValueError("Unsafe provider container")


def exchange(proc, frame, provider="codex", last=None):
    data = json.dumps(frame).encode()
    if len(data) > 1024**2:
        raise ValueError("Provider input too large")
    proc.stdin.write(data+b"\n")
    proc.stdin.flush()
    sent = time.monotonic()
    while last and not select.select([proc.stdout], [], [], 1)[0]:
        if time.monotonic() - max(sent, last()) > SILENCE:
            raise runs.Stalled(f"Model provider sent no data for {SILENCE // 60} minutes")
    reply = proc.stdout.readline(65538)
    if not reply:
        raise ProviderExit(proc.wait(timeout=10), provider)
    if len(reply)>65537 or not reply.endswith(b"\n"):
        raise ValueError("Provider output too large")
    return json.loads(reply)


@contextlib.contextmanager
def session(run):
    provider, image, volume = client(run)
    check_host(run["sbx"], provider)
    if owned(run):
        raise RuntimeError("Provider launch already recorded")
    cid = runtime.docker(
        "create", "-i", "--name", "bf-provider-"+run["id"], "--pull=never",
        "--label", "ai-factory.run="+run["id"], "--label", "ai-factory.owner="+run["owner_key"],
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=1g", "--cpus=1", "--pids-limit=96", "--user=1000:1000",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777", "--log-driver=none",
        "--mount", runtime.WORKERS[provider][1]+",readonly", image,
        str(max(1, int(run["deadline"]-time.time()))), "coding")
    info = owned(run)
    if not info or info["Id"] != cid:
        raise RuntimeError("Provider identity changed")
    validate(info, volume)
    proc = subprocess.Popen(["docker","start","-ai",cid], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            if owned(run)["State"]["Running"]:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Provider container did not start")
        with relay.tunnel(cid, provider) as last:
            catalog = exchange(proc, {"check":True}, provider, last)
            profile = run["profile"]
            if (catalog["authentication"] != cli.AUTHENTICATION[provider]
                    or profile["service_tier"] != "default"
                    or not any(m["model"] == profile["model"] and profile["effort"] in m["efforts"]
                               for m in catalog["models"])):
                raise ValueError("Unverified subscription or profile")
            yield lambda request: exchange(proc, request, provider, last)
            proc.stdin.close()
            code = proc.wait(timeout=10)
            if code:
                raise ProviderExit(code, provider)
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
    provider = profile["provider"]
    check_host(settings, provider)
    try:
        with session(run):
            return dict(available=True, authentication=cli.AUTHENTICATION[provider], profile=profile)
    finally:
        cleanup(run)
