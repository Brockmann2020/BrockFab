"""Local Docker Sandboxes CLI. No provider, workspace mount or cloud fallback."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

from . import policy, runs

VERSION = "0.57.0"
SHELL_KIT = "docker.io/sbx/shell@sha256:425213b106451ee5f861fe1465c210e9fb92e9aacfb31b14dccc15b0e2333edf"
MAX_IO = 48 * 1024 * 1024
WORKSPACE = "/tmp/brockfab"
# The shell receives only the mounted working tree and the offline toolchain.
# Use a private PID tree per call so background processes cannot outlive it.
LIMITS = (
    "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "HOME=/tmp", "LANG=C.UTF-8",
    "/usr/bin/setpriv", "--no-new-privs", "/usr/bin/prlimit", "--nproc=256:256", "--nofile=1024:1024",
    "--core=0:0", "--fsize=67108864:67108864", "--",
)
GUEST = (
    "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
    "--new-session", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr",
    "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
    "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
    "--size", "67108864", "--tmpfs", "/tmp", "--bind", WORKSPACE, WORKSPACE, "--chdir", WORKSPACE,
    "--", "/bin/sh", "-c",
)
# A command has stalled if its whole process tree used less than BUSY seconds of
# processor time within IDLE seconds. The VM has no network to wait for.
IDLE, LONGEST, BUSY = 600, 1200, 1
# Runs in the VM but outside the process tree of the command, which cannot stop it.
# Only the command ends. The worker gets exit code 124 and can continue.
WATCH = """import os,subprocess,sys,time
idle,longest,busy=map(float,sys.argv[1:4])
tick=os.sysconf("SC_CLK_TCK")
def used(root):
    rows={}
    for name in filter(str.isdigit,os.listdir("/proc")):
        try:
            with open("/proc/"+name+"/stat","rb") as f: v=f.read().rsplit(b")",1)[1].split()
        except OSError: continue
        rows[int(name)]=int(v[1]),sum(map(int,v[11:15]))/tick
    tree,new=set(),{root}
    while new:
        tree|=new
        new={pid for pid,row in rows.items() if row[0] in tree}-tree
    return sum(rows[pid][1] for pid in tree if pid in rows)
proc=subprocess.Popen(sys.argv[4:])
start=mark=time.monotonic()
base=0
while True:
    try:
        code=proc.wait(timeout=min(5,idle/4,longest/4))
        sys.exit(code if code>=0 else 128-code)
    except subprocess.TimeoutExpired: pass
    now,total=time.monotonic(),used(proc.pid)
    base=min(base,total)
    if total-base>=busy: base,mark=total,now
    if now-mark>=idle: reason="no processor activity for %d seconds"%idle
    elif now-start>=longest: reason="longer than %d seconds"%longest
    else: continue
    proc.kill()
    proc.wait()
    print("\\nCommand stopped: "+reason,file=sys.stderr)
    sys.exit(124)
"""
# Validate the actual inner boundary, not just flags in a CLI transcript.
PROBE = """exec /usr/bin/python3 -I -S -B - <<'PYTHON'
import os, socket, pathlib
assert os.getcwd() == '/tmp/brockfab' and os.getuid() == os.getgid() == 10001
assert os.statvfs(".").f_blocks * os.statvfs(".").f_frsize == 268435456
assert not set(os.environ) - {'PATH','HOME','LANG','PWD','SHLVL','_','OLDPWD'}
assert os.readlink('/proc/self/ns/net') != ''
assert all(iface == 'lo' for _,iface in socket.if_nameindex())
assert not any(os.path.exists(p) for p in ['/run/docker.sock','/var/run/docker.sock',
 '/home','/root','/run','/etc','/mnt','/workspace'])
