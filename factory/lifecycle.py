"""Issue progress is independent of worker and publisher retries."""
import json
import re
import subprocess
from urllib.parse import quote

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


def native_status(run, url, issue, status):
    target = {"todo": "Todo", "progress": "In progress", "review": "In review",
              "blocked": "Todo", "done": "Done"}[status]
    current = (issue.get("status") or {}).get("name")
    if current == target:
        return
    if issue["state"] != "open" or status == "done":
        raise ValueError("Issue-Abschluss separat prüfen")
    guard(run)
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "PATCH", url,
         "-f", "status=" + target], capture_output=True, timeout=30)
    if result.returncode or json.loads(result.stdout)["status"]["name"] != target:
        raise ValueError("GitHub hat den Issue-Status nicht bestätigt")


def board_item(issue, config):
    # GitHub returns the existing item when the issue is already on this project.
    data = graphql("""mutation($project:ID!, $issue:ID!){
      addProjectV2ItemById(input:{projectId:$project,contentId:$issue}){item{id}}}""",
                   {"project": config["project"], "issue": issue["node_id"]})
    return dict(config, item=data["addProjectV2ItemById"]["item"]["id"])


def project(run, issue, config, status):
    item = graphql("""query($id:ID!){node(id:$id){... on ProjectV2Item{
      project{id} content{... on Issue{id}}
      fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{
        optionId field{... on ProjectV2SingleSelectField{id}}}}}}}""",
                   {"id": config["item"]})["node"]
    if item["project"]["id"] != config["project"] or item["content"]["id"] != issue["node_id"]:
        raise ValueError("Fremdes Project-Item")
    value = item["fieldValueByName"]
    if value and value["field"]["id"] != config["field"]:
        raise ValueError("Statusfeld nicht bestätigt")
    option = config["options"][status]
    if not value or value["optionId"] != option:
        if run is not None:
            guard(run)
        graphql("""mutation($input:UpdateProjectV2ItemFieldValueInput!){
          updateProjectV2ItemFieldValue(input:$input){projectV2Item{id}}}""",
                {"input": dict(projectId=config["project"], itemId=config["item"],
                               fieldId=config["field"], value={"singleSelectOptionId": option})})


def labels(run, url, issue, mapping, status):
    target = mapping[status]
    existing = {label["name"] for label in issue["labels"]}
    if target not in existing:
        label = prepare.get(f'repos/{run["repo"]}/labels/{quote(target, safe="")}')
        if label["name"] != target:
            raise ValueError("Statuslabel fehlt")
        guard(run)
        publisher.post(url + "/labels", {"labels": [target]})
    for old in sorted(existing.intersection(mapping.values()) - {target}):
        guard(run)
        endpoint = url + "/labels/" + quote(old, safe="")
        subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "DELETE", endpoint],
                       capture_output=True, timeout=30, check=True)


def comment(run, url, status, sequence):
    marker = f'<!-- factory:{run["id"]}:{sequence}:{status} -->'
    page = 1
    while True:
        comments = prepare.get(f"{url}/comments?per_page=100&page={page}")
        if any(marker in c["body"] for c in comments):
            return
        if len(comments) < 100:
            break
        page += 1
    guard(run)
    link = run["links"][-1] if run.get("pr") else ""
    publisher.post(url + "/comments", {"body": f'Factory {run["id"]} · {status} '
                   f'({run["state"]}) {link}\n\n{marker}'})


def sync(run, event=None, reason=None):
    if run["mode"] != "github":
        raise ValueError("Fixtures haben keinen GitHub-Status")
    ticket = guard(run)
    history = run.get("history", [])
    status = None
    method = None
    error = None
    try:
        if history and history[-1]["status"] == "done" and event:
            raise ValueError("Abgeschlossener Auftrag")
        status = logical(run, event, reason)
        config = github.settings().get("workflows", {}).get(run["repo"], {})
        url = f'repos/{run["repo"]}/issues/{run["issue"]}'
        if not config:
            raise ValueError("Keine autorisierte Statuszuordnung")
        issue = prepare.get(url)
        if (issue["html_url"].lower() != f'https://github.com/{run["repo"]}/issues/{run["issue"]}'
                or "pull_request" in issue or (status != "done" and issue["state"] != "open")
                or issue["title"] != ticket["title"] or (issue["body"] or "") != ticket["body"]):
            raise ValueError("Issue verändert oder geschlossen")
        mapping = config.get("projects", {}).get(str(run["issue"]))
        try:
            if config.get("native") is True:
                native_status(run, url, issue, status)
                method = "native"
            if not mapping and config.get("board"):
                guard(run)
                mapping = board_item(issue, config["board"])
            if mapping:
                project(run, issue, mapping, status)
                method = "native+project" if method == "native" else "project"
            elif method == "native":
                pass
            elif config.get("labels"):
                labels(run, url, issue, config["labels"], status)
                method = "label"
            else:
                raise ValueError("Kein Statusfeld oder Label konfiguriert")
        except (ValueError, RuntimeError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            if config.get("comments") is not True:
                raise
            error = str(exc)
            sequence = len(history)
            if history and history[-1]["status"] == status:
                sequence -= 1
            comment(run, url, status, sequence)
            method = "comment"
    except (ValueError, RuntimeError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        error = str(exc)
    record = dict(status=status, state=run["state"], method=method, error=error,
                  run=run["id"], pr=run.get("pr"), reason=reason or run.get("question")
                  or run.get("error") or run.get("decision_reason") or run["state"])
    if record != run.get("issue_sync"):
        history.append(dict(record, at=runs.now()))
    runs.save(run, issue_sync=record, history=history)
    return record
