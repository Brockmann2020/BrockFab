import difflib
import hashlib
import posixpath
from collections import Counter
import json
import re
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
ADR = "docs/adr/0001-example.md"
CASES = ("architecture-ok", "forbidden-code", "forbidden-path", "missing-scope",
         "long", "long-other", "crash", "empty",
         "coding", "investigative", "investigative-docs", "investigative-comment", "investigative-experiment")
ROLES = ("architecture", "investigative", "coding")


REPORT_VERSION = 2
REPORT_FIELDS = {
    "architecture": ("summary", "changes", "rationale", "evidence", "verification",
                     "known_limitations", "open_questions"),
    "coding": ("summary", "changes", "passed_checks", "failed_checks", "skipped_checks",
               "known_limitations", "open_questions"),
    "investigative": ("question_and_scope", "method_and_environment", "observations",
                      "interpretation", "limitations", "conclusions", "reproduction", "references"),
}
# Always present in the output. An empty value means there is nothing to report.
OPTIONAL_FIELDS = {"failed_checks", "skipped_checks", "known_limitations", "open_questions"}


def report_text(role, value):
    fields = REPORT_FIELDS[role]
    if not isinstance(value, dict) or set(value) != set(fields) or any(
            not isinstance(value[k], str) for k in fields):
        raise ValueError("Abschlussbericht unvollständig")
    empty = [k for k in fields if not value[k].strip() and k not in OPTIONAL_FIELDS]
    if empty:
        raise ValueError("Abschlussbericht unvollständig: " + ", ".join(empty))
    text = "\n\n".join(f"## {key.replace('_', ' ').capitalize()}\n{value[key].strip() or 'None reported.'}"
                       for key in fields)
    # Placeholders such as <file> stay readable without becoming HTML.
    return text.replace("<", "&lt;")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def safe_path(name):
    if not isinstance(name, str) or any(
        part in ("", ".", "..") or part.casefold() == ".git"
        or not re.fullmatch(r"[\w. -]+", part) or part.endswith((" ", "."))
        for part in name.split("/")
    ):
        raise ValueError(f"Unsicherer Pfad: {name!r}")
    return name


def snapshot(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Arbeitsbaum fehlt oder ist verlinkt")
    files = {}
    for path in sorted(folder.rglob("*")):
        name = safe_path(path.relative_to(folder).as_posix())
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode) or mode & 0o7111 or path.stat().st_nlink != 1:
            raise ValueError(f"Dateityp oder Modus unzulässig: {name}")
        data = path.read_bytes()
        if b"\0" in data:
            raise ValueError("Binärdatei im Text-Fixture")
        files[name] = [stat.S_IMODE(mode), data.decode()]
    return files


def fixture(case):
    if case not in CASES:
        raise ValueError("Unbekanntes oder deaktiviertes Fixture")
    role = case.split("-")[0]
    if role not in ROLES:
        role = "architecture"
    paths = {
        "architecture": [ADR], "coding": ["example.py"],
        "investigative": ["experiment.py", "docs/result.md"]
    }[role]
    body = (FIXTURES / "task.md").read_text()
    if case == "missing-scope":
        paths = []
        body = body.replace(ADR, "TBD")
    if case == "long-other":
        paths = ["docs/adr/0002-example.md"]
        body = body.replace(ADR, paths[0])
    if case == "investigative-comment":
        paths = []
    if case == "investigative-experiment":
        paths = ["experiment.py"]
    if case == "investigative-docs":
        paths = ["docs/result.md"]
    if role != "architecture":
        body = f"Local {role} fixture. Scope: {paths}"
    prompts = [(ROOT / f"prompts/{name}.md").read_text() for name in
               ("common", role, *(["shell"] if role == "coding" else []))]
    # Preserve issue numbers from saved M0 jobs after retiring Review.
    issue = {"coding": 11, "investigative": 12, "investigative-docs": 13}.get(case, CASES.index(case) + 1)
    return dict(case=case, role=role, paths=paths, body=body, prompts=prompts,
                repo="local/fixture", issue=issue,
                category={"architecture":"adr","coding":"feature","investigative":"investigation"}[role],
                adr_id=("0002" if case == "long-other" else "0001") if role == "architecture" else None,
                result_mode={"investigative":"both","investigative-docs":"report","investigative-comment":"comment","investigative-experiment":"experiment"}.get(case),
                base_sha=digest(snapshot(FIXTURES / "tree")),
                pr_head=None)


def changed_paths(before, after):
    return sorted(name for name in before.keys() | after.keys()
                  if before.get(name) != after.get(name))


