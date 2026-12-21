"""Issue progress is independent of worker and publisher retries."""

from . import branches, github, policy, prepare, publisher, runs

STATES = {"queued": "todo", "running": "progress", "ready_for_publish": "progress",
          "needs_input": "blocked", "cancelled": "todo", "failed": "blocked",
          "timed_out": "blocked", "succeeded": "progress"}


def owner(run):
    key = policy.digest([run["repo"], run["issue"]])
    return runs.root() / ("issue-" + key)


def claim(run):
    runs.write(owner(run), run["id"])


def guard(run):
    if run["mode"] != "github" or owner(run).read_text() != run["id"]:
        raise ValueError("Veralteter oder nicht produktiver Run")
    return branches.verify(run, github.settings())


def logical(run, event, reason):
    if event:
        if not reason or not reason.strip():
            raise ValueError("Begründung oder Abnahmenachweis erforderlich")
        if event == "accepted" and (run.get("pr") or run["state"] not in
                                    ("ready_for_publish", "succeeded")):
            raise ValueError("Abnahme ohne PR unzulässig")
        if event == "rework" and not run.get("pr"):
            raise ValueError("Überarbeitung erfordert einen PR")
        if event == "resume" and run["state"] not in ("running", "ready_for_publish"):
            raise ValueError("Kein fortsetzbarer Auftrag")
        runs.save(run, decision=event, decision_reason=reason)
    if run.get("comment_id") and not run.get("pr") and not run.get("decision"):
        return "review"
    if run.get("pr"):
        pr = prepare.get(f'repos/{run["repo"]}/pulls/{run["pr"]}')
        publisher.validate_pr(run, pr)
        if pr.get("merged") is True or pr.get("merged_at"):
            return "done"
        if pr["state"] != "open":
            return "blocked"
        if pr.get("draft") or run.get("decision") == "rework":
            return "progress"
        if run.get("decision") != "blocked":
            return "review"
    decision = run.get("decision")
    if decision == "accepted":
        return "done"
    if decision == "blocked":
        return "blocked"
    return STATES[run["state"]]


def graphql(query, variables):
    data = publisher.post("graphql", dict(query=query, variables=variables))
    if data.get("errors"):
        raise ValueError("GitHub Projects meldet einen Fehler")
    return data["data"]


def sync(run, event=None, reason=None):
    if run["mode"] != "github":
        raise ValueError("Keine GitHub-Synchronisation für Fixtures")
    guard(run)
    status = logical(run, event, reason)
    record = dict(status=status, state=run["state"], method="observed", error=None,
                  run=run["id"], pr=run.get("pr"), reason=reason)
    if run.get("admission") and github.settings()["scheduler"]["enabled"] is True:
        from . import board
        try:
            item = board.observe(run)
            target = {"blocked":"Blocked","review":"In Review","progress":"In Progress"}.get(status)
            if target and target != item["status"]:
                if target == "In Review" and not run.get("comment_id"):
                    raise ValueError("Abschlusskommentar fehlt")
                if item["status"] != "In Progress" and not (
                        item["status"] == "In Review" and event == "rework"):
                    raise ValueError("Manueller Statuswechsel")
                board.transition(item, target)
                record["method"] = "project"
            if status == "done" and item["status"] != "Done":
                raise ValueError("GitHub-Abschluss noch nicht bestätigt")
        except (ValueError, KeyError, RuntimeError, OSError) as exc:
            record["error"] = str(exc)
    if record != run.get("issue_sync"):
        runs.save(run, issue_sync=record, history=run.get("history", [])+[dict(record, at=runs.now())])
    return record
