"""Ticket planning, validated publication proposals and local simulation."""
import json
import uuid
import re

from . import coding_scope, policy, runs, branches as refs
from .providers import cli


def repository(value):
    name = value.removeprefix("https://github.com/").rstrip("/")
    if not re.fullmatch(r"[\w-]+/[\w.-]+", name) or name.split("/")[1] in (".", ".."):
        raise ValueError("GitHub-Repo erwartet")
    return name.lower()


def number(repo, value, kind):
    prefix = f"https://github.com/{repo}/{kind}/"
    value = (value or "").lower().removeprefix(prefix)
    if not re.fullmatch("[1-9][0-9]*", value):
        raise ValueError(f"{kind}: Nummer oder Link im selben Repo erforderlich")
    return int(value)


def issue(args):
    body = args.file.read_text()
    if not body.strip():
        raise ValueError("Leeres Ticket")
    draft = dict(body=body, hash=policy.digest(body), captured=runs.now())
    return draft


def settings():
    config = policy.ROOT / "config/profiles.json"
    if not config.exists():
        config = policy.ROOT / "config/profiles.example.json"
    values = json.loads(config.read_text())
    if not isinstance(values, dict) or not isinstance(values.get("repositories"), list):
        raise ValueError("Ungültige Repo-Konfiguration")
    return values


def plan(args):
    repo = repository(args.repo)
    if not args.role or args.provider not in cli.VERSIONS:
        raise ValueError("Rolle und CLI-Provider angeben")
    issue_id = number(repo, args.issue, "issues")
    config = settings()
    profile = cli.resolve(config, args.role, args.profile, args.reason, args.provider)
    missing = []
    if repo not in [repository(item) for item in config["repositories"]]:
        missing.append("Repo-Freigabe")
    if not args.snapshot:
        missing.append("Geprüfter Snapshot-Hash")
    if args.role == "coding":
        missing.append("Coding erfordert eine verifizierte sbx-Umgebung und einen Todo-Claim")
    elif args.role not in ("architecture", "investigative") or args.provider != "codex":
        missing.append("Nur Dokumente und Recherche mit Codex")
    rid = args.run_id or uuid.uuid4().hex
    preview = {}
    if args.snapshot and not missing:
        if not re.fullmatch("[0-9a-f]{64}", args.snapshot):
            raise ValueError("Ungültiger Snapshot")
        folder = runs.root().parent / "snapshots" / args.snapshot
        ticket = json.loads((folder / "input.json").read_text())
        if ticket["repo"] != repo or ticket["issue"] != issue_id or ticket["role"] != args.role:
            raise ValueError("Snapshot passt nicht")
        preview = dict(run_id=rid, snapshot=args.snapshot, base=ticket["base"],
                       base_sha=ticket["base_sha"], paths=ticket["paths"],
                       branches=refs.assign(dict(ticket, id=rid), config))
    if not args.dry_run:
        if missing:
            raise ValueError("Live-Worker gesperrt: " + ", ".join(missing))
        from .prepare import approved_snapshot
        snapshot = approved_snapshot(repo, issue_id, args.snapshot)
        if snapshot[0]["role"] != args.role:
            raise ValueError("Rolle weicht ab")
        return runs.spawn("github", args.timeout, profile, args.reason, snapshot=snapshot, run_id=rid)
    return dict(**preview, mode="dry-run", repo=repo, issue=issue_id, role=args.role,
                profile=profile, missing=missing, reason=args.reason,
                actions=["Snapshot", "isolierter Worker", "Validierung", "Manuelle Planfreigabe"])


