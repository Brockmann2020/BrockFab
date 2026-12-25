"""Conservative source and publication rules for local Coding sandboxes."""
import hashlib
import re
import unicodedata
from pathlib import PurePosixPath

from . import policy

MAX_FILES = 256
MAX_BYTES = 2_000_000
MAX_FILE = 500 * 1024
LIMITS = {"files": (MAX_FILES,4096), "input_bytes": (MAX_BYTES,24*1024**2),
          "file_bytes": (MAX_FILE,2*1024**2), "change_bytes": (MAX_BYTES,8*1024**2),
          "command_bytes": (65536,65536)}


def limits(rules):
    overrides = rules.get("limits",{})
    if not isinstance(overrides,dict) or overrides.keys() - LIMITS.keys():
        raise ValueError("Invalid Coding limits")
    result = {}
    for key,(default,maximum) in LIMITS.items():
        value = overrides.get(key,default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Invalid Coding limit " + key)
        result[key] = value
    return result

PRIVATE = {".auth", ".aws", ".azure", ".cache", ".claude", ".codex", ".config",
           ".docker", ".gcloud", ".gitconfig", ".gnupg", ".idea", ".kube",
           ".mcp.json", ".netrc", ".npmrc", ".pypirc", ".vscode",
           ".runs", ".ssh", ".state", ".venv", "id_dsa", "id_ecdsa", "id_ed25519",
           "id_rsa", "node_modules", "__pycache__", "venv", "profiles.json"}
PROTECTED = {"agents.md", "claude.md", "gemini.md", "codeowners", "security.md",
             "copilot-instructions.md", "agents", "prompts", "config", "systemd",
             "policy", "policies", "hooks", "agents.override.md", "jenkinsfile"}
ROOT_POLICY = {"factory/" + name + ".py" for name in
               ("policy", "branches", "coding_scope", "publisher", "scheduler", "sbx")}
CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[\w-]{20,}|sk-[\w-]{20,}|AKIA[A-Z0-9]{16})|"
    r"https?://[^/\s]+:[^/\s]+@|"
    r"(?im:^[ \t]*[\"']?[\w-]*(?:password|passwd|secret|access_token|api[_-]?key|token)"
    r"[\"']?\s*[:=]\s*[\"']?[\w+/=.-]{8,})"
)


def isolated(config, role, repo):
    """Coding always uses the VM. Documents use it if the repository has a policy for them."""
    policies = config.get("sbx", {}).get("repositories", {}).get(repo)
    return role == "coding" or (role == "architecture" and isinstance(policies, dict)
                                and "documentation" in policies)


def guarded(run):
    return run.get("role") == "coding" or run.get("backend") == "sbx"


def approved(ticket):
    """Exact document names from the issue scope. Coding never bypasses the name filter."""
    if ticket["role"] != "architecture":
        return frozenset()
    return frozenset(name for name in {*ticket["paths"], *ticket["evidence"]} if name.endswith(".md"))


def profile(config, repo, role="coding"):
    rules = config.get("sbx", {}).get("repositories", {}).get(repo)
    if role == "architecture" and isinstance(rules, dict):
        rules = rules.get("documentation")
    if not isinstance(rules, dict):
        raise ValueError("Keine freigegebene Coding-Richtlinie für dieses Repo")
    limits(rules)
    if type(rules.get("allow_delete",False)) is not bool:
        raise ValueError("Invalid deletion setting")
    for key in ("publish", "exclude"):
        entries = rules.get(key, [])
        if not isinstance(entries, list) or (key == "publish" and not entries):
            raise ValueError("Coding-Pfade fehlen oder sind ungültig")
        for entry in entries:
            if not isinstance(entry, str):
                raise ValueError("Ungültige Coding-Pfadregel")
            policy.safe_path(entry.removesuffix("/"))
    checks = rules.get("checks")
    if (not isinstance(checks, list) or not 1 <= len(checks) <= 32 or
            any(not isinstance(cmd, str) or not cmd.strip() or len(cmd.encode()) > 65000 or "\0" in cmd for cmd in checks)):
        raise ValueError("Verbindliche Coding-Tests fehlen")
    for check in checks:
        text("trusted check", check)
    return rules


def matches(path, entries):
    return any(path.startswith(rule) if rule.endswith("/") else path == rule for rule in entries)


def private(name, rules, named=frozenset()):
    parts = name.casefold().split("/")
    return (matches(name, rules.get("exclude", [])) or
            any(p in PRIVATE or p.startswith((".env", ".git-credentials"))
                or p.endswith((".env", ".key", ".pem", ".p12", ".pfx", ".jks", ".kdbx", ".sqlite", ".db"))
                # Only this guess from a word in the name yields to an exact approval.
                or name not in named and re.search(r"(^|[._-])(auth|credentials?|secrets?|tokens?|passwords?)([._-]|$)", p)
                for p in parts))


def targets(paths, rules, named=frozenset()):
    if not paths:
        raise ValueError("Coding-Schreibziele fehlen")
    for path in paths:
        parts = policy.safe_path(path).casefold().split("/")
        if (not matches(path, rules["publish"]) or private(path, rules, named)
                or path.casefold() in ROOT_POLICY
                or any(p in PROTECTED or p.startswith((".", "policy.")) for p in parts)):
            raise ValueError(f"Geschützter oder nicht freigegebener Coding-Pfad: {path}")


