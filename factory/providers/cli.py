"""Provider protocols for isolated containers. No credential lookup or host execution."""
import json
import re
import time

from .. import runtime

VERSIONS = {"codex": "0.179.0", "claude": "2.1.353"}
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["status", "question", "summary", "markdown"],
    "properties": {
        "status": {"type": "string", "enum": ["ok", "needs_input"]},
        "question": {"type": "string"}, "summary": {"type": "string"},
        "markdown": {"type": "string"}
    }
}
EDIT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["status", "question", "summary", "edits"],
    "properties": {**{k: v for k, v in SCHEMA["properties"].items() if k != "markdown"},
                   "edits": {"type": "array", "items": {
                       "type": "object", "additionalProperties": False,
                       "required": ["path", "old", "new"],
                       "properties": {key: {"type": "string"} for key in ("path", "old", "new")}
                   }}}
}


def worker_schema(role, edits):
    from ..policy import REPORT_FIELDS
    base = EDIT_SCHEMA if edits else SCHEMA
    fields = REPORT_FIELDS[role]
    report = {"type": "object", "additionalProperties": False, "required": list(fields),
              "properties": {key: {"type": "string"} for key in fields}}
    return {**base, "properties": {**base["properties"], "summary": report}}


def coding_schema(role="coding"):
    """Only the script is sent to the execution VM by the trusted host."""
    report = worker_schema(role, True)["properties"]["summary"]
    return {
        "type": "object", "additionalProperties": False,
        "required": ["status", "question", "summary", "script"],
        "properties": {
            "status": {"type": "string", "enum": ["command", "ok", "needs_input"]},
            "question": {"type": "string"}, "summary": report, "script": {"type": "string"}
        }
    }


ERRORS = {
    10: "ChatGPT-Gerätelogin fehlt. bash docker/login-codex.sh ausführen.",
    11: "ChatGPT Plus im Worker nicht bestätigt",
    12: "Modell oder Denkstufe nicht verfügbar oder geändert",
    13: "Unerwartete Werkzeuganfrage",
    14: "Codex-Turn fehlgeschlagen",
    15: "Kontingent oder Rate-Limit erreicht",
    16: "Codex-Ausgabe ungültig",
    17: "Codex-Protokollfehler",
    18: "Codex hat keine Standardgeschwindigkeit bestätigt",
}
CLAUDE_ERRORS = {
    10: "Claude-Abo-Login fehlt oder ist abgelaufen. bash docker/login-claude.sh ausführen.",
    11: "Claude Pro, Max oder Ultra im Worker nicht bestätigt",
    12: "Modell oder Denkstufe nicht verfügbar oder geändert",
    13: "Unerwartete Werkzeuganfrage",
    14: "Claude-Turn fehlgeschlagen",
    15: "Kontingent, Rate-Limit oder kostenpflichtige Zusatznutzung erreicht",
    16: "Claude-Ausgabe ungültig",
    17: "Claude-Protokollfehler",
    18: "Claude hat keine Standardgeschwindigkeit bestätigt",
    19: "Claude-Zugang läuft vor Auftragsende ab. Nach Ablauf mit check-profile erneuern.",
}
# Beyond the run timeout: preparation, VM start and the margin checked by the adapter.
LOGIN_MARGIN = 600
AUTHENTICATION = {"codex": "chatgpt", "claude": "claude.ai"}


def explain(provider, code, default):
    return {"codex": ERRORS, "claude": CLAUDE_ERRORS}.get(provider, {}).get(code, default)


