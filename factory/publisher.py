"""Host publication and recovery for approved files and findings."""
import json
import re
import subprocess
import time
from urllib.parse import quote, urlencode

from . import coding_scope, github, lifecycle, policy, prepare, runs


def post(endpoint, payload):
    try:
        proc = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "POST", endpoint, "--input", "-"],
            input=json.dumps(payload).encode(), capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise RuntimeError("GitHub-Timeout. Vor erneutem Versuch Remote-Stand abgleichen.") from None
    if proc.returncode:
        raise RuntimeError("GitHub-Schreibzugriff fehlgeschlagen. Berechtigungen und Stand prüfen.")
    return json.loads(proc.stdout)


def safe_text(value):
    if (len(value) > 16000 or re.search(
            r"(?i)(https?://|www\.|@|<|!\[|\]\(|\]\[|(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s*"
            r"(?:[\w./-]+)?#|gh[pousr]_|github_pat_|sk-[\w-]{10}|bearer\s|private key|"
            r"(?:password|secret|token|api.key)\s*[:=]|/home/|/root/|^\s*/\w+)", value, re.M | re.I)):
        raise ValueError("Unsicherer Veröffentlichungsinhalt")
    return value


def preview(run):
    findings = run.get("result_mode") == "comment" and run["role"] == "investigative"
    if (run["state"] != "ready_for_publish" or run["mode"] != "github"
            or (not findings and not run["changed"])
            or run["role"] not in policy.ROLES
            or run.get("result_mode") in ("experiment", "both")):
        raise ValueError("Kein veröffentlichungsfähiges Ergebnis")
    plan = github.proposal(run)
    repo = run["repo"]
    ticket = json.loads((runs.directory(run["id"]) / "source/input.json").read_text())
    if (ticket["snapshot"] != run["snapshot"] or ticket["base_sha"] != run["base_sha"]
            or ticket["repo"] != repo or ticket["issue"] != run["issue"]):
        raise ValueError("Abweichende Run-Metadaten")
    branch = None if findings else plan["branches"][0]["name"]
    base = ticket["base"]
    if branch in ("main", "master", base, ticket["default_branch"]):
        raise ValueError("Geschützter Branch")
    author = github.settings().get("publishers", {}).get(repo)
    if author:
        author = {key: author[key] for key in ("login", "name", "email")}
        if not all(isinstance(value, str) and value.strip() for value in author.values()):
            raise ValueError("Git-Identität unvollständig")
    title = safe_text(f"{ticket['issue_type']} #{ticket['issue']}: {ticket['title']}")
    summary = safe_text(plan["summary"])
    if coding_scope.guarded(run):
        coding_scope.text("Coding report", summary)
        checks = [f"- {i}: {record['command_sha256'][:12]} (exit {record['exit_code']})"
                  for i, record in enumerate(run["evidence"], 1)]
        summary += "\n\n## Host-observed command hashes and exit codes\n" + "\n".join(checks)
    closing = (base == ticket["default_branch"] and bool(branch)
               and ticket.get("admission", {}).get("full") is True)
    relation = "Closes" if closing else "Refs"
    marker = f"<!-- factory-run:{run['id']} -->"
    profile = ticket["profile"]
    selected = ticket.get("admission", {})
    fields = selected.get("settings", {})
    requested = ("manual" if not selected else
                 f"{fields['Provider'] or 'Auto'} / {selected.get('effort') or fields['Effort'] or 'Low'} / "
                 f"{fields['Priority'] or 'Medium'}")
    paths = safe_text(", ".join(run["changed"]) or "—")
    comment = (f"{marker}\nRun {run['id']}\n\n{summary}\n\nFiles: {paths}\n"
               f"Profile: {profile['provider']} / {profile['model']} / {profile['effort']} / standard\n"
               f"Requested: {requested}")
    return dict(repo=repo, run=run["id"], issue=ticket["issue"], snapshot=ticket["snapshot"],
                role=ticket["role"], category=ticket["category"], mode=ticket["result_mode"],
                adr_id=ticket["adr_id"], policy_hash=ticket["policy_hash"], input_hash=run["input_hash"],
                issue_id=ticket["issue_id"], repo_id=ticket["repo_id"], closing=closing,
                marker=marker, comment=comment, base=base, base_sha=ticket["base_sha"],
                protected=ticket["protected"], branch=branch, paths=ticket["paths"], changed=run["changed"],
                diff="" if findings else plan["branches"][0]["diff"], checks=plan["checks"],
                output_hash=plan["output_hash"], author=author, title=title,
                body=f"{relation} #{ticket['issue']}\n\n{marker}\n\n{summary}")


