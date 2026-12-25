"""One host scheduler, durable claims, no model involved in routing."""
import argparse
import contextlib
import fcntl
import json
import random
import sqlite3
import time
import uuid

from . import board, branches, coding_scope, github, policy, prepare, publisher, runs
from .providers import cli

ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError)
CLIENTS = {"OpenAI": "codex", "Anthropic": "claude"}
TERMINAL = ("reconciled", "cancelled")


def provider_choice(requested, approved, paused):
    order = [requested] if requested else list(board.OPTIONS["Provider"])
    supported = [p for p in order if p in approved]
    if not supported:
        raise ValueError("Provider nicht freigegeben")
    return next((p for p in supported if p not in paused), supported[0])


def ladders(opts):
    """Default effort and mapping of each provider approved in trusted configuration."""
    approved = {"OpenAI": ("Low", opts["effort"])}
    extra = opts.get("anthropic", {})
    if extra.get("enabled") is True:
        # Incomplete settings must only stop tickets that select this provider.
        approved["Anthropic"] = (extra.get("default"), extra.get("effort") or {})
    return approved


def route(row, config, paused=(), *, check_runtime=True):
    if row["kind"] not in branches.TYPES or row["types"].get(row["kind"]) != row["type_id"]:
        raise ValueError("Issue-Typ fehlt oder ist unbekannt")
    role, category = branches.TYPES[row["kind"]]
    opts = config["scheduler"]
    values = row["settings"]
    approved = ladders(opts)
    # An empty field stays on OpenAI. Switching the subscription needs an explicit choice.
    provider = provider_choice(values["Provider"] or "OpenAI", set(approved), paused)
    default, profiles = approved[provider]
    effort = values["Effort"] or default
    if effort not in profiles:
        raise ValueError(f"Effort-Zuordnung fehlt für {provider}: {effort or 'default'}")
    profile = cli.resolve(config, role, profiles[effort], "Issue Effort "+effort, CLIENTS[provider])
    isolated = coding_scope.isolated(config, role, row.get("repo"))
    if isolated and check_runtime:
        from . import coding
        coding.require(config, row["repo"], profile["provider"], role)
    return dict(role=role, isolated=isolated, category=category, profile=profile, provider=provider,
                effort=effort, paused=provider in paused, fallback=None)


def queue(rows, config, first, paused=()):
    result = []
    for row in rows:
        if (row["repo"] not in config["repositories"] or row["state"] != "OPEN"
                or row["status"] != "Todo" or row["dependencies"]):
            continue
        priority = row["settings"]["Priority"] or "Medium"
        try:
            choice = route(row, config, paused)
        except (ValueError, KeyError) as exc:
            choice = dict(error=str(exc))
        result.append(dict(row, priority=priority, first=first[row["issue_id"]], **choice))
    return sorted(result, key=lambda x:(board.OPTIONS["Priority"].index(x["priority"]),
                                        x["first"], x["created"], x["issue_id"]))