def resolve(config, role, override=None, reason=None, provider=None, *, fixture=False):
    options = config["roles"].get(role, {})
    if role == "review" or options.get("enabled") is not True:
        raise ValueError("Rolle deaktiviert")
    pilot = options.get("fixture_profile") if fixture else None
    name = override or pilot or options.get("profile") or config["default"]
    if name not in config["profiles"]:
        raise ValueError("Unbekanntes Profil")
    if name not in options.get("authorized", []):
        raise ValueError("Profil für Rolle nicht freigegeben")
    if name == "sol-low" and not fixture:
        raise ValueError("sol-low ist nur für lokale Funktionstests freigegeben")
    entry = config["profiles"][name]
    if provider and entry["provider"] != provider:
        raise ValueError("Provider weicht vom Profil ab")
    if not all(isinstance(entry.get(k), str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", entry[k])
               for k in ("provider", "model", "effort")):
        raise ValueError("Ungültiges Profil")
    if "astra" in entry["model"] and not (reason or "").strip():
        raise ValueError("Astra benötigt eine Begründung")
    if entry.get("service_tier", "default") != "default":
        raise ValueError("Nur Standardgeschwindigkeit ist freigegeben")
    return dict(provider=entry["provider"], model=entry["model"], effort=entry["effort"],
                service_tier="default")


def verify(profile, image=None):
    if profile.get("service_tier") != "default":
        raise ValueError("Standardgeschwindigkeit erforderlich")
    provider = profile["provider"]
    if provider not in runtime.WORKERS:
        raise ValueError("Unbekannter Anbieter")
    default, home = runtime.WORKERS[provider]
    details = json.loads(runtime.docker(
        "run", "--rm", "--pull=never", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--mount", home, image or default, "check"))
    if "error" in details:
        code = {"login": 10, "plan": 11}.get(details["error"], 17)
        raise RuntimeError(explain(provider, code, "Protokollfehler"))
    if details.get("authentication") != AUTHENTICATION[provider]:
        raise RuntimeError(explain(provider, 10, "Login fehlt"))
    for entry in details["models"]:
        if entry["model"] == profile["model"] and profile["effort"] in entry["efforts"]:
            report = dict(available=True, profile=profile, authentication=AUTHENTICATION[provider], name=entry["name"])
            return dict(report, expires=details["expires"]) if "expires" in details else report
    raise ValueError(f"{ERRORS[12]}: {profile['model']} / {profile['effort']}")


def renew(profile, image, timeout):
    """Renew a Claude login where it can be stored. True if it outlasts a read-only Coding run."""
    expires = verify(profile, image).get("expires")
    if type(expires) is not int:
        raise ValueError("Claude-Image meldet kein Login-Ende. Neu bauen und claude_image pinnen.")
    return expires / 1000 > time.time() + timeout + LOGIN_MARGIN


def probe(provider):
    version = VERSIONS[provider]
    actual = runtime.docker("run", "--rm", "--pull=never", "--network=none",
                            "--cap-drop=ALL", "--security-opt=no-new-privileges",
                            "ai-factory-providers:local", provider, "--version")
    return {"version": version, "available": version in actual.split(),
            "authentication": "unchecked"}


def invocation(profile, role):
    if role == "review":
        raise ValueError("Rolle deaktiviert")
    provider = profile["provider"]
    model, effort = profile["model"], profile["effort"]
    if profile.get("approved") is not True or not all(
        isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", value)
        for value in (model, effort)
    ):
        raise ValueError("Profil unvollständig oder nicht freigegeben")
    if provider == "codex":
        sandbox = "read-only" if role == "architecture" else "workspace-write"
        return ["codex", "exec", "--disable", "fast_mode", "--disable", "ultrafast_mode",
                "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "--skip-git-repo-check", "--sandbox", sandbox, "--model", model,
                "-c", f'model_reasoning_effort="{effort}"', "--output-schema",
                "/input/schema.json", "--output-last-message", "/job/result.json", "-"]
    if provider == "claude":
        tools = "Read,Grep,Glob,Edit,Write"
        return ["claude", "-p", "--model", model, "--effort", effort,
                "--strict-mcp-config", "--no-session-persistence", "--tools", tools,
                "--output-format", "json", "--json-schema", json.dumps(SCHEMA)]
    raise ValueError("Unbekannter Anbieter")


def decode(provider, payload, exit_code=0):
    if exit_code:
        message = payload.lower()
        for category, tokens in (("Login", ("auth", "login", "sign in")),
                                 ("Kontingent", ("quota", "limit", "429")),
                                 ("Profil", ("model", "effort"))):
            if any(token in message for token in tokens):
                raise RuntimeError(f"{provider}: {category} prüfen")
        raise RuntimeError(f"{provider}: Exit {exit_code}")
    data = json.loads(payload)
    if provider == "claude":
        if not isinstance(data, dict) or data.get("is_error"):
            raise ValueError("Claude-Fehler")
        data = data.get("structured_output")
    if not isinstance(data, dict) or not set(SCHEMA["required"]) <= data.keys():
        raise ValueError("Strukturierte Antwort fehlt")
    return data
