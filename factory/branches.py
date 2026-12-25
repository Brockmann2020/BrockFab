"""Host assignments are frozen at dispatch and rederived before publication."""
from pathlib import Path
import copy
import fnmatch
import json
import re
import subprocess

from . import policy, runs

TYPES = {"Architecture": ("architecture", "adr"), "Documentation": ("architecture", "documentation"),
         "Bug": ("coding", "bug"), "Feature": ("coding", "feature"),
         "Investigation": ("investigative", "investigation")}
DEFAULTS = {"adr": "adr/{adr}-{issue}-{run}", "documentation": "docs/issue-{issue}-{run}",
            "feature": "feat/{issue}-{run}", "bug": "bug/{issue}-{run}",
            "experiment": "spike/experiment/{issue}-{run}", "result": "spike/result/{issue}-{run}"}
MODES = {"comment": (), "experiment": ("experiment",), "report": ("result",),
         "both": ("experiment", "result")}
BIND = ("category", "adr_id", "result_mode", "branch_policy", "policy_hash")


def request(issue, paths, rules=None):
    name = (issue.get("type") or {}).get("name")
    if name not in TYPES:
        raise ValueError("Unbekannter oder fehlender Issue-Typ")
    role, category = TYPES[name]
    body = issue.get("body") or ""
    adr = None
    mode = None
    if category == "adr":
        ids = re.findall(r"(?im)^ADR ID:[ \t]*([^\n]*)$", body)
        template = (rules or {}).get("templates",{}).get("adr",DEFAULTS["adr"])
        if not ids and "{adr}" not in template:
            if not paths or not all("adr" in Path(p).parts for p in paths):
                raise ValueError("Expliziter ADR-Scope erforderlich")
            return dict(role=role, category=category, adr_id=None, result_mode=None, issue_type=name)
        if len(ids) != 1 or not re.fullmatch("[0-9]{4}", ids[0].strip()):
            raise ValueError("Genau eine ADR ID: NNNN erforderlich")
        adr = ids[0].strip()
        if not any(Path(path).name.startswith(adr + "-") for path in paths):
            raise ValueError("ADR fehlt im Scope")
    if category == "investigation":
        modes = re.findall(r"(?im)^Result mode:[ \t]*([^\n]*)$", body)
        mode = modes[0].strip() if modes else "comment"
        if len(modes) > 1 or mode not in MODES:
            raise ValueError("Unklarer Ergebnisumfang")
    return dict(role=role, category=category, adr_id=adr, result_mode=mode, issue_type=name)


def freeze(ticket, config):
    rules = config.get("branches", {}).get(ticket["repo"], {})
    ticket.update(branch_policy=copy.deepcopy(rules), policy_hash=policy.digest([2, rules]))


def check_ref(name):
    if (not isinstance(name,str) or not name or name.startswith("-") or name == "HEAD" or "\0" in name
            or subprocess.run(["git", "check-ref-format", "refs/heads/" + name],
                              capture_output=True).returncode):
        raise ValueError(f"Ungültiger Branch {name!r}")


def assign(ticket, config):
    role, issue, rid = ticket["role"], ticket["issue"], ticket["id"]
    if (role not in policy.ROLES or type(issue) is not int or issue < 1
            or not re.fullmatch("[0-9a-f]{32}", rid)):
        raise ValueError("Ungültige Branch-Zuordnung")
    category = ticket.get("category")
    if (role, category) not in TYPES.values():
        raise ValueError("Rolle oder Kategorie ungültig")
    if ticket.get("issue_type") and TYPES.get(ticket["issue_type"]) != (role, category):
        raise ValueError("Issue-Typ weicht ab")
    adr = ticket.get("adr_id")
    if adr is not None and (category != "adr" or not re.fullmatch("[0-9]{4}", adr)):
        raise ValueError("Ungültige ADR-ID")
    mode = ticket.get("result_mode")
    if role == "investigative":
        if mode not in MODES:
            raise ValueError("Ergebnismodus fehlt")
        artifacts = MODES[mode]
    else:
        if mode is not None:
            raise ValueError("Unerlaubter Ergebnismodus")
        artifacts = (category,)
    current = config.get("branches", {}).get(ticket["repo"], {})
    rules = ticket.get("branch_policy", current)
    if "branch_policy" in ticket and policy.digest([2, rules]) != ticket["policy_hash"]:
        raise ValueError("Branch-Regeln verändert")
    overrides = rules.get("templates", {})
    if set(overrides) - DEFAULTS.keys():
        raise ValueError("Unbekannte Branch-Vorlage")
    blocked = {"main", "master", ticket.get("base"), ticket.get("default_branch")}
    names = {}
    for kind in artifacts:
        template = overrides.get(kind, DEFAULTS[kind])
        prefix = DEFAULTS[kind].split("{")[0].rsplit("/", 1)[0] + "/"
        if (not template.startswith(prefix) or template.count("{run}") != 1
                or template.count("{issue}") != 1
                or re.search(r"[{}]", re.sub(r"\{(?:issue|adr|run)\}", "", template))
                or ("{adr}" in template and (kind != "adr" or not adr))):
            raise ValueError("Ungültige Branch-Vorlage oder fehlende ADR-ID")
        name = template.format(issue=issue, run=rid, adr=adr)
        check_ref(name)
        if name in blocked or name in names.values() or any(
                fnmatch.fnmatchcase(name, pattern) for rule in (current, rules)
                for pattern in rule.get("protected", [])):
            raise ValueError("Geschützter Branch oder Kollision")
        names[kind if role == "investigative" else role] = name
    return names


def verify(run, config):
    ticket = json.loads((runs.directory(run["id"]) / "source/input.json").read_text())
    if any(k not in ticket or k not in run or ticket[k] != run[k] for k in BIND):
        raise ValueError("Altauftrag oder geänderte Zuordnung – nur lesbar")
    if (policy.digest(ticket) != run["input_hash"] or ticket["paths"] != run["scope"]
            or any(ticket[k] != run[k] for k in ("id", "role", "repo", "issue", "base_sha"))):
        raise ValueError("Auftrag oder Scope verändert")
    if run["mode"] == "github":
        check_ref(ticket["base"])
        if (ticket.get("case") != "github" or ticket["snapshot"] != run["snapshot"]
                or run["repo"] not in [r.lower() for r in config["repositories"]]):
            raise ValueError("Repo oder Snapshot nicht freigegeben")
        if ticket.get("backend", "docker") != run.get("backend", "docker"):
            raise ValueError("Ausführungsumgebung verändert")
    if (ticket.get("admission") != run.get("admission")
            or ticket.get("profile", {"provider":"fake"}) != run.get("profile")):
        raise ValueError("Freigabe oder Profil verändert")
    names = assign(ticket, config)
    if run.get("branches") != names or ticket.get("branches") != names:
        raise ValueError("Branch-Zuordnung verändert")
    return ticket
