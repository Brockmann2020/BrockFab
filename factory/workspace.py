"""Private, bounded text-tree transport. No guest archives or host workspace mounts."""
import base64
import hashlib
import json
import shlex
import tempfile
from pathlib import Path

from . import coding_scope, policy, runs, sbx

MAX_TURNS = 64

# Files travel on stdin/stdout only. -I -S prevents imports from the workspace.
IMPORT = """import base64,json,os,sys
from pathlib import Path
os.umask(0o022)
root=Path(sys.argv[1])
root.mkdir()
for name,encoded in json.load(sys.stdin).items():
    path=root/name
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb') as f: f.write(base64.b64decode(encoded,validate=True))
"""
EXPORT = """import base64,hashlib,json,os,stat,sys
from pathlib import Path
original,cap=json.load(sys.stdin)
root=Path("tree")
if not stat.S_ISDIR(root.lstat().st_mode): sys.exit(10)
files=[]
total=0
def fail(e): raise e
for dirname,dirs,names in os.walk(root,onerror=fail):
    for name in dirs:
        info=(Path(dirname)/name).lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_dev!=root.stat().st_dev: sys.exit(11)
    for name in names:
        path=Path(dirname)/name
        info=path.lstat()
        total+=info.st_size
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1: sys.exit(12)
        if (total>cap["input_bytes"]+cap["change_bytes"] or info.st_size>cap["file_bytes"]
                or len(files)>=cap["files"]): sys.exit(13)
        name=str(path.relative_to(root))
        data=path.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        payload={"same":digest} if original.get(name)==digest else base64.b64encode(data).decode('ascii')
        files.append([name,stat.S_IMODE(info.st_mode),payload])
json.dump(files,sys.stdout)
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def python(source):
    return "exec /usr/bin/python3 -I -S -B -c " + shlex.quote(source)


def transfer(execute, files, dest):
    if dest not in ("tree", "verify"):
        raise ValueError("Invalid workspace")
    payload = {}
    for name, (mode, content) in files.items():
        if mode != 0o644:
            raise ValueError("Unsupported input mode")
        payload[policy.safe_path(name)] = base64.b64encode(content.encode()).decode()
    data = json.dumps(payload).encode()
    if len(data) > sbx.MAX_IO:
        raise ValueError("Source transfer exceeds limit")
    code, out, err = execute(python(IMPORT) + " " + dest, data=data)
    if code or out or err:
        raise ValueError("Workspace import failed")


def quarantine(execute, tree, before=None, rules=None):
    before = before or {}
    cap = coding_scope.limits(rules or {})
    hashes = {name:digest(body.encode()) for name,(_,body) in before.items()}
    code, out, err = execute(python(EXPORT),data=json.dumps([hashes,cap]).encode())
    if code or err or len(out) > sbx.MAX_IO:
        raise ValueError("Invalid workspace export")
    rows = json.loads(out)
    if type(rows) is not list or len(rows) > cap["files"]:
        raise ValueError("Invalid export manifest")
    total = 0
    tree.mkdir()
    for entry in rows:
        if type(entry) is not list or len(entry) != 3:
            raise ValueError("Invalid entry")
        name, mode, encoded = entry
        path = tree / policy.safe_path(name)
        if type(mode) is not int or mode != 0o644:
            raise ValueError("Unsafe mode")
        if name in hashes and encoded == {"same":hashes[name]}:
            data = before[name][1].encode()
        elif isinstance(encoded,str):
            data = base64.b64decode(encoded, validate=True)
            total += len(data)
        else:
            raise ValueError("Unverified file reference")
        if total > cap["change_bytes"] or len(data) > cap["file_bytes"]:
            raise ValueError("Export exceeds limit")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
        path.chmod(mode)
    return policy.snapshot(tree)


def solve(run, ticket, execute, agent, checkpoint):
    folder = runs.directory(run["id"])
    files = policy.snapshot(folder / "source/tree")
    if policy.digest(files) != ticket["tree_hash"]:
        raise ValueError("Snapshot changed")
    checkpoint("importing")
    transfer(execute, files, "tree")
    evidence = []
    rules = ticket["coding_scope"]
    cap = coding_scope.limits(rules)

    def step(script, directory):
        if not isinstance(script, str) or not script.strip() or "\0" in script or len(script.encode()) > 65536:
            raise ValueError("Invalid command")
        checkpoint("checking" if directory == "verify" else "executing")
        code, stdout, stderr = execute("cd " + directory + " || exit 125\n" + script)
        if type(code) is not int or not 0 <= code <= 255 or len(stdout)+len(stderr) > cap["command_bytes"]:
            raise ValueError("Invalid or excessive command output")
        evidence.append(dict(command_sha256=digest(script.encode()), exit_code=code,
                             stdout_sha256=digest(stdout), stderr_sha256=digest(stderr)))
        # Retain exact scripts for local reproduction. Never log raw shell output.
        record = dict(evidence[-1], stage=directory, script=script)
        with (folder/"commands.jsonl").open("a") as log:
            log.write(json.dumps(record)+"\n")
        return dict(exit_code=code, stdout=stdout.decode(errors="replace"),
                    stderr=stderr.decode(errors="replace"))

    from .providers.cli import coding_schema
    request = dict(ticket={key:ticket[key] for key in ("profile","repo","issue","paths","title","body","prompts")},
                   allow_delete=rules.get("allow_delete",False),
                   rules={name:v[1] for name,v in files.items() if Path(name).name == "AGENTS.md"},
                   files=sorted(files), schema=coding_schema())
    for turn in range(MAX_TURNS+1):
        checkpoint("provider")
        response = agent(request)
        if (not isinstance(response,dict) or set(response) != {"status","script","question","summary","effective"}
                or response["effective"] != run["profile"] or not isinstance(response["question"],str)):
            raise ValueError("Unverified provider response")
        if response["status"] in ("ok","needs_input"):
            if response["script"] != "":
                raise ValueError("Unexpected final command")
            break
        if response["status"] != "command" or turn == MAX_TURNS:
            raise ValueError("Unexpected provider operation or command limit")
        request = step(response["script"], "tree")

    checkpoint("exporting")
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage = Path(temp)/"quarantine"
        stage.mkdir(mode=0o700)
        after = quarantine(execute, stage/"tree", files, rules)
        if response["status"] == "ok" and after != files:
            coding_scope.validate_tree(after, rules, files)
            if not set(policy.changed_paths(files,after)) <= set(ticket["paths"]):
                raise ValueError("Out-of-scope change or deletion")
            transfer(execute, after, "verify")
            for check in ticket["coding_scope"]["checks"]:
                if step(check, "verify")["exit_code"] != 0:
                    raise ValueError("Required offline check failed")
        result = {k:response[k] for k in ("status","summary","effective","question")}
        result.update(findings=[], evidence=evidence)
        policy.validate(ticket, files, after, result)
        (stage/"result.json").write_text(json.dumps(result))
        checkpoint("collected")
        stage.rename(folder/"output")
        return policy.digest([after,result])
