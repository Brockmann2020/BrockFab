"""Read-only typed intake for explicitly allowed GitHub repositories."""
import base64
import json
import re
import subprocess
import tempfile
from argparse import Namespace
from pathlib import Path
from urllib.parse import quote

from . import branches, coding_scope, github, policy, runs


def get(endpoint):
    try:
        proc = subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "GET",
                               endpoint], capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise RuntimeError("GitHub-Lesezugriff abgelaufen") from None
    if proc.returncode:
        raise RuntimeError("GitHub-Lesezugriff fehlgeschlagen. Login und Ziel prüfen.")
    return json.loads(proc.stdout)


def sources(repo, sha, evidence, allowed, coding=None, named=frozenset()):
    tree = get(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if tree.get("truncated"):
        raise ValueError("Unvollständiger Git-Baum")
    entries = {item["path"]: item for item in tree["tree"]}
    cap = coding_scope.limits(coding or {})
    requested = set(evidence) | set(allowed)
    if coding is not None:
        requested.update(coding_scope.select(tree["tree"], evidence, allowed, coding, named))
    for name in list(requested):
        for parent in Path(name).parents:
            if str(parent) in entries and entries[str(parent)]["type"] != "tree":
                raise ValueError("Unzulässiges übergeordnetes Verzeichnis")
            rules = str(parent / "AGENTS.md")
            if rules in entries:
                requested.add(rules)
    files = {}
    total = 0
    for name in sorted(requested):
        item = entries.get(name)
        if item is None and name in allowed and name not in evidence:
            continue
        if not item or item["type"] != "blob" or item["mode"] != "100644":
            raise ValueError(f"Normale Quelldatei erforderlich: {name}")
        total += item["size"]
        if total > cap["input_bytes"] or len(files) >= (cap["files"] if coding else 50):
            raise ValueError("Zu viele oder zu große Belege")
        blob = get(f"repos/{repo}/git/blobs/{item['sha']}")
        if blob["sha"] != item["sha"] or blob["encoding"] != "base64":
            raise ValueError("Blob passt nicht zur Basis")
        data = base64.b64decode(blob["content"])
        if len(data) != item["size"] or b"\0" in data:
            raise ValueError("Ungültige Textquelle")
        files[name] = data.decode()
        if coding is not None:
            coding_scope.text(name, files[name])
    return files


def capture(args, frozen=None):
    repo = github.repository(args.repo)
    config = github.settings()
    if repo not in [github.repository(name) for name in config["repositories"]]:
        raise ValueError("Keine Lesefreigabe für dieses Repo")
    number = github.number(repo, args.issue, "issues")
    allowed = sorted(set(map(policy.safe_path, args.path)))
    evidence = sorted(set(map(policy.safe_path, args.source)))
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*", args.base) or ".." in args.base:
        raise ValueError("Ungültiger Basisbranch")
    project = get(f"repos/{repo}")
    if project["full_name"].lower() != repo or project.get("fork") or project.get("private") is not True:
        raise ValueError("Unerwartetes Ziel oder Fork")
    issue = get(f"repos/{repo}/issues/{number}")
    if ("pull_request" in issue or issue["state"] != "open" or
            issue["html_url"].lower() != f"https://github.com/{repo}/issues/{number}"):
        raise ValueError("Offenes Issue im Zielrepo erforderlich")
    rules = config.get("branches", {}).get(repo, {}) if frozen is None else frozen
    task = branches.request(issue, allowed, rules)
    coding = None
    if any(not name.endswith(".md") or Path(name).name.casefold() == "agents.md" for name in allowed) and (
            task["role"] != "coding" and task["result_mode"] not in ("experiment", "both")):
        raise ValueError("Explizite Markdown-Ziele erforderlich")
    named = coding_scope.approved(dict(task, paths=allowed, evidence=evidence))
    if coding_scope.isolated(config, task["role"], repo):
        if config.get("sbx", {}).get("enabled") is not True:
            raise ValueError("Coding-Sandbox deaktiviert")
        coding = coding_scope.profile(config, repo, task["role"])
        coding_scope.text("Issue", issue["title"] + "\n" + (issue["body"] or ""))
        coding_scope.targets(allowed, coding, named)
        task.update(coding_scope=coding, backend="sbx")
    elif task["result_mode"] in ("experiment", "both"):
        raise ValueError("Shell-Isolation fehlt")
    if task["result_mode"] == "comment":
        if allowed or not evidence:
            raise ValueError("Recherche benötigt Lesequellen ohne Schreibziele")
    elif not allowed:
        raise ValueError("Schreibziele fehlen")
    branch = get(f"repos/{repo}/branches/{quote(args.base, safe='')}")
    sha = branch["commit"]["sha"]
    if branch["name"] != args.base or not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Basisbranch stimmt nicht überein")
    files = sources(repo, sha, evidence, allowed, coding, named)
    if not files:
        raise ValueError("Keine lesbaren Quellen")
    ticket = dict(repo=repo, issue=number, **task, repo_id=project["node_id"], issue_id=issue["node_id"],
                  title=issue["title"],
                  body=issue["body"] or "", paths=allowed,
                  base=args.base, base_sha=sha, protected=branch.get("protected"), evidence=evidence,
                  default_branch=project["default_branch"], sources_hash=policy.digest(files),
                  prompts=[(policy.ROOT / f"prompts/{role}.md").read_text()
                           for role in ("common", task["role"], *(["shell"] if coding else []))])
    branches.freeze(ticket, config)
    return ticket, files


def approved_snapshot(repo, issue, fingerprint):
    if not re.fullmatch("[0-9a-f]{64}", fingerprint):
        raise ValueError("Ungültiger Snapshot-Hash")
    folder = runs.root().parent / "snapshots" / fingerprint
    stored = json.loads((folder / "input.json").read_text())
    stored.pop("captured")
    if (stored.pop("hash") != fingerprint or policy.digest(stored) != fingerprint
            or stored["repo"] != repo or stored["issue"] != issue):
        raise ValueError("Snapshot passt nicht zum Auftrag")
    current, files = capture(Namespace(repo=repo, issue=str(issue), base=stored["base"],
                                       path=stored["paths"], source=stored["evidence"]), stored["branch_policy"])
    current.update({k:stored[k] for k in ("branch_policy","policy_hash")})
    if current != stored:
        raise ValueError("Ticket, Regeln oder Basis geändert. Snapshot erneut prüfen.")
    tree = policy.snapshot(folder / "tree")
    if tree != {name: [0o644, body] for name, body in files.items()}:
        raise ValueError("Lokale Snapshot-Dateien verändert")
    return dict(stored, snapshot=fingerprint, case="github", pr_head=None,
                tree_hash=policy.digest(tree), source_names=sorted(tree)), folder / "tree"


def prepare(args):
    ticket, files = capture(args)
    fingerprint = policy.digest(ticket)
    folder = runs.root().parent / "snapshots"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / fingerprint
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            stage = Path(temp) / "snapshot"
            stage.mkdir(mode=0o700)
            for name, body in files.items():
                dest = stage / "tree" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(body)
                dest.chmod(0o644)
            ticket.update(captured=runs.now(), hash=fingerprint)
            (stage / "input.json").write_text(json.dumps(ticket, indent=2))
            with runs.lock():
                if not target.exists():
                    stage.rename(target)
    return dict(snapshot=str(target), hash=fingerprint, repo=ticket["repo"], issue=ticket["issue"],
                role=ticket["role"], category=ticket["category"], adr_id=ticket["adr_id"],
                result_mode=ticket["result_mode"],
                base_sha=ticket["base_sha"], paths=ticket["paths"], protected=ticket["protected"],
                state="needs_input",
                question="Sind Ticketstand, Quellen und Scope freigegeben?")