s = pathlib.Path('/proc/self/status').read_text().splitlines()
assert not any(int(line.split()[1],16) for line in s if line.startswith(('CapEff:', 'CapBnd:')))
assert any(line.split()[1]=='1' for line in s if line.startswith('NoNewPrivs:'))
print('isolated')
PYTHON"""


def _command(argv, data, timeout, limit, env):
    """Bound both pipes while feeding stdin. Never include captured bytes in errors."""
    if not 0 < timeout <= runs.MAX_CODING_TIMEOUT or len(data) > MAX_IO:
        raise ValueError("Invalid sbx transfer size or deadline")
    end = time.monotonic() + timeout
    with subprocess.Popen(argv, cwd="/", env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as proc:
        with selectors.DefaultSelector() as selector:
            output = {proc.stdout: bytearray(), proc.stderr: bytearray()}
            for pipe in output:
                selector.register(pipe, selectors.EVENT_READ)
            pending = memoryview(data)
            if pending:
                selector.register(proc.stdin, selectors.EVENT_WRITE)
            else:
                proc.stdin.close()
            try:
                while selector.get_map():
                    ready = selector.select(max(0, end - time.monotonic()))
                    if not ready or time.monotonic() >= end:
                        raise TimeoutError("sbx CLI deadline exceeded")
                    for key, _ in ready:
                        pipe = key.fileobj
                        if pipe is proc.stdin:
                            try:
                                pending = pending[os.write(key.fd, pending[:4096]):]
                            except BrokenPipeError:
                                raise RuntimeError("Incomplete sbx input transfer") from None
                            if not pending:
                                selector.unregister(pipe)
                                pipe.close()
                            continue
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(pipe)
                        elif len(output[pipe]) + len(chunk) > (limit if pipe is proc.stdout else 65536):
                            raise RuntimeError("sbx output limit exceeded")
                        else:
                            output[pipe].extend(chunk)
                rc = proc.wait(timeout=max(0, end - time.monotonic()))
                return rc, bytes(output[proc.stdout]), bytes(output[proc.stderr])
            except BaseException as exc:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise TimeoutError("sbx CLI deadline exceeded") from None
                raise


def _client():
    executable = shutil.which("sbx")
    if not executable or not Path(executable).is_absolute():
        raise RuntimeError("Local sbx CLI missing from service PATH")
    binary = Path(executable).stat()
    if binary.st_uid not in (0, os.getuid()) or binary.st_mode & 0o022:
        raise RuntimeError("Untrusted sbx executable permissions")
    env = {k: os.environ[k] for k in ("HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
           if k in os.environ}
    env.update(PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    return executable, env


def _cli(*args, data=b"", timeout=15, raw=False):
    executable, env = _client()
    code, out, err = _command([executable, "--no-input", *args], data, timeout,
                               MAX_IO if raw else 1024 * 1024, env)
    if raw and code >= 0 and code != 125:
        return code, out, err
    if code == 1 and args[:3] == ("policy","check","network") and args[-1] == "--json":
        response = json.loads(out)
        if isinstance(response,dict) and response.get("allowed") is False and response.get("target") == args[-2].replace("host.docker.internal:", "localhost:"):
            return out
    if code:
        raise RuntimeError(f"Local sbx {args[0]} failed ({code}), check daemon and headless login")
    return out


def _json(*args):
    try:
        return json.loads(_cli(*args, "--json"))
    except (ValueError, RecursionError):
        raise RuntimeError(f"Invalid sbx {args[0]} JSON") from None


def _daemon():
    obj = _json("daemon", "status")
    if not isinstance(obj, dict) or not isinstance(obj.get("socket"), str):
        raise RuntimeError("Cannot verify local sandboxd socket")
    if str(obj.get("status", "running")).lower() != "running":
        raise RuntimeError("Local sandboxd is stopped or unavailable under the service account")
    path = Path(obj["socket"])
    info = path.lstat()
    uid = os.getuid()
    if (not path.is_absolute() or not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid
            or info.st_mode & 0o022 or not uid):
        raise RuntimeError("Unexpected sandboxd socket permissions or owner")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        sock.connect(str(path))
        _, peer, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if peer != uid:
            raise RuntimeError("Unexpected sandboxd peer identity")
    return {"uid":uid, "socket":str(path)}


def _version():
    value = _json("version")
    if isinstance(value,dict) and "server" in value:
        server = value["server"]
        if (server.get("state") != "running" or server.get("version") != "v"+VERSION
                or server.get("api_version") != "0.68.0"):
            raise RuntimeError("Unexpected sandboxd version or API")
    if isinstance(value, dict):
        value = value.get("client", value)
    if isinstance(value, dict):
        value = value.get("version")
    if value not in (VERSION, "v" + VERSION):
        raise RuntimeError(f"Expected local sbx CLI {VERSION}")


def _template(ref):
    images = _json("template", "ls", "--all", "--digests", "--no-trunc")
    digest = ref.rsplit("@", 1)[1]

    def found(entry):
        if isinstance(entry, dict):
            return any(found(value) for value in entry.values())
        if isinstance(entry, list):
            return any(found(value) for value in entry)
        return isinstance(entry, str) and entry in (digest, ref)

    if not found(images):
        raise RuntimeError("Pinned shell template digest missing from the local sbx image store")


def _environment(name=None):
    if not name:
        # A local shortcut can replace the built-in agent with a kit.
        settings = _json("settings", "ls")
        if not isinstance(settings, (list, dict)) or not settings:
            raise RuntimeError("Cannot verify effective local sbx settings")
        if (any(row.get("key") == "kit.shortcuts.shell" and row.get("value") != ""
                for row in settings if isinstance(row,dict))
                or (isinstance(settings,dict) and settings.get("kit.shortcuts.shell"))
                or (isinstance(settings,dict) and isinstance(settings.get("kit"),dict)
                    and (settings["kit"].get("shortcuts") or {}).get("shell"))):
            raise RuntimeError("Unsupported shell kit override")
    if _cli("secret", "ls", "--global", "--quiet").strip():
        raise RuntimeError("Global sbx credentials detected")
    if name and _cli("secret", "ls", "--sandbox", name, "--quiet").strip():
        raise RuntimeError("Per-sandbox credentials detected")
    for protocol in ("network", "http"):
        if _cli("policy", "ls", *([name] if name else []), "--decision", "allow",
                "--type", protocol, "--quiet").strip():
            raise RuntimeError("Inherited grants detected; a deny-only deployment is required")
    for destination in ("host.docker.internal:443", "169.254.169.254:80", "10.0.0.1:443",
                        "github.com:443", "api.openai.com:443", "example.invalid:443"):
        target = ["--sandbox", name] if name else []
        check = _json("policy", "check", "network", *target, destination)
        if (not isinstance(check, dict) or check.get("allowed", False) is not False
                or check.get("decision", "deny") != "deny"
                or not ({"allowed","decision"} & check.keys())):
            raise RuntimeError("Unverified or permissive sbx egress policy")


def _kvm():
    fd = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
    try:
        if fcntl.ioctl(fd, 0xAE00) != 12:  # KVM_GET_API_VERSION
            raise RuntimeError("Unsupported KVM API")
    finally:
        os.close(fd)


def _virtualization():
    return bool(re.search(r"\b(vmx|svm)\b", Path("/proc/cpuinfo").read_text()))


def doctor(config):
    opts = config.get("sbx") or {}
    errors = []
    kernel = platform.release()
    result = dict(os=platform.freedesktop_os_release().get("PRETTY_NAME"), kernel=kernel,
                  wsl="microsoft" in kernel.lower(), uid=os.getuid(),
                  nested=_virtualization(),
                  errors=errors, version_required=VERSION, kvm=False)
    try:
        _kvm()
        result["kvm"] = True
    except (OSError, RuntimeError) as exc:
        errors.append("KVM unavailable for the service user: " + str(exc))
    if not result["nested"]:
        errors.append("No vmx/svm CPU flag; check nested virtualization")
    if not isinstance(opts, dict):
        opts = {}
        errors.append("Invalid sbx profile")
    if opts.get("enabled") is not True:
        errors.append("sbx disabled by operator")
    pinned = re.fullmatch("[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64}", str(opts.get("template")))
    if opts.get("version") != VERSION or not pinned:
        errors.append("Pin sbx version and a preloaded shell template digest")
    if opts.get("isolation_verified") is not True:
        errors.append("Local isolation profile not verified")
    for key, default, low, high in (("cpus",2,1,16), ("memory_mib",2048,512,32768)):
        value = opts.get(key,default)
        if type(value) is not int or not low <= value <= high:
            errors.append("Invalid sbx " + key)
    if not shutil.which("sbx"):
        errors.append("Local sbx CLI missing from service PATH")
    else:
        try:
            result["daemon"] = _daemon()
            _version()
            _environment()
            result["headless_policy_and_secret_access"] = True
            if pinned:
                _template(opts["template"])
                result["template_available"] = True
        except (RuntimeError, OSError) as exc:
            errors.append(str(exc))
    result["ready"] = not errors
    return result


def _path(run):
    folder = runs.directory(run["id"])
    if run.get("sandbox_id") != "bf-" + run["id"]:
        raise ValueError("Invalid run-bound sandbox name")
    return folder / "sbx.json"


@contextlib.contextmanager
def _lock(run):
    with _path(run).with_suffix(".lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _save(run, state, stage):
    state.update(stage=stage)
    runs.write(_path(run), json.dumps(state))


def _read(run):
    try:
        state = json.loads(_path(run).read_text())
    except FileNotFoundError:
        return None
    if (not isinstance(state, dict) or state.get("sandbox_id") != run["sandbox_id"]
            or state.get("profile") != policy.digest(run["sbx"])
            or state.get("owner") != run.get("owner_key")):
        raise RuntimeError("Run or sandbox profile mismatch")
    return state


def _listed(name):
    return name.encode() in _cli("ls", "--quiet").splitlines()


def _identity(name):
    info = _json("inspect", name)
    if not isinstance(info, dict):
        raise RuntimeError("Invalid sbx inspect response")
    obj = info.get("sandbox", info)
    if "sandbox" in info and isinstance(obj, dict):
        siblings = {k:v for k,v in info.items() if k != "sandbox"}
        if any(key in obj and obj[key] != value for key,value in siblings.items()):
            raise RuntimeError("Ambiguous sandbox inspection")
        obj = {**siblings, **obj}
    if not isinstance(obj, dict) or obj.get("name") != name:
        raise RuntimeError("Unexpected sandbox identity")
    # Local names are reusable. They alone never establish ownership.
    immutable = obj.get("id")
    if not isinstance(immutable, str) or immutable in ("",name):
        immutable = obj.get("created_at") or obj.get("createdAt")
    if not isinstance(immutable, str) or not immutable.strip() or immutable == name:
        raise RuntimeError("Sandbox lacks a stable instance identifier")
    return immutable, obj


def _isolation(obj, cfg):
    if (obj.get("image_digest") != cfg["template"].split("@")[1]
            or obj.get("kits") != [SHELL_KIT] or obj.get("mcp_mode") != "static"
            or obj.get("mcp_servers") != [] or obj.get("host_mounts") != []
            or obj.get("runtime_mounts") != [] or obj.get("working_dir") != ""
            or obj.get("cpus") != cfg.get("cpus",2)
            or obj.get("memory") != str(cfg.get("memory_mib",2048))+"m"):
        raise RuntimeError("Unexpected sandbox template, kit, MCP, mounts or resources")
    for key in ("workspace", "mounts", "secrets", "ports", "mcp", "volumes",
                "workspaces", "published_ports", "publishedPorts", "mcpServers"):
        if obj.get(key):
            raise RuntimeError(f"Unexpected sandbox {key}")
    if obj.get("agent") != "shell" or obj.get("cloud"):
        raise RuntimeError("Expected local shell sandbox")
    if obj.get("auth_mode", obj.get("authMode")) not in (None, "none", "off"):
        raise RuntimeError("Unexpected sandbox authentication mode")


def _verified(run, state, *, execution=False):
    if not state or not state.get("identity") or state["daemon"] != _daemon():
        raise RuntimeError("Sandbox ownership unconfirmed; inspect manually")
    name = run["sandbox_id"]
    immutable, obj = _identity(name)
    if immutable != state["identity"]:
        raise RuntimeError("Sandbox was replaced; refusing to act")
    if execution:
        _isolation(obj, run["sbx"])
        if state["stage"] != "created" and str(obj.get("state",obj.get("status"))).lower() != "running":
            raise RuntimeError("Refusing to restart an interrupted sandbox")
        _environment(name)
    return obj


def _seconds(state, timeout):
    remaining = state["deadline"] - time.time()
    if remaining <= 0 or timeout <= 0:
        raise TimeoutError("Sandbox deadline reached")
    return min(remaining, timeout)


def _guest(run, state, script, data, timeout):
    return _cli("exec", "--no-progress", "--interactive", "--user", "10001:10001",
                run["sandbox_id"], *LIMITS, "/usr/bin/python3", "-I", "-S", "-B", "-c", WATCH,
                str(IDLE), str(LONGEST), str(BUSY), *GUEST, script, data=data,
                timeout=_seconds(state, timeout), raw=True)


def create(run):
    with _lock(run):
        if _read(run) is not None:
            raise RuntimeError("Existing sandbox checkpoint; never re-create")
        cfg = run["sbx"]
        report = doctor({"sbx":cfg})
        if not report["ready"]:
            raise RuntimeError("; ".join(report["errors"]))
        name = run["sandbox_id"]
        if _listed(name):
            raise RuntimeError("Sandbox name occupied")
        state = dict(sandbox_id=name, profile=policy.digest(cfg), daemon=report["daemon"],
                     owner=run.get("owner_key"),
                     deadline=min(run.get("deadline",float("inf")), time.time()+min(runs.MAX_CODING_TIMEOUT,run["timeout"])))
        _save(run, state, "creating")
        _cli("create", "--no-progress", "--name", name, "--pull", "never",
             "--template", cfg["template"], "--skills", "off", "--static-mcp", "none",
             "--cpus", str(cfg.get("cpus", 2)), "--memory", str(cfg.get("memory_mib",2048))+"m",
             "--deny-network", "0.0.0.0/0", "--deny-network", "::/0", SHELL_KIT,
             timeout=_seconds(state, 90))
        state["identity"], _ = _identity(name)
        _save(run,state,"created")
        _verified(run,state,execution=True)
        _cli("exec", "--no-progress", "--user", "0", name,
             "/usr/bin/install", "-d", "-m", "0700", "-o", "10001", "-g", "10001", WORKSPACE,
             timeout=_seconds(state,30))
        _cli("exec", "--no-progress", "--user", "0", name,
             "/usr/bin/mount", "-t", "tmpfs", "-o",
             "size=256m,nr_inodes=16384,nodev,nosuid,uid=10001,gid=10001,mode=0700",
             "tmpfs", WORKSPACE, timeout=_seconds(state,30))
        code, data, _ = _guest(run,state,PROBE,b"",20)
        if code or data.strip() != b"isolated":
            raise RuntimeError("Inner execution boundary probe failed")
        _save(run,state,"ready")


def inspect(run):
    with _lock(run):
        state = _read(run)
        stage = state["stage"] if state else "absent"
        out = dict(stage=stage, sandbox_id=run["sandbox_id"], owned=False)
        if stage in ("absent","removed"):
            return out
        obj = _verified(run,state)
        return dict(out, owned=True, state=obj.get("state",obj.get("status")))


def execute(run, script, *, data=b"", timeout=60):
    if not isinstance(script,str) or not script or "\x00" in script or len(script.encode()) > 65536:
        raise ValueError("Invalid script")
    if not isinstance(data,bytes) or len(data) > MAX_IO:
        raise ValueError("Invalid sbx input")
    with _lock(run):
        state = _read(run)
        if not state or state["stage"] != "ready":
            raise RuntimeError("Sandbox not ready for execution")
        _verified(run,state,execution=True)
        _save(run,state,"executing")
    try:
        result = _guest(run,state,script,data,timeout)
        # Query from outside the untrusted process tree. Keep room for export.
        usage = _cli("exec","--no-progress","--user","10001:10001",run["sandbox_id"],
                     "/usr/bin/stat","-f","-c","%a %S %d",WORKSPACE,timeout=_seconds(state,10))
        blocks, size, inodes = map(int,usage.split())
        if blocks*size < 1024**2 or inodes < 32:
            raise RuntimeError("Workspace capacity exceeded")
        with _lock(run):
            state = _read(run)
            if state["stage"] != "executing":
                raise RuntimeError("Sandbox interrupted")
            _save(run,state,"ready")
        return result
    except (OSError, RuntimeError, ValueError):
        cancel(run)
        raise


@contextlib.contextmanager
def hold(run):
    """Keep one idle session open. sbx stops a VM 30 seconds after its last session ends."""
    with _lock(run):
        state = _read(run)
        if not state or state["stage"] != "ready":
            raise RuntimeError("Sandbox not ready for execution")
        _verified(run,state,execution=True)
    executable, env = _client()
    # The pipe closes with this process, so a lost supervisor cannot keep the VM alive.
    with subprocess.Popen([executable, "--no-input", "exec", "--no-progress", "--interactive",
                           "--user", "10001:10001", run["sandbox_id"], "/usr/bin/env", "-i", "/usr/bin/cat"],
                          cwd="/", env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            yield proc
        finally:
            with contextlib.suppress(BrokenPipeError):
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except BaseException:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                if not isinstance(sys.exception(), subprocess.TimeoutExpired):
                    raise


def _stop(run,state):
    if state["stage"] in ("removed","removing"):
        return
    obj = _verified(run,state)
    if str(obj.get("state",obj.get("status"))).lower() != "stopped":
        _save(run,state,"stopping")
        _cli("stop",run["sandbox_id"],timeout=30)
        obj = _verified(run,state)
        if str(obj.get("state",obj.get("status"))).lower() != "stopped":
            raise RuntimeError("Sandbox stop not confirmed")
    _save(run,state,"stopped")


def cancel(run):
    with _lock(run):
        state = _read(run)
        if state:
            _stop(run,state)


def cleanup(run):
    with _lock(run):
        state = _read(run)
        if not state or state["stage"] == "removed":
            return
        _stop(run,state)
        name = run["sandbox_id"]
        if state["daemon"] != _daemon():
            raise RuntimeError("Unexpected daemon during sandbox cleanup")
        if _listed(name):
            _verified(run,state)
            _save(run,state,"removing")
            _cli("rm","--force",name,timeout=30)
            if _listed(name):
                raise RuntimeError("Sandbox removal not confirmed")
        _save(run,state,"removed")