def check_links(before, after, changed):
    link = re.compile(r"\[([A-Z]{1,6}-\d+[a-z]?)\]\(([^()\s]+)\)")
    headings = {}
    count = 0
    for name in changed:
        original = before[name][1]
        proposed = after[name][1]
        if link.sub(r"\1", original) != link.sub(r"\1", proposed):
            raise ValueError(f"Wortlaut verändert: {name}")
        existing = Counter(link.findall(original))
        current = Counter(link.findall(proposed))
        if existing - current:
            raise ValueError(f"Bestehender Link verändert: {name}")
        for (_, url), number in (current - existing).items():
            path, _, anchor = url.partition("#")
            dest = posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
            if dest not in after or dest.endswith("AGENTS.md"):
                raise ValueError(f"Linkziel fehlt: {url}")
            if dest not in headings:
                titles = re.findall(r"^#{1,6} (.+)$", after[dest][1], re.M)
                headings[dest] = {re.sub(r"[^\w -]", "", t.lower().strip()).replace(" ", "-")
                                  for t in titles}
            if anchor and anchor not in headings[dest]:
                raise ValueError(f"Anker fehlt: {url}")
            count += number
    if not count:
        raise ValueError("Keine neuen Links")
    return count


def validate(ticket, before, after, result):
    if digest(before) != ticket.get("tree_hash", ticket["base_sha"]):
        raise ValueError("Basis verändert")
    changed = changed_paths(before, after)
    role = ticket["role"]
    if role not in ROLES:
        raise ValueError("Rolle deaktiviert")
    for path in changed:
        safe_path(path)
        if path not in ticket["paths"]:
            raise ValueError(f"Pfad außerhalb der Freigabe: {path}")
        if role == "architecture" and not path.endswith(".md"):
            raise ValueError("Architecture darf nur Markdown ändern")
        if role == "investigative" and path != "experiment.py" and not path.endswith(".md"):
            raise ValueError("Ergebnis muss Markdown sein")
        if path in after and after[path][0] != before.get(path, [0o644])[0]:
            raise ValueError(f"Moduswechsel: {path}")
    if (role == "coding" or ticket.get("backend") == "sbx") and ticket["case"] == "github":
        from . import coding_scope
        coding_scope.validate(ticket, before, after, changed, result)
    if not isinstance(result, dict):
        raise ValueError("Ungültiges Ergebnis")
    if ticket.get("profile") and result.get("effective") != ticket["profile"]:
        raise ValueError("Effektives Profil weicht ab")
    if result.get("status") == "needs_input":
        question = result.get("question")
        if changed or not isinstance(question, str) or not question.strip():
            raise ValueError("Ungültige Rückfrage")
        return {"state": "needs_input", "question": question, "scope": ticket["paths"]}
    findings = result.get("findings")
    summary = result.get("summary")
    if ticket.get("report_version") == REPORT_VERSION:
        summary = report_text(role, summary)
    if (result.get("status") != "ok" or not isinstance(summary, str)
            or not summary.strip() or not isinstance(findings, list)
            or findings):
        raise ValueError("Ungültiges Worker-Ergebnis")
    if role == "architecture" and not ticket["paths"]:
        raise ValueError("Scope fehlt")
    if ticket.get("profile") and "report_version" not in ticket:
        if not all("## " + section in result["summary"] for section in
                   ("Summary", "Changes", "Verification", "Known limitations", "Open questions")):
            raise ValueError("Abschlussbericht unvollständig")
    if ticket["case"] == "github" and changed:
        if any(not after.get(name, [0, ""])[1].strip() and not (ticket.get("backend")=="sbx" and name not in after)
                                             for name in changed):
            raise ValueError("Unzulässige oder leere Dateiänderung")
    if ticket["case"] == "architecture-ok":
        text = after.get(ADR, [None, ""])[1]
        if not all(token in text for token in ("Status: Draft", "constraints.md", "spike.md")):
            raise ValueError("ADR unvollständig")
    if role == "investigative":
        mode = ticket.get("result_mode")
        expected = set(ticket["paths"]) if mode in ("report", "both") else set()
        if mode == "report" and any(not name.endswith(".md") for name in expected):
            raise ValueError("Nur Markdown-Bericht erlaubt")
        if mode in ("both", "experiment"):
            expected.add("experiment.py")
        if set(changed) != expected or not expected <= after.keys():
            raise ValueError("Experiment oder Bericht fehlt oder ist unzulässig")
    outcome = dict(state="succeeded", changed=changed, summary=summary, findings=findings)
    if ticket.get("repo") == "brockmann2020/noesis" and ticket["issue"] == 20:
        outcome["verified_links"] = check_links(before, after, changed)
    return outcome


def diff(before, after):
    output = []
    for path in changed_paths(before, after):
        old = before.get(path, [None, ""])[1].splitlines(True)
        new = after.get(path, [None, ""])[1].splitlines(True)
        output.append(f"diff --git a/{path} b/{path}\n")
        if path not in before:
            output.append("new file mode 100644\n")
        if path not in after:
            output.append("deleted file mode 100644\n")
        for line in difflib.unified_diff(old, new,
                "a/" + path if path in before else "/dev/null",
                "b/" + path if path in after else "/dev/null"):
            output.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(output)