def registry():
    root = runs.root().parent
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(root / "queue.sqlite", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS waiting(issue TEXT PRIMARY KEY, first REAL);
      CREATE TABLE IF NOT EXISTS cooldown(provider TEXT PRIMARY KEY, until REAL);
      CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, issue TEXT, state TEXT,
          admission TEXT, updated REAL, error TEXT, attempt INTEGER);
      CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY, state TEXT, error TEXT);
      CREATE UNIQUE INDEX IF NOT EXISTS active ON jobs(issue)
          WHERE state NOT IN ('reconciled','cancelled');
    """)
    return db


def claim(db, row):
    rid = uuid.uuid4().hex
    db.execute("""INSERT INTO jobs SELECT ?,?,'claimed',?,?,NULL,count(*)+1
                  FROM jobs WHERE issue=?""",
               (rid,row["issue_id"],json.dumps(row),time.time(),row["issue_id"]))
    return rid


def mark(db, rid, state, error=None):
    db.execute("UPDATE jobs SET state=?,updated=?,error=? WHERE id=?",
               (state,time.time(),error,rid))


def scope_for(row, config):
    # Explicit trusted per-issue scope, never derive a grant from prose.
    scope = config["scheduler"]["scopes"].get(row["issue_id"])
    if not scope or scope["request"] != row["request"] or scope["repo"] != row["repo"]:
        raise ValueError("Freigegebene Quellen/Ziele oder Ticket-Hash fehlen")
    return scope


def confirm(run, ticket):
    config = github.settings()
    opts = config["scheduler"]
    a = run["admission"]
    if (opts["enabled"] is not True or opts["native_confirmed"] is not True or not publisher.automatic(run)
            or not (runs.root().parent/"queue.sqlite").exists()):
        raise ValueError("Automatik nicht autorisiert")
    with contextlib.closing(registry()) as db:
        job = db.execute("SELECT * FROM jobs WHERE id=?", (run["id"],)).fetchone()
        if (not job or json.loads(job["admission"]) != a
                or job["state"] not in ("starting","running","publishing")):
            raise ValueError("Claim ungültig")
    scope = scope_for(a,config)
    if (scope != a["scope"] or ticket["repo_id"] != a["repo_id"] or ticket["issue_id"] != a["issue_id"]
            or ticket["role"] != a["role"] or ticket["category"] != a["category"]
            or ticket["profile"] != a["profile"] or ticket["paths"] != sorted(set(scope["paths"]))
            or ticket["evidence"] != sorted(set(scope["sources"])) or ticket["base"] != scope["base"]
            or policy.digest([ticket["title"],ticket["body"] or ""]) != a["request"]
            or route(a,config,check_runtime=not run.get("removed"))["profile"] != a["profile"]):
        raise ValueError("Scope, Profil oder Auftrag verändert")
    current = board.observe(run)
    if (current["state"] != "OPEN" or (current["status"] != "In Progress" and not
            (current["status"] == "In Review" and (run.get("pr") or run.get("pr_pending"))))):
        raise ValueError("Externe Statusänderung")
    if opts["schema"].get(a["repo"]) != a["schema"]:
        raise ValueError("Schemafreigabe geändert")


def duration(row, opts):
    if row["isolated"]:
        return opts.get("coding_timeout", runs.MAX_CODING_TIMEOUT)
    return opts["timeout"]


def login_ready(row, config):
    """The Coding client cannot store a renewed Claude login. Renew it before the claim."""
    if row.get("error") or not row["isolated"] or row["profile"]["provider"] != "claude":
        return True
    try:
        return cli.renew(row["profile"], config["sbx"]["claude_image"], duration(row,config["scheduler"]))
    except ERRORS as exc:
        row["error"] = str(exc)
        return True


def launch(db, row, config):
    rid = claim(db, row)
    opts = config["scheduler"]
    try:
        # A fresh page and field read, including the dependency summary.
        fresh = board.preflight(config)
        if not fresh["ready"] or not any(all(row[k] == v for k,v in x.items()) for x in fresh["items"]
                                         if x["issue_id"] == row["issue_id"]):
            raise ValueError("Todo nicht erneut bestätigt")
        if row.get("error"):
            mark(db,rid,"blocked",row["error"])
            board.transition(row,"Blocked")
            return
        scope = row["scope"]
        args = argparse.Namespace(repo=row["repo"],issue=str(row["issue"]),base=scope["base"],
                                  path=scope["paths"],source=scope["sources"])
        prepared = prepare.prepare(args)
        ticket, tree = prepare.approved_snapshot(row["repo"], row["issue"], prepared["hash"])
        ticket["admission"] = row
        ticket["profile"] = row["profile"]
        branches.assign(dict(ticket,id=rid),config)
        if (row["request"] != policy.digest([ticket["title"],ticket["body"]])
                or row["issue_id"] != ticket["issue_id"] or row["repo_id"] != ticket["repo_id"]
                or ticket["category"] != row["category"]):
            raise ValueError("Ticket nach Auswahl verändert")
        if not row["isolated"]:
            cli.verify(row["profile"])
        final = board.preflight(config)
        if not final["ready"] or not any(all(row[k] == v for k,v in x.items())
                                         for x in final["items"] if x["issue_id"] == row["issue_id"]):
            raise ValueError("Todo nicht erneut bestätigt")
        mark(db,rid,"starting")
        board.transition(row,"In Progress")
        with runs.lock():
            confirm(dict(id=rid, mode="github",role=row["role"],repo=row["repo"],admission=row), ticket)
            runs.spawn("github",duration(row,opts),row["profile"],"Todo",snapshot=(ticket,tree),run_id=rid)
        mark(db,rid,"running")
    except ValueError as exc:
        mark(db,rid,"held",str(exc))
        if str(exc) == "Todo nicht erneut bestätigt":
            mark(db,rid,"cancelled",str(exc))
            return
        if not (runs.directory(rid)/"status.json").exists():
            current = board.observe(dict(repo=row["repo"],admission=row))
            if current["status"] == "Todo":
                board.transition(row,"Blocked")
                mark(db,rid,"blocked",str(exc))
    except (RuntimeError, OSError, TypeError, KeyError) as exc:
        mark(db,rid,"held",str(exc))


def reconcile(db, job, config):
    rid = job["id"]
    row = json.loads(job["admission"])
    if job["state"] == "blocked":
        current = board.observe(dict(repo=row["repo"],admission=row))
        if current["status"] == "Todo" and current["state"] == "OPEN":
            mark(db,rid,"cancelled","Erneute Freigabe nach Blockierung")
        return
    if job["state"] in TERMINAL or job["state"] == "held":
        return
    if job["state"] == "review":
        run = runs.load(rid)
        remote = publisher.reconcile(run)
        if remote["verification"] == "historical":
            mark(db,rid,"review",remote.get("diagnostic","Remote nicht bestätigt"))
            return
        current = board.observe({"repo":row["repo"],"admission":row})
        if (current["status"] == "Done" and current["state"] == "CLOSED"
                and (remote["verification"] == "merged" or not run.get("pr"))):
            mark(db,rid,"reconciled")
        elif remote["verification"] == "merged" or current["status"] != "In Review" or current["state"] != "OPEN":
            mark(db,rid,"review","Ticket und Projektstatus prüfen")
        return
    if not (runs.directory(rid)/"status.json").exists():
        mark(db,rid,"held","Start unterbrochen, kein automatischer Neustart")
        return
    with runs.lock():
        run = runs.refresh(rid)
        if run["state"] in runs.ACTIVE:
            mark(db,rid,"running")
            return
        if run["state"] == "needs_input":
            from . import lifecycle
            if not run.get("question_id"):
                mark(db, rid, "publishing")
                publisher.ask(run)
            lifecycle.sync(run)
        if run["state"] == "ready_for_publish":
            mark(db,rid,"publishing")
            if not publisher.automatic(run):
                raise ValueError("Veröffentlichung gesperrt")
            plan = publisher.preview(run)
            publisher.publish(run,run.get("publication_hash") or policy.digest(plan))
        if run["state"] == "succeeded" and run.get("comment_id"):
            if (run.get("issue_sync",{}).get("error")
                    or run.get("issue_sync",{}).get("status") != "review"):
                from . import lifecycle
                report = lifecycle.sync(run)
                if report["error"]:
                    raise ValueError(report["error"])
            mark(db,rid,"review")
        else:
            if run.get("exit_code") == 15:
                db.execute("INSERT OR REPLACE INTO cooldown VALUES (?,?)",
                           (row["provider"],time.time()+config["scheduler"]["cooldown"]))
            sync_error = run.get("issue_sync",{}).get("error")
            mark(db,rid,"held" if sync_error else "blocked",
                 sync_error or run.get("question") or run.get("error") or "Ergebnis prüfen")


def report(db, job, config):
    """Explain a Blocked issue once, without a model. Questions already have their own comment."""
    rid = job["id"]
    known = db.execute("SELECT state FROM reports WHERE id=?", (rid,)).fetchone()
    if known and known["state"] == "done":
        return
    if (runs.directory(rid)/"status.json").exists() and runs.load(rid).get("question_id"):
        return

    def save(state, error=None):
        db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?)", (rid,state,error))

    pending = bool(known and known["state"] == "pending")
    try:
        row = json.loads(job["admission"])
        author = config["publishers"][row["repo"]]
        if author["auto_publish"] is not True:
            raise ValueError("Publikation nicht autorisiert")
        current = board.observe(dict(repo=row["repo"],admission=row))
        if current["status"] != "Blocked" or current["state"] != "OPEN":
            return
        def reserve():
            nonlocal pending
            pending = True
            save("pending")
        publisher.report_blocked(row,rid,job["error"] or "",author["login"],pending,reserve)
        save("done")
    except ERRORS as exc:
        save("pending" if pending else "failed",str(exc))


def tick(config, db):
    opts = config["scheduler"]
    if opts["enabled"] is not True:
        raise ValueError("Automatik deaktiviert")
    check = board.preflight(config)
    if not check["ready"]:
        raise ValueError(str(check["errors"]))
    for job in db.execute("SELECT * FROM jobs").fetchall():
        try:
            reconcile(db,job,config)
        except ERRORS as exc:
            mark(db,job["id"],"held",str(exc))
    check = board.preflight(config)
    if not check["ready"]:
        raise ValueError(str(check["errors"]))
    now = time.time()
    ids = {x["issue_id"] for x in check["items"]}
    for old in db.execute("SELECT issue FROM waiting").fetchall():
        if old[0] not in ids:
            db.execute("DELETE FROM waiting WHERE issue=?", (old[0],))
    db.executemany("INSERT OR IGNORE INTO waiting VALUES (?,?)", [(i,now) for i in ids])
    first = dict(db.execute("SELECT * FROM waiting"))
    paused = {x[0] for x in db.execute("SELECT provider FROM cooldown WHERE until>?",(now,))}
    active = {x["issue"] for x in db.execute("SELECT * FROM jobs") if x["state"] not in TERMINAL}
    previous = [runs.load(p.parent.name) for p in runs.root().glob("*/status.json")]
    busy = sum(r["state"] in runs.ACTIVE for r in previous)
    reserved = {(r["repo"],path) for r in previous if r["state"] in runs.ACTIVE | {"ready_for_publish"}
                for path in r["scope"]}
    existing = {(r["repo"],r["issue"]) for r in previous
                if r["state"] in runs.ACTIVE | {"ready_for_publish"}}
    for row in queue(check["items"],config,first,paused):
        if busy >= opts["slots"]:
            break
        if ((row["repo"],row["issue"]) in existing or row["issue_id"] in active
                or row.get("paused")):
            continue
        try:
            row["scope"] = scope_for(row, config)
            row["full"] = row["scope"].get("full") is True
            writes = {(row["repo"],path) for path in row["scope"]["paths"]}
            if writes & reserved:
                continue
            reserved.update(writes)
        except ValueError as exc:
            row.setdefault("error",str(exc))
        if not login_ready(row,config):
            # Too short for this run, too long for the CLI to renew. Todo is retried next tick.
            continue
        launch(db,row,config)
        active.add(row["issue_id"])
        busy += 1
    for job in db.execute("SELECT * FROM jobs WHERE state='blocked'").fetchall():
        report(db,job,config)
    return status(db)


def discard(db, job):
    """Retain the audit trail and release a revoked, unpublished result."""
    rid = job["id"]
    with runs.lock():
        run = runs.load(rid)
        if run["state"] == "discarded":
            mark(db, rid, "cancelled")
            return
        if run["state"] != "ready_for_publish" or run.get("admission") != json.loads(job["admission"]):
            raise ValueError("Kein unveröffentlichtes Ergebnis")
        from . import lifecycle
        ticket = lifecycle.guard(run)
        if any(run.get(key) for key in ("write_started", "tree_sha", "publication_sha",
                "pr_pending", "pr", "links", "comment_pending", "comment_id", "question_id")):
            raise ValueError("Remote-Schreibzugriff zuerst manuell abgleichen")
        if run.get("publication_plan") and "report_version" not in ticket:
            raise ValueError("Historische Veröffentlichung manuell abgleichen")
        current = board.observe(run)
        if current["status"] != "Backlog":
            raise ValueError("Freigabe zuerst durch Backlog widerrufen")
        runs.save(run, state="discarded", discarded_at=runs.now())
        mark(db, rid, "cancelled")


def adopt(db, job):
    """Close a held job after a human merged its PR before the final comment."""
    rid = job["id"]
    admission = json.loads(job["admission"])
    with runs.lock():
        run = runs.load(rid)
        if run.get("admission") != admission:
            raise ValueError("Auftrag weicht von der Freigabe ab")
        current = board.observe(run)
        if current["status"] != "Done" or current["state"] != "CLOSED":
            raise ValueError("GitHub-Abschluss noch nicht bestätigt")
        if not run.get("adopted"):
            publisher.adopt_merged(run)
        mark(db, rid, "reconciled")


def status(db):
    return [dict(x) for x in db.execute("""SELECT jobs.id,issue,jobs.state,updated,jobs.error,attempt,
                                           reports.state AS comment,reports.error AS comment_error
                                           FROM jobs LEFT JOIN reports ON reports.id=jobs.id""")]


def command(args):
    opts = github.settings()
    if args.command in ("preflight","queue"):
        check = board.preflight(opts)
        if opts.get("sbx",{}).get("enabled") is True:
            from . import coding
            check["coding"] = coding.readiness(opts)
            if not check["coding"]["ready"]:
                check["ready"] = False
                check["errors"].extend(check["coding"]["errors"])
        if args.command == "queue":
            first = {}
            path = runs.root().parent/"queue.sqlite"
            if path.exists():
                with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro",uri=True)) as db:
                    first.update(db.execute("SELECT * FROM waiting"))
            now = time.time()
            for item in check["items"]:
                first.setdefault(item["issue_id"], now)
            check["items"] = queue(check["items"],opts,first)
        return check
    with contextlib.closing(registry()) as db:
        if args.command == "jobs":
            return status(db)
        with (runs.root().parent/"scheduler.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if args.command == "recover":
                job = db.execute("SELECT * FROM jobs WHERE id=?", (args.id,)).fetchone()
                if not job or job["state"] not in ("held","blocked"):
                    raise ValueError("Kein angehaltener Auftrag")
                run = runs.directory(args.id)/"status.json"
                if args.discard:
                    discard(db, job)
                elif args.merged:
                    adopt(db, job)
                elif args.release:
                    if run.exists() and runs.load(args.id)["state"] in runs.ACTIVE | {"ready_for_publish","succeeded"}:
                        raise ValueError("Aktiver Lauf oder ausstehende Veröffentlichung")
                    if board.observe(dict(repo=json.loads(job["admission"])["repo"],
                                          admission=json.loads(job["admission"])))["status"] == "Todo":
                        raise ValueError("Zuerst Todo zurücknehmen")
                    mark(db,args.id,"cancelled")
                elif run.exists():
                    mark(db,args.id,"running")
                return status(db)
            if args.command == "tick":
                return tick(opts,db)
            failures = 0
            while True:
                opts = github.settings()
                if not opts["scheduler"]["enabled"]:
                    raise ValueError("Automatik deaktiviert")
                try:
                    print(json.dumps(tick(opts,db)),flush=True)
                    failures = 0
                except ERRORS as exc:
                    failures = min(failures+1,5)
                    print(str(exc),flush=True)
                time.sleep(min(600,opts["scheduler"]["interval"]*2**failures)+random.random())
