"""Private, bounded text-tree transport. No guest archives or host workspace mounts."""
import base64
import hashlib
import json
import shlex
import tempfile
from pathlib import Path

from . import coding_scope, policy, runs, sbx

MAX_TURNS = 64
# How often a worker may correct a result that the host refused.
CORRECTIONS = 3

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

REFUSED = {10: "The working tree is missing", 11: "A folder in the working tree is a link",
           12: "The working tree contains a link or a special file",
           13: "The working tree exceeds the size or file limit"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def python(source):
    return "exec /usr/bin/python3 -I -S -B -c " + shlex.quote(source)


def transfer(execute, files, dest):
    if dest not in ("tree", "base", "verify"):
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
    if code in REFUSED:
        raise ValueError(REFUSED[code])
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


class Rejected(ValueError):
    """The host refused a result. The message is public, so it never quotes the worker."""
    def __init__(self, message, stdout="", stderr=""):
        super().__init__(message)
        self.reply = dict(stdout=stdout, stderr=stderr)


def shorten(data, limit):
    text = data.decode(errors="replace")
    if len(data) <= limit:
        return text
    head = limit * 3 // 4
    return (data[:head].decode(errors="replace")
            + f"\n[{len(data)-limit} bytes omitted by the host]\n"
            + data[head-limit:].decode(errors="replace"))


def solve(run, ticket, execute, agent, checkpoint):
    folder = runs.directory(run["id"])
    files = policy.snapshot(folder / "source/tree")
    if policy.digest(files) != ticket["tree_hash"]:
        raise ValueError("Snapshot changed")
    checkpoint("importing")
    transfer(execute, files, "tree")
    evidence = []
    rules = ticket["coding_scope"]
    named = coding_scope.approved(ticket)
    cap = coding_scope.limits(rules)

    def step(script, directory):
        if not isinstance(script, str) or not script.strip() or "\0" in script or len(script.encode()) > 65536:
            raise ValueError("Invalid command")
        checkpoint("checking" if directory == "verify" else "executing")
        code, stdout, stderr = execute("cd " + directory + " || exit 125\n" + script)
        if type(code) is not int or not 0 <= code <= 255:
            raise ValueError("Invalid command result")
        evidence.append(dict(command_sha256=digest(script.encode()), exit_code=code,
                             stdout_sha256=digest(stdout), stderr_sha256=digest(stderr)))
        # Retain exact scripts for local reproduction. Never log raw shell output.
        record = dict(evidence[-1], stage=directory, script=script)
        with (folder/"commands.jsonl").open("a") as log:
            log.write(json.dumps(record)+"\n")
        errors = shorten(stderr, cap["command_bytes"] // 4)
        return dict(exit_code=code, stderr=errors,
                    stdout=shorten(stdout, cap["command_bytes"] - min(len(stderr), cap["command_bytes"] // 4)))

    def verify(after):
        """Run the trusted checks in fresh copies that the worker never touched."""
        if execute("rm -rf base verify")[0]:
            raise ValueError("Verification copies cannot be replaced")
        transfer(execute, files, "base")
        transfer(execute, after, "verify")
        for number, check in enumerate(rules["checks"], 1):
            reply = step(check, "verify")
            if reply["exit_code"]:
                raise Rejected(f"Required check {number} failed with exit code {reply['exit_code']}",
                               reply["stdout"], reply["stderr"])

    def finish(response):
        checkpoint("exporting")
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            stage = Path(temp)/"quarantine"
            stage.mkdir(mode=0o700)
            after = quarantine(execute, stage/"tree", files, rules)
            if response["status"] == "ok" and after != files:
                coding_scope.validate_tree(after, rules, files, named)
                outside = sorted(set(policy.changed_paths(files,after)) - set(ticket["paths"]))
                if outside:
                    raise Rejected("The result changes or deletes files outside the ticket scope",
                                   stderr="\n".join(outside[:20]))
                verify(after)
            result = {k:response[k] for k in ("status","summary","effective","question")}
            result.update(findings=[], evidence=evidence)
            outcome = policy.validate(ticket, files, after, result)
            # The publisher applies the same rule. Here the worker can still rephrase.
            from . import publisher
            text = outcome.get("summary") or outcome["question"]
            try:
                coding_scope.text("report", publisher.safe_text(text))
            except ValueError:
                raise Rejected("The report or question contains a link, an address, a mention, an absolute "
                               "path, a credential pattern or an issue-closing phrase, or it is longer than "
                               "16000 characters") from None
            (stage/"result.json").write_text(json.dumps(result))
            checkpoint("collected")
            stage.rename(folder/"output")
            return policy.digest([after,result])

    from .providers.cli import coding_schema
    request = dict(ticket={key:ticket[key] for key in ("profile","repo","issue","paths","title","body","prompts")},
                   allow_delete=rules.get("allow_delete",False), checks=rules["checks"],
                   rules={name:v[1] for name,v in files.items() if Path(name).name == "AGENTS.md"},
                   files=sorted(files), schema=coding_schema(ticket["role"]))
    corrections = 0
    for turn in range(MAX_TURNS+1):
        checkpoint("provider")
        response = agent(request)
        if (not isinstance(response,dict) or set(response) != {"status","script","question","summary","effective"}
                or response["effective"] != run["profile"] or not isinstance(response["question"],str)):
            raise ValueError("Unverified provider response")
        if response["status"] == "command" and turn < MAX_TURNS:
            request = step(response["script"], "tree")
            continue
        if response["status"] not in ("ok","needs_input"):
            raise ValueError("Unexpected provider operation or command limit")
        if response["script"] != "":
            raise ValueError("Unexpected final command")
        try:
            return finish(response)
        except ValueError as exc:
            # Other errors can name files that the worker chose. Only the worker and the private log see them.
            if not isinstance(exc, Rejected):
                exc = Rejected("The result breaks a file or report rule", stderr=str(exc)[:4000])
            checkpoint("rejected " + json.dumps([str(exc), exc.reply["stderr"][:500]]))
            if corrections == CORRECTIONS or turn == MAX_TURNS:
                raise Rejected(f"Result rejected after {corrections} corrections. {exc}") from None
            corrections += 1
            reply = exc.reply
            request = dict(exit_code=1, stdout=reply["stdout"], stderr=(
                f"The host rejected this result: {exc}\n"
                f"Correct it in the working tree and answer again. Attempt {corrections} of {CORRECTIONS}.\n"
                + reply["stderr"]))