def branches(run, before, after):
    role = run["role"]
    names = run.get("branches", {})
    base = run["base_sha"]
    changed = policy.changed_paths(before, after)
    if role not in policy.ROLES:
        raise ValueError("Rolle deaktiviert")
    if not changed:
        return []
    if role != "investigative":
        return [dict(name=names[role], base=base, diff=policy.diff(before, after),
                     sha=policy.digest([base, after]), pr=True)]
    result_name = names.get("result")
    if run.get("result_mode") == "report":
        return [dict(name=result_name, base=base, sha=policy.digest([base, after]),
                     diff=policy.diff(before, after), pr=True)]
    experiment_name = names["experiment"]
    experiment = dict(before, **{"experiment.py": after["experiment.py"]})
    sha = policy.digest([base, experiment])
    if run.get("result_mode") == "experiment":
        return [dict(name=experiment_name, base=base, sha=sha,
                     diff=policy.diff(before, experiment), pr=False)]
    mode, body = after["docs/result.md"]
    if "{{experiment_sha}}" not in body:
        raise ValueError("Experimentreferenz fehlt")
    body = body.replace("{{experiment_branch}}", experiment_name)
    report = dict(before, **{"docs/result.md": [mode, body.replace("{{experiment_sha}}", sha)]})
    return [
        dict(name=experiment_name, base=base, sha=sha,
             diff=policy.diff(before, experiment), pr=False),
        dict(name=result_name, base=base, sha=policy.digest([base, report]),
             diff=policy.diff(before, report), pr=True)
    ]


def proposal(run):
    folder = runs.directory(run["id"])
    ticket = json.loads((folder / "source/input.json").read_text())
    if run["mode"] == "github" or "branches" in ticket:
        config = settings()
        refs.verify(run, config)
        if run["mode"] == "github" and run["role"] == "coding":
            coding_scope.verify_binding(run, ticket, config)
    else:
        raise ValueError("Altauftrag ohne Branch-Zuordnung bleibt lesbar")
    if policy.digest(ticket) != run["input_hash"]:
        raise ValueError("Ticket verändert")
    before = policy.snapshot(folder / "source/tree")
    after = policy.snapshot(folder / "output/tree")
    result = json.loads((folder / "output/result.json").read_text())
    outcome = policy.validate(ticket, before, after, result)
    if run["mode"] == "github" and run["role"] == "coding":
        if result["evidence"] != run.get("evidence"):
            raise ValueError("Coding-Testnachweise verändert")
    if outcome.get("changed") != run["changed"]:
        raise ValueError("Änderungsliste verändert")
    if policy.digest([after, result]) != run["output_hash"]:
        raise ValueError("Ergebnis verändert")
    if policy.diff(before, after) != runs.artifact(run, "diff"):
        raise ValueError("Diff verändert")
    return dict(mode="simulation", repo=run["repo"], run=run["id"], checks=run["checks"],
                input_hash=run["input_hash"], output_hash=run["output_hash"],
                branches=branches(run, before, after),
                summary=outcome["summary"], findings=run["role"]=="investigative")


def apply(plan, remote, persist):
    for branch in plan["branches"]:
        name = branch["name"]
        if name == remote["default"] or name in ("main", "master"):
            raise ValueError("Geschützter Branch")
        existing = remote["refs"].get(name)
        if existing and existing != branch["sha"]:
            raise ValueError("Branch hat einen anderen Stand")
        remote["refs"][name] = branch["sha"]
        persist()
        if branch["pr"]:
            remote["prs"].setdefault(name, f"fixture://pull/{plan['run']}")
            persist()
    if plan.get("findings"):
        remote.setdefault("comments", {}).setdefault(plan["run"], plan["summary"])
        persist()
    return remote


def publish(run, simulate, approve):
    if run["mode"] == "github" and not simulate:
        from . import publisher
        return publisher.publish(run, approve)
    if run["mode"] != "fixture" or run["state"] != "succeeded" or not simulate:
        raise ValueError("Nur erfolgreiche Fixtures mit --simulate zulässig")
    plan = proposal(run)
    approval = policy.digest(plan)
    if not approve:
        return dict(plan=plan, approval=approval)
    if approval != approve:
        raise ValueError("Freigabe passt nicht zum geprüften Stand")
    file = runs.directory(run["id"]) / "simulated-remote.json"
    remote = dict(default="main", refs={}, prs={})
    if file.exists():
        remote = json.loads(file.read_text())
    return apply(plan, remote, lambda: runs.write(file, json.dumps(remote)))