def head(root, branch):
    refs = prepare.get(f"{root}/git/matching-refs/heads/{quote(branch, safe='/')}")
    return next((ref["object"]["sha"] for ref in refs if ref["ref"] == "refs/heads/" + branch), None)


def validate_pr(run, pr):
    ticket = lifecycle.guard(run)
    repo = run["repo"]
    if (pr["head"]["repo"]["full_name"].lower() != repo
            or pr["head"]["ref"] != run["branches"].get(run["role"], run["branches"].get("result"))
            or pr["head"]["sha"] != run["publication_sha"]
            or pr["base"]["repo"]["full_name"].lower() != repo
            or pr["base"]["ref"] != ticket["base"]
            or pr["html_url"].lower() != f'https://github.com/{repo}/pull/{pr["number"]}'
            or pr["number"] != run.get("pr", pr["number"])
            or not re.search(rf"(?m)^(?:Closes|Refs) #{run['issue']}$", pr.get("body") or "")):
        raise ValueError("PR gehört nicht zum freigegebenen Auftrag")


def automatic(run):
    config = github.settings()
    if coding_scope.guarded(run) and config.get("sbx", {}).get("enabled") is not True:
        return False
    return (run.get("mode") == "github" and run.get("role") in policy.ROLES
            and (run.get("admission") or {}).get("status") == "Todo"
            and config.get("publishers", {}).get(run["repo"], {}).get("auto_publish") is True)


def finish(run):
    import time
    if not automatic(run):
        return run
    while run["state"] in runs.ACTIVE:
        time.sleep(2)
        with runs.lock():
            run = runs.refresh(run["id"])
    if run["state"] == "ready_for_publish":
        with runs.lock():
            run = runs.load(run["id"])
            if automatic(run) and run["state"] == "ready_for_publish":
                publish(run, policy.digest(preview(run)))
    return run