def select(tree, evidence, paths, rules, named=frozenset()):
    """Expand only through the trusted Git tree. Never enumerate a host checkout."""
    targets(paths, rules, named)
    cap = limits(rules)
    selected = set()
    seen = set()
    for entry in tree:
        name = policy.safe_path(entry["path"])
        key = unicodedata.normalize("NFC", name.casefold())
        if key in seen:
            raise ValueError("Mehrdeutige Pfade im Git-Baum")
        seen.add(key)
        if entry["type"] == "tree":
            if name in paths:
                raise ValueError("Ordner als Schreibziel")
            continue
        if private(name, rules, named):
            if PurePosixPath(name).name.casefold() == "agents.md":
                raise ValueError("Agentenanweisungen dürfen nicht ausgeschlossen werden")
            continue
        if entry["type"] != "blob" or entry["mode"] != "100644":
            raise ValueError(f"Nicht unterstützter Git-Dateityp oder Modus: {name}")
        if type(entry["size"]) is not int or not 0 <= entry["size"] <= cap["file_bytes"]:
            raise ValueError(f"Zu große Coding-Quelle: {name}")
        selected.add(name)
    if any(unicodedata.normalize("NFC", p.casefold()) in seen and p not in selected for p in paths):
        raise ValueError("Ausgeschlossenes oder mehrdeutiges Coding-Ziel")
    if len(selected) > cap["files"]:
        raise ValueError("Zu viele Coding-Quellen")
    if not set(evidence) <= selected:
        raise ValueError("Coding-Quelle fehlt oder ist ausgeschlossen")
    return selected


def text(name, body):
    if "\0" in body or CREDENTIAL.search(body):
        raise ValueError(f"Binärdatei oder möglicher Zugangsschlüssel in {name}")


def validate_tree(tree, rules, before=None, named=frozenset()):
    """Never drop generated files from an exported delta."""
    cap = limits(rules)
    if before is not None:
        changed = policy.changed_paths(before,tree)
        if sum(len(tree[name][1].encode()) for name in changed if name in tree) > cap["change_bytes"]:
            raise ValueError("Exported changes too large")
        if before.keys() - tree.keys() and not rules.get("allow_delete", False):
            raise ValueError("Deletion or rename disabled")
    if len(tree) > cap["files"]:
        raise ValueError("Zu viele Dateien in der Coding-Ausgabe")
    total = 0
    seen = set()
    for path, (mode, body) in tree.items():
        key = unicodedata.normalize("NFC", policy.safe_path(path).casefold())
        if key in seen or private(path, rules, named) or mode != 0o644:
            raise ValueError(f"Mehrdeutiger, privater oder unzulässiger Coding-Pfad: {path}")
        seen.add(key)
        size = len(body.encode())
        total += size
        if size > cap["file_bytes"] or total > cap["input_bytes"] + (cap["change_bytes"] if before is not None else 0):
            raise ValueError("Coding-Ausgabe zu groß")
        text(path, body)


def validate(ticket, before, after, changed, result):
    rules = ticket.get("coding_scope")
    categories = {"coding": ("feature", "bug"), "architecture": ("adr", "documentation")}
    if (ticket.get("backend") != "sbx" or ticket.get("report_version") != policy.REPORT_VERSION
            or (ticket.get("admission") or {}).get("status") != "Todo"
            or ticket.get("category") not in categories.get(ticket["role"], ())
            or profile(ticket, ticket["repo"], ticket["role"]) != rules):
        raise ValueError("Coding-Auftrag ist nicht für sbx autorisiert")
    named = approved(ticket)
    targets(ticket["paths"], rules, named)
    validate_tree(before, rules, None, named)
    validate_tree(after, rules, before, named)
    if changed:
        targets(changed, rules, named)
    if not isinstance(result, dict):
        raise ValueError("Coding-Ergebnis fehlt")
    records = result.get("evidence")
    if not isinstance(records, list) or len(records) > 256:
        raise ValueError("Ungültige Coding-Testnachweise")
    hashes = {"command_sha256", "stdout_sha256", "stderr_sha256"}
    for record in records:
        if (not isinstance(record, dict) or set(record) != hashes | {"exit_code"}
                or type(record["exit_code"]) is not int or not 0 <= record["exit_code"] <= 255
                or any(not isinstance(record[key], str)
                       or not re.fullmatch("[a-f0-9]{64}", record[key]) for key in hashes)):
            raise ValueError("Ungültiger Coding-Testnachweis")
    if changed:
        checks = rules["checks"]
        expected = [hashlib.sha256(cmd.encode()).hexdigest() for cmd in checks]
        tail = records[-len(checks):]
        if [x["command_sha256"] for x in tail] != expected or any(x["exit_code"] for x in tail):
            raise ValueError("Erforderliche Coding-Tests fehlen oder sind fehlgeschlagen")


def verify_binding(run, ticket, config):
    if (run.get("backend") != "sbx" or run.get("sandbox_id") != "bf-" + run["id"]
            or not isinstance(ticket.get("owner_key"), str)
            or not re.fullmatch("[0-9a-f]{32}", ticket["owner_key"])
            or run.get("owner_key") != ticket["owner_key"]
            or run.get("sbx") != ticket["sbx"] or ticket["sbx"] != config.get("sbx")
            or config["sbx"].get("enabled") is not True
            or config["sbx"].get("isolation_verified") is not True
            or config.get("scheduler", {}).get("enabled") is not True
            or profile(config, run["repo"], run["role"]) != ticket["coding_scope"]):
        raise ValueError("Coding-Sandbox oder Freigabe verändert")
