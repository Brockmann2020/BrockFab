"""Host-only publication of an approved Architecture diff."""
import json
import re
import subprocess
from urllib.parse import quote, urlencode

from . import github, lifecycle, policy, prepare, runs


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


def preview(run):
    if (run["role"] != "architecture" or run["state"] != "ready_for_publish"
            or run["mode"] != "github" or not run["changed"]):
        raise ValueError("Kein freigabefähiger Architecture-Diff")
    plan = github.proposal(run)
    repo = run["repo"]
    ticket = json.loads((runs.directory(run["id"]) / "source/input.json").read_text())
    if (ticket["snapshot"] != run["snapshot"] or ticket["base_sha"] != run["base_sha"]
            or ticket["repo"] != repo or ticket["issue"] != run["issue"]):
        raise ValueError("Abweichende Run-Metadaten")
    branch = plan["branches"][0]["name"]
    base = ticket["base"]
    if branch in ("main", "master", base, ticket["default_branch"]):
        raise ValueError("Geschützter Branch")
    author = github.settings().get("publishers", {}).get(repo)
    if author:
        author = {key: author[key] for key in ("login", "name", "email")}
        if not all(isinstance(value, str) and value.strip() for value in author.values()):
            raise ValueError("Git-Identität unvollständig")
    title = f"Architecture #{ticket['issue']}: {ticket['title']}"
    return dict(repo=repo, run=run["id"], issue=ticket["issue"], snapshot=ticket["snapshot"],
                base=base, base_sha=ticket["base_sha"], protected=ticket["protected"],
                branch=branch, paths=ticket["paths"], changed=run["changed"], diff=plan["branches"][0]["diff"],
                checks=plan["checks"], output_hash=plan["output_hash"], author=author,
                title=title, body=f"Refs #{ticket['issue']}\n\n{plan['summary']}")


def head(root, branch):
    refs = prepare.get(f"{root}/git/matching-refs/heads/{quote(branch, safe='/')}")
    return next((ref["object"]["sha"] for ref in refs if ref["ref"] == "refs/heads/" + branch), None)


def validate_pr(run, pr):
    ticket = lifecycle.guard(run)
    repo = run["repo"]
    if (pr["head"]["repo"]["full_name"].lower() != repo
            or pr["head"]["ref"] != run["branches"]["architecture"]
            or pr["head"]["sha"] != run["publication_sha"]
            or pr["base"]["repo"]["full_name"].lower() != repo
            or pr["base"]["ref"] != ticket["base"]
            or pr["html_url"].lower() != f'https://github.com/{repo}/pull/{pr["number"]}'
            or pr["number"] != run.get("pr", pr["number"])
            or not re.search(rf"(?m)^Refs #{run['issue']}$", pr.get("body") or "")):
        raise ValueError("PR gehört nicht zum freigegebenen Auftrag")


def automatic(run):
    return (run.get("mode") == "github" and run.get("role") == "architecture"
            and github.settings().get("publishers", {}).get(run["repo"], {}).get("auto_publish") is True)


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


def publish(run, approval):
    if run["state"] == "succeeded" and run["links"]:
        return {"links": run["links"]}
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
    if ticket["base_sha"] != base or ticket["paths"] != plan["paths"]:
        raise ValueError("Snapshot passt nicht zum Diff")
    if prepare.get("user")["login"].lower() != plan["author"]["login"].lower():
        raise ValueError("GitHub-Login weicht von freigegebener Identität ab")
    root = "repos/" + repo
    lifecycle.guard(run)
    remote = head(root, branch)
    sha = run.get("publication_sha")
    if remote and (remote != sha or run.get("publication_hash") != fingerprint):
        raise ValueError("Remote-Branch bereits belegt oder verändert")
    query = urlencode({"state": "all", "head": repo.split("/")[0] + ":" + branch})
    def write(endpoint, payload):
        lifecycle.guard(run)
        if policy.digest(preview(run)) != fingerprint or head(root, plan["base"]) != base:
            raise ValueError("Freigabe oder Basis geändert")
        expected = run.get("publication_sha") if endpoint.endswith("/pulls") else None
        if head(root, branch) != expected:
            raise ValueError("Branch-Kollision")
        return post(endpoint, payload)

    pulls = prepare.get(f"{root}/pulls?{query}")
    if pulls:
        pr = pulls[0]
        if (len(pulls) != 1 or not remote or pr["head"]["sha"] != remote
                or pr["base"]["ref"] != plan["base"] or pr["state"] != "open"
                or pr["head"]["repo"]["full_name"].lower() != repo):
            raise ValueError("Abweichender oder geschlossener PR. Manuell prüfen.")
    else:
        if not sha:
            output = runs.directory(run["id"]) / "output"
            files = policy.snapshot(output / "tree")
            result = json.loads((output / "result.json").read_text())
            if policy.digest([files, result]) != plan["output_hash"]:
                raise ValueError("Ausgabe seit Freigabe verändert")
            entries = [dict(path=path, mode="100644", type="blob", content=files[path][1])
                       for path in plan["changed"]]
            tree = prepare.get(f"{root}/git/commits/{base}")["tree"]["sha"]
            created = write(f"{root}/git/trees", dict(base_tree=tree, tree=entries))
            author = {key: plan["author"][key] for key in ("name", "email")}
            commit = write(f"{root}/git/commits", dict(message=plan["title"], parents=[base],
                                                     author=author, tree=created["sha"]))
            sha = commit["sha"]
            if not re.fullmatch("[0-9a-f]{40}", sha):
                raise ValueError("Ungültige Git-Revision")
            runs.save(run, publication_hash=fingerprint, publication_sha=sha)
        if not remote:
            write(f"{root}/git/refs", dict(ref="refs/heads/" + branch, sha=sha))
        if head(root, branch) != sha or head(root, plan["base"]) != base:
            raise ValueError("Head oder Basis geändert. Erneut prüfen.")
        runs.save(run, links=[f"https://github.com/{repo}/tree/{branch}"])
        pr = write(f"{root}/pulls", dict(head=branch, base=plan["base"],
                                       title=plan["title"], body=plan["body"]))
    validate_pr(run, pr)
    if pr["head"]["sha"] != sha or pr["base"]["sha"] != base:
        raise ValueError("PR-Stand weicht von der Freigabe ab")
    links = [f"https://github.com/{repo}/tree/{branch}", pr["html_url"]]
    runs.save(run, state="succeeded", links=links, pr=pr["number"], decision=None)
    lifecycle.sync(run)
    return {"links": links, "issue_sync": run["issue_sync"]}
