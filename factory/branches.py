"""Host assignments are frozen at dispatch and rederived before publication."""
import fnmatch
import json
import re
import subprocess

from . import policy, runs

DEFAULTS = {
    "architecture": "architecture/{issue}-{run}",
    "coding": "coding/{issue}-{run}",
    "experiment": "spike/{issue}-{run}-experiment",
    "result": "spike/{issue}-{run}-result",
}


def check_ref(name):
    if (not name or name.startswith("-") or name == "HEAD" or "\0" in name
            or subprocess.run(["git", "check-ref-format", "refs/heads/" + name],
                              capture_output=True).returncode):
        raise ValueError(f"Ungültiger Branch {name!r}")


def assign(ticket, config):
    role, issue, rid = ticket["role"], ticket["issue"], ticket["id"]
    if (role not in policy.ROLES or type(issue) is not int or issue < 1
            or not re.fullmatch("[0-9a-f]{32}", rid)):
        raise ValueError("Ungültige Branch-Zuordnung")
    rules = config.get("branches", {}).get(ticket["repo"], {})
    templates = DEFAULTS | rules.get("templates", {})
    names = {}
    for kind, template in templates.items():
        if (kind not in DEFAULTS or template.count("{run}") != 1
                or len(re.findall(r"\{issue(?::04d)?\}", template)) != 1
                or re.search(r"[{}]", re.sub(r"\{(?:issue(?::04d)?|run)\}", "", template))):
            raise ValueError("Ungültige Branch-Vorlage")
        name = template.format(issue=issue, run=rid)
        check_ref(name)
        if name in names.values():
            raise ValueError("Branch-Kollision")
        names[kind] = name
    kinds = [role]
    if role == "investigative":
        kinds = ["result"] if ticket["case"] == "investigative-docs" else ["experiment", "result"]
    blocked = {"main", "master", ticket.get("base"), ticket.get("default_branch")}
    for kind in kinds:
        if names[kind] in blocked or any(fnmatch.fnmatchcase(names[kind], pattern)
                                         for pattern in rules.get("protected", [])):
            raise ValueError("Geschützter Branch")
    return {kind: names[kind] for kind in kinds}


def verify(run, config):
    ticket = json.loads((runs.directory(run["id"]) / "source/input.json").read_text())
    if (policy.digest(ticket) != run["input_hash"] or ticket["paths"] != run["scope"]
            or any(ticket[k] != run[k] for k in ("id", "role", "repo", "issue", "base_sha"))):
        raise ValueError("Auftrag oder Scope verändert")
    if run["mode"] == "github":
        check_ref(ticket["base"])
        if (ticket.get("case") != "github" or ticket["snapshot"] != run["snapshot"]
                or run["repo"] not in [r.lower() for r in config["repositories"]]):
            raise ValueError("Repo oder Snapshot nicht freigegeben")
    names = assign(ticket, config)
    if run.get("branches") != names or ticket.get("branches") != names:
        raise ValueError("Branch-Zuordnung verändert")
    return ticket
