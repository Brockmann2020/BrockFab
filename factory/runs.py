import fcntl
import json
import os
import re
import shutil
import tarfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import policy, runtime
from .providers import cli

ACTIVE = {"queued", "running", "validating", "stopping"}


def now():
    return datetime.now(timezone.utc).isoformat()


def root():
    state = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state"))
    return state / "ai-factory/runs"


@contextmanager
def lock():
    folder = root()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def directory(run_id):
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise ValueError("Ungültige Run-ID")
    return root() / run_id


def write(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(data)
    temporary.replace(path)


def save(run, **changes):
    run.update(changes, updated=now())
    write(directory(run["id"]) / "status.json", json.dumps(run, indent=2))


def load(run_id):
    return json.loads((directory(run_id) / "status.json").read_text())


# Upper bounds in seconds. A document is one answer, Coding is a loop with builds and tests.
MAX_TIMEOUT = 1200
MAX_CODING_TIMEOUT = 3600


class Stalled(TimeoutError):
    """The provider showed no activity although the run still had time left."""


def spawn(case, timeout, profile=None, reason=None, *, snapshot=None, run_id=None):
    longest = MAX_CODING_TIMEOUT if snapshot and snapshot[0]["role"] == "coding" else MAX_TIMEOUT
    if not 1 <= timeout <= longest:
        raise ValueError(f"Timeout muss zwischen 1 und {longest} Sekunden liegen")
    if snapshot:
        ticket, tree = snapshot
        if not profile or ticket["role"] not in policy.ROLES or case != "github":
            raise ValueError("Ungültiger Snapshot-Auftrag")
    else:
        ticket, tree = policy.fixture(case), policy.FIXTURES / "tree"
    records = [load(p.parent.name) for p in root().glob("*/status.json")]
    active = [r for r in records if r["state"] in ACTIVE]
    from . import github
    if len(active) >= github.settings().get("scheduler",{}).get("slots",2):
        raise ValueError("Alle Slots belegt")
    for run in active:
        if ticket["repo"] != run["repo"]:
            continue
        if ticket["issue"] == run["issue"] or set(ticket["paths"]) & set(run["scope"]):
            raise ValueError("Aufgabe oder Schreibpfad bereits aktiv")
    if snapshot and any(r["mode"] == "github" and r["repo"] == ticket["repo"]
                        and r["issue"] == ticket["issue"] and r["state"] == "ready_for_publish"
                        for r in records):
        raise ValueError("Ausstehende Veröffentlichung zuerst klären")
    if snapshot and not ticket.get("admission") and github.settings()["scheduler"].get("enabled"):
        raise ValueError("Bei aktivem Scheduler nur Todo-Aufträge")
    isolated = bool(snapshot and ticket["role"] == "coding")
    if isolated:
        config = github.settings()
        if (not run_id or not ticket.get("admission") or ticket.get("backend") != "sbx"
                or ticket["admission"]["status"] != "Todo" or profile["provider"] not in cli.VERSIONS):
            raise ValueError("Coding requires a scheduled sbx assignment")
        ticket.update(sbx=config["sbx"], owner_key=uuid.uuid4().hex)
    if profile:
        if not snapshot and (case != "architecture-ok" or ticket["paths"] != [policy.ADR]):
            raise ValueError("Echte Worker sind nur für architecture-ok zugelassen")
        ticket["profile"] = profile
    run_id = run_id or uuid.uuid4().hex
    folder = directory(run_id)
    folder.mkdir(mode=0o700)
    source = folder / "source"
    shutil.copytree(tree, source / "tree", symlinks=True)
    if policy.digest(policy.snapshot(source / "tree")) != ticket.get("tree_hash", ticket["base_sha"]):
        raise ValueError("Arbeitskopie weicht von geprüfter Basis ab")
    if profile:
        ticket["report_version"] = policy.REPORT_VERSION
        schema = cli.coding_schema() if isolated else cli.worker_schema(ticket["role"], bool(snapshot))
        (source / "schema.json").write_text(json.dumps(schema))
    from . import branches, github, lifecycle
    ticket.update(id=run_id, captured=now())
    if not snapshot:
        branches.freeze(ticket, github.settings())
    ticket["branches"] = branches.assign(ticket, github.settings())
    (source / "input.json").write_text(json.dumps(ticket, indent=2))
    run = {key: ticket[key] for key in ("id", "repo", "role", "issue", "base_sha", "pr_head")}
    run.update({key: ticket[key] for key in branches.BIND})
    run["admission"] = ticket.get("admission")
    requested = profile or {"provider": "fake"}
    run.update(mode="github" if snapshot else "fixture", snapshot=ticket.get("snapshot"),
               profile=requested, requested_profile=requested,
               branches=ticket["branches"], effective_profile=None, profile_reason=reason, scope=ticket["paths"],
               timeout=timeout, created=now(), input_hash=policy.digest(ticket),
               container=None, exit_code=None, checks=[], links=[], artifacts=str(folder))
    if isolated:
        run.update(backend="sbx", sandbox_id="bf-"+run_id, sbx=ticket["sbx"],
                   owner_key=ticket["owner_key"], deadline=time.time()+timeout)
    else:
        run["backend"] = "docker"
    job = runtime.backend(run)
    job.ready()
    save(run, state="queued")
    if snapshot:
        lifecycle.claim(run)
    try:
        cid = job.create()
        if isolated:
            save(run, state="running", started=now(), stage="launch")
        else:
            save(run, container=cid)
            if ticket.get("admission"):
                from . import scheduler
                scheduler.confirm(run,ticket)
        job.start(source)
        if isolated:
            return run
        save(run, state="running", started=now())
        if snapshot:
            lifecycle.sync(run)
    except (RuntimeError, OSError, ValueError) as exc:
        if isolated:
            save(run, state="failed", error="Coding launch failed before supervisor start")
            raise
        save(run, error=str(exc))
        if not run["container"] and "Zeitlimit" not in str(exc):
            save(run, state="failed")
            if snapshot:
                lifecycle.sync(run)
            return run
        return refresh(run_id)
    return run


def validate(run):
    folder = directory(run["id"])
    source = folder / "source"
    ticket = json.loads((source / "input.json").read_text())
    if policy.digest(ticket) != run["input_hash"]:
        raise ValueError("Ticket nachträglich verändert")
    output = folder / "output"
    runtime.backend(run).collect(output)
    result = json.loads((output / "result.json").read_text())
    before = policy.snapshot(source / "tree")
    after = policy.snapshot(output / "tree")
    outcome = policy.validate(ticket, before, after, result)
    if run["mode"] == "github" and outcome["state"] == "succeeded" and (outcome.get("changed") or ticket.get("result_mode") == "comment"):
        outcome["state"] = "ready_for_publish"
    if run["mode"] == "github" and outcome["state"] == "succeeded" and not outcome["changed"]:
        outcome.update(state="needs_input", question="No changes required. Please review this outcome.\n\n" + outcome["summary"])
    if run.get("backend") == "sbx":
        outcome["evidence"] = result["evidence"]
    outcome["effective_profile"] = result.get("effective", {"provider": "fake"})
    write(folder / "changes.diff", policy.diff(before, after))
    return dict(**outcome, checks=["input", "base", "paths", "modes", "result"],
                output_hash=policy.digest([after, result]))


def cleanup(run):
    if not run["container"] or run.get("removed"):
        return
    try:
        runtime.backend(run).cleanup()
    except FileNotFoundError:
        pass
    except RuntimeError as exc:
        save(run, cleanup_error=str(exc))
        return
    run.pop("cleanup_error", None)
    save(run, removed=True)


def refresh(run_id, stop=False):
    run = load(run_id)
    job = runtime.backend(run)
    if run.get("backend") == "sbx":
        from . import coding
        return coding.refresh(run, job, stop)
    if run["state"] not in ACTIVE:
        cleanup(run)
        return run
    cid = job.cid
    folder = directory(run_id)
    try:
        state = job.inspect()
        if not run["container"]:
            save(run, container=cid)
        if state["Running"]:
            if not stop and run["state"] != "stopping":
                if run["state"] == "queued":
                    save(run, state="running")
                return run
            save(run, state="stopping")
            job.cancel()
            state = job.inspect()
            if state["Running"]:
                return run
        write(folder / "logs.txt", runtime.logs(cid))
        code = state["ExitCode"]
        save(run, exit_code=code, container_status=state["Status"], finished=state["FinishedAt"])
        if state["Status"] != "exited":
            save(run, state="failed", error=run.get("error", "Container nicht gestartet"))
        elif run["state"] == "stopping":
            save(run, state="cancelled")
        elif code == 124:
            save(run, state="timed_out")
        elif code:
            error = f"Worker-Exit {code}"
            error = cli.explain(run["profile"]["provider"], code, error)
            save(run, state="failed", error=error)
        else:
            save(run, state="validating")
            try:
                save(run, **validate(run))
            except (ValueError, OSError, tarfile.TarError, RecursionError) as exc:
                save(run, state="failed", error=str(exc))
    except FileNotFoundError:
        save(run, state="failed", error=run.get("error", "Container ohne Ergebnis verschwunden"),
             removed=True)
    cleanup(run)
    if run["mode"] == "github" and not (run.get("admission") and run["state"] == "needs_input"):
        from . import lifecycle
        lifecycle.sync(run)
    return run


def all_runs():
    return [refresh(path.parent.name) for path in sorted(root().glob("*/status.json"))]


def artifact(run, name):
    if name == "logs" and run["state"] == "running" and run.get("backend") != "sbx":
        return runtime.logs(run["container"])
    if name == "diff" and run["state"] not in ("ready_for_publish", "succeeded"):
        raise ValueError("Kein validierter Diff verfügbar")
    path = directory(run["id"]) / {"diff": "changes.diff", "logs": "logs.txt"}[name]
    return path.read_text() if path.exists() else ""


def purge(run):
    if run.get("admission"):
        raise ValueError("Scheduler-Nachweis muss erhalten bleiben")
    if run["state"] in ACTIVE or (run["container"] and not run.get("removed")):
        raise ValueError("Run noch aktiv oder Container nicht aufgeräumt")
    shutil.rmtree(directory(run["id"]))
    return {"deleted": run["id"]}