def verify_link(plan, number, attempts=1):
    """GitHub may report the closing link a few seconds after creating the PR."""
    owner, name = plan["repo"].split("/")
    for attempt in range(attempts):
        if attempt:
            time.sleep(3)
        data = lifecycle.graphql("""query($o:String!,$r:String!,$n:Int!){
          repository(owner:$o,name:$r){pullRequest(number:$n){
          closingIssuesReferences(first:2){nodes{id}}}}}""",dict(o=owner,r=name,n=number))
        nodes = data["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
        if nodes == [{"id":plan["issue_id"]}]:
            return
        if nodes:
            break
    raise ValueError("Issue-Verknüpfung nicht bestätigt")


def verify_pr(run, pr, plan, attempts=1):
    validate_pr(run, pr)
    if (pr["title"] != plan["title"] or pr["body"].replace("\r\n","\n") != plan["body"]
            or pr["user"]["login"].lower() != plan["author"]["login"].lower()
            or pr["draft"] or pr["state"] != "open" or pr["base"]["sha"] != plan["base_sha"]):
        raise ValueError("PR geändert, geschlossen oder nicht bereit")
    if plan["closing"]:
        verify_link(plan, pr["number"], attempts)


def marked(endpoint, marker):
    found = []
    page = 1
    while True:
        rows = prepare.get(f"{endpoint}?per_page=100&page={page}")
        found.extend(row for row in rows if marker in (row["body"] or ""))
        if len(rows) < 100:
            return found
        page += 1


def comment(run, plan, links, check, verify_only=False):
    endpoint = f"repos/{plan['repo']}/issues/{plan['issue']}/comments"
    body = (plan["comment"] + "\n\n" + "\n".join(links)).strip()
    found = marked(endpoint, plan["marker"])
    if not found and not verify_only and not run.get("comment_id"):
        if run.get("comment_pending"):
            raise ValueError("Unbestätigter Kommentar, manuell abgleichen")
        check()
        runs.save(run, comment_pending=True)
        post(endpoint, {"body":body})
        return comment(run, plan, links, check, True)
    if (len(found) != 1 or found[0]["body"].replace("\r\n","\n") != body
            or found[0]["user"]["login"].lower() != plan["author"]["login"].lower()
            or found[0]["id"] != run.get("comment_id",found[0]["id"])):
        raise ValueError("Abschlusskommentar fehlt oder weicht ab")
    return found[0]["id"]


def authorize(run, plan):
    ticket = lifecycle.guard(run)
    if coding_scope.guarded(run):
        coding_scope.verify_binding(run, ticket, github.settings())
    if prepare.get("user")["login"].lower() != plan["author"]["login"].lower():
        raise ValueError("GitHub-Login weicht ab")
    if run.get("admission"):
        from . import scheduler
        scheduler.confirm(run, ticket)
    issue = prepare.get(f'repos/{run["repo"]}/issues/{run["issue"]}')
    if (issue.get("issue_dependencies_summary",{}).get("blocked_by") or issue["state"] != "open" or issue["node_id"] != ticket["issue_id"]
            or issue["title"] != ticket["title"] or (issue["body"] or "") != ticket["body"]
            or (issue.get("type") or {}).get("name") != ticket["issue_type"]):
        raise ValueError("Issue geändert")


def report_blocked(row, rid, error, login, pending, reserve):
    """Post the host error of one blocked job. The marker proves an interrupted write."""
    endpoint = f"repos/{row['repo']}/issues/{row['issue']}/comments"
    marker = f"<!-- factory-blocked:{rid} -->"
    try:
        reason = safe_text(error.strip()[:2000])
    except ValueError:
        reason = "The error text is not safe to publish. See the local jobs overview."
    body = (f"{marker}\nBlocked\n\nRun {rid} ended without a published result.\n\n"
            f"Reason: {reason or 'unknown'}\n\n"
            "Resolve the cause, then move the issue back to Todo. "
            "A changed title or description needs a new scope approval first.")
    found = marked(endpoint, marker)
    if not found:
        if pending:
            raise ValueError("Unbestätigter Kommentar, manuell abgleichen")
        if prepare.get("user")["login"].lower() != login.lower():
            raise ValueError("GitHub-Login weicht ab")
        reserve()
        post(endpoint, {"body": body})
        found = marked(endpoint, marker)
    if len(found) != 1 or found[0]["user"]["login"].lower() != login.lower():
        raise ValueError("Fehlerkommentar fehlt oder weicht ab")


def ask(run):
    """Post one validated question without treating it as a completed result."""
    if run["state"] != "needs_input" or not automatic(run):
        raise ValueError("Keine autorisierte Rückfrage")
    author = github.settings()["publishers"][run["repo"]]["login"]
    marker = f"<!-- factory-question:{run['id']} -->"
    question = safe_text(run["question"])
    if coding_scope.guarded(run):
        coding_scope.text("Coding question", question)
    plan = dict(repo=run["repo"], issue=run["issue"], author={"login": author},
                marker=marker, comment=f"{marker}\nInput required\n\n{question}")
    def check():
        authorize(run, plan)
        if runs.validate(run).get("question") != question:
            raise ValueError("Rückfrage verändert")
    check()
    cid = comment(run, plan, [], check)
    runs.save(run, question_id=cid, comment_pending=False)


def publish(run, approval):
    if run["state"] == "succeeded":
        return reconcile(run)
    plan = preview(run)
    fingerprint = policy.digest(plan)
    if not approval:
        return {"plan": plan, "approval": fingerprint if plan["author"] else None}
    if not plan["author"] or approval != fingerprint:
        raise ValueError("Veröffentlichung oder Identität nicht freigegeben")
    if run.get("publication_hash", fingerprint) != fingerprint:
        raise ValueError("Angefangene Veröffentlichung hat einen anderen Stand")

    repo, branch, base = plan["repo"], plan["branch"], plan["base_sha"]
    ticket, _ = prepare.approved_snapshot(repo, plan["issue"], plan["snapshot"])
    stored = lifecycle.guard(run)
    if any(stored.get(k) != v for k,v in ticket.items()):
        raise ValueError("Auftrag weicht vom bestätigten Snapshot ab")
    if ticket["base_sha"] != base or ticket["paths"] != plan["paths"]:
        raise ValueError("Snapshot passt nicht zum Diff")
    if prepare.get("user")["login"].lower() != plan["author"]["login"].lower():
        raise ValueError("GitHub-Login weicht von freigegebener Identität ab")
    root = "repos/" + repo
    lifecycle.guard(run)
    if run.get("publication_plan", plan) != plan:
        raise ValueError("Gespeicherter Plan verändert")
    authorize(run, plan)
    runs.save(run, publication_plan=plan, publication_hash=fingerprint)
    def check():
        authorize(run, plan)
        if policy.digest(preview(run)) != fingerprint or head(root, plan["base"]) != base:
            raise ValueError("Freigabe oder Basis geändert")
    if not branch:
        cid = comment(run, plan, [], check)
        runs.save(run, state="succeeded", comment_id=cid, comment_pending=False)
        lifecycle.sync(run)
        return {"links":[], "comment_id":cid}
    remote = head(root, branch)
    sha = run.get("publication_sha")
    if remote and (remote != sha or run.get("publication_hash") != fingerprint):
        raise ValueError("Remote-Branch bereits belegt oder verändert")
    query = urlencode({"state": "all", "head": repo.split("/")[0] + ":" + branch})
    def write(endpoint, payload):
        check()
        expected = run.get("publication_sha") if endpoint.endswith("/pulls") else None
        if head(root, branch) != expected:
            raise ValueError("Branch-Kollision")
        runs.save(run, write_started=True)
        return post(endpoint, payload)

    pulls = prepare.get(f"{root}/pulls?{query}")
    if pulls:
        pr = pulls[0]
        if (len(pulls) != 1 or not remote or pr["head"]["sha"] != remote
                or pr["base"]["ref"] != plan["base"] or pr["state"] != "open"
                or pr["head"]["repo"]["full_name"].lower() != repo):
            raise ValueError("Abweichender oder geschlossener PR. Manuell prüfen.")
    else:
        if run.get("pr") or run.get("pr_pending"):
            raise ValueError("PR nicht mehr nachweisbar")
        if not sha:
            output = runs.directory(run["id"]) / "output"
            files = policy.snapshot(output / "tree")
            result = json.loads((output / "result.json").read_text())
            if policy.digest([files, result]) != plan["output_hash"]:
                raise ValueError("Ausgabe seit Freigabe verändert")
            entries = [dict(path=path, mode="100644", type="blob", content=files[path][1])
                       if path in files else dict(path=path, mode="100644", type="blob", sha=None)
                       for path in plan["changed"]]
            tree = prepare.get(f"{root}/git/commits/{base}")["tree"]["sha"]
            if not run.get("tree_sha"):
                created = write(f"{root}/git/trees", dict(base_tree=tree, tree=entries))
                runs.save(run, tree_sha=created["sha"])
            author = {key: plan["author"][key] for key in ("name", "email")}
            commit = write(f"{root}/git/commits", dict(message=plan["title"], parents=[base],
                                                     author=dict(author,date=run["created"]), committer=dict(author,date=run["created"]), tree=run["tree_sha"]))
            sha = commit["sha"]
            if not re.fullmatch("[0-9a-f]{40}", sha):
                raise ValueError("Ungültige Git-Revision")
            runs.save(run, publication_hash=fingerprint, publication_sha=sha)
        if not remote:
            write(f"{root}/git/refs", dict(ref="refs/heads/" + branch, sha=sha))
        if head(root, branch) != sha or head(root, plan["base"]) != base:
            raise ValueError("Head oder Basis geändert. Erneut prüfen.")
        runs.save(run, links=[f"https://github.com/{repo}/tree/{branch}"])
        runs.save(run, pr_pending=True)
        pr = write(f"{root}/pulls", dict(head=branch, base=plan["base"],
                                       title=plan["title"], body=plan["body"]))
    verify_pr(run, pr, plan, attempts=10)
    links = [f"https://github.com/{repo}/tree/{branch}", pr["html_url"],
             f"https://github.com/{repo}/commit/{sha}"]
    runs.save(run, links=links, pr=pr["number"], pr_pending=False)
    def comment_check():
        check()
        if head(root, branch) != sha:
            raise ValueError("Remote-Branch geändert")
        verify_pr(run,prepare.get(f'{root}/pulls/{run["pr"]}'),plan)
    cid = comment(run, plan, links, comment_check)
    runs.save(run, state="succeeded", comment_id=cid, comment_pending=False, decision=None)
    lifecycle.sync(run)
    return {"links": links, "issue_sync": run["issue_sync"]}


def adopt_merged(run):
    """Complete a started publication whose PR a human already merged. GitHub is only read."""
    plan = run.get("publication_plan")
    if (not plan or not plan["branch"] or not run.get("publication_sha")
            or policy.digest(plan) != run.get("publication_hash") or preview(run) != plan):
        raise ValueError("Keine angefangene Veröffentlichung mit unverändertem Plan")
    root = "repos/" + run["repo"]
    query = urlencode({"state": "all", "head": run["repo"].split("/")[0] + ":" + plan["branch"]})
    pulls = prepare.get(f"{root}/pulls?{query}")
    if len(pulls) != 1 or not pulls[0].get("merged_at"):
        raise ValueError("Kein eindeutiger gemergter PR")
    pr = pulls[0]
    validate_pr(run, pr)
    if plan["marker"] not in pr["body"] or pr["user"]["login"].lower() != plan["author"]["login"].lower():
        raise ValueError("PR gehört nicht zum freigegebenen Auftrag")
    if plan["closing"]:
        verify_link(plan, pr["number"])
    repo = run["repo"]
    runs.save(run, state="succeeded", pr=pr["number"], pr_pending=False, decision=None, adopted=runs.now(),
              links=[f"https://github.com/{repo}/tree/{plan['branch']}", pr["html_url"],
                     f"https://github.com/{repo}/commit/{run['publication_sha']}"])


def reconcile(run):
    result = dict(links=run["links"], verification="historical")
    plan = run.get("publication_plan")
    if not plan:
        return result
    if policy.digest(plan) != run.get("publication_hash"):
        raise ValueError("Veröffentlichungsplan verändert")
    try:
        lifecycle.guard(run)
        root = "repos/" + run["repo"]
        if plan["branch"]:
            pr = prepare.get(f'{root}/pulls/{run["pr"]}')
            if pr.get("merged") or pr.get("merged_at"):
                validate_pr(run, pr)
                comment(run,plan,run["links"],None,True)
                if pr.get("title") != plan["title"] or pr["body"].replace("\r\n","\n") != plan["body"]:
                    result["diagnostic"] = "PR nach Veröffentlichung bearbeitet"
                result["verification"] = "merged"
                return result
            verify_pr(run, pr, plan)
            if head(root,plan["branch"]) != run["publication_sha"]:
                raise ValueError("Ref geändert")
        comment(run,plan,run["links"],None,True)
        result["verification"] = "confirmed"
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        result["diagnostic"] = str(exc)
    return result
