"""Read-only admission and narrow, verified ProjectV2 transitions."""
from . import branches, github, lifecycle, policy, prepare, runs

OPTIONS = {"Provider": ("OpenAI", "Anthropic", "Google"),
           "Priority": ("Urgent", "High", "Medium", "Low"),
           "Effort": ("Max", "High", "Medium", "Low")}
STATUSES = {"Backlog", "Todo", "In Progress", "In Review", "Blocked", "Done"}
QUERY = """query($number:Int!, $cursor:String, $name:String!){
 viewer{login projectV2(number:$number){id viewerCanUpdate
 field(name:"Status"){... on ProjectV2SingleSelectField{id options{id name}}}
 items(first:50, after:$cursor){pageInfo{hasNextPage endCursor}
 nodes{id isArchived fieldValueByName(name:"Status"){
 ... on ProjectV2ItemFieldSingleSelectValue{name optionId}}
 content{__typename ... on Issue{id number url createdAt state issueType{id name}
 repository{id nameWithOwner}}}}}}}
 repository(owner:"Brockmann2020",name:$name){id isPrivate viewerPermission
 issueTypes(first:100){nodes{id name} pageInfo{hasNextPage}}}}"""


def fields():
    definitions = prepare.get("user/issue-fields")
    schema = {}
    for field in definitions:
        key = field["name"]
        if key not in OPTIONS:
            continue
        if key in schema or field["data_type"] != "single_select" or field["visibility"] != "restricted":
            raise ValueError(f"{key}: Feldtyp oder Sichtbarkeit prüfen")
        values = {x["name"]: x["id"] for x in field["options"]}
        if set(values) != set(OPTIONS[key]) or len(set(values.values())) != len(values):
            raise ValueError(f"{key}: unerwartete Optionen")
        schema[key] = (field["id"], values)
    if schema.keys() != OPTIONS.keys():
        raise ValueError("Issue-Felder fehlen oder sind nicht sichtbar")
    return schema


def selections(schema, rows):
    selected = dict.fromkeys(OPTIONS)
    for row in rows:
        key = row["issue_field_name"]
        if key not in schema:
            continue
        fid, values = schema[key]
        option = row["single_select_option"]
        if (row["issue_field_id"] != fid or selected[key] or row["data_type"] != "single_select"
                or option["name"] not in values or option["id"] != values[option["name"]]
                or row["value"] != option["id"]):
            raise ValueError(f"{key}: ungültiger Feldwert")
        selected[key] = option["name"]
    return selected


def scan(repo, number):
    owner, name = repo.split("/")
    if owner != "brockmann2020":
        raise ValueError("Fremder Projekteigentümer")
    cursor, rows, schema = None, [], None
    while True:
        data = lifecycle.graphql(QUERY, dict(number=number, name=name, cursor=cursor))
        viewer, target = data["viewer"], data["repository"]
        project = viewer["projectV2"]
        if (viewer["login"].lower() != owner or not project["viewerCanUpdate"]
                or not target["isPrivate"] or target["viewerPermission"] not in ("ADMIN","MAINTAIN","WRITE")):
            raise ValueError("Projektidentität oder Rechte fehlen")
        field = project["field"]
        statuses = {o["name"]:o["id"] for o in field["options"]}
        types = {o["name"]:o["id"] for o in target["issueTypes"]["nodes"]}
        if not STATUSES <= statuses.keys() or not branches.TYPES.keys() <= types.keys() or target["issueTypes"]["pageInfo"]["hasNextPage"]:
            raise ValueError("Statusoptionen oder Issue-Typen unvollständig")
        actual = dict(repo_id=target["id"], project=project["id"], field=field["id"],
                      statuses=statuses, types=types)
        if schema and actual != schema:
            raise ValueError("Schema während Abfrage geändert")
        schema = actual
        for node in project["items"]["nodes"]:
            obj = node["content"] or {}
            status = node["fieldValueByName"]
            if (node["isArchived"] or obj.get("__typename") != "Issue" or not status
                    or obj["repository"]["id"] != schema["repo_id"]
                    or obj["repository"]["nameWithOwner"].lower() != repo):
                continue
            if statuses[status["name"]] != status["optionId"]:
                raise ValueError("Status-ID geändert")
            kind = obj["issueType"] or {}
            rows.append(dict(repo=repo, issue=obj["number"], issue_id=obj["id"], url=obj["url"],
                             created=obj["createdAt"], item=node["id"], status=status["name"],
                             state=obj["state"], kind=kind.get("name"), type_id=kind.get("id"), **schema))
        page = project["items"]["pageInfo"]
        if not page["hasNextPage"]:
            return schema, rows
        cursor = page["endCursor"]


def preflight(config):
    opts = config["scheduler"]
    errors, items, checks = [], [], {}
    try:
        schema = fields()
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        schema = None
        errors.append("user/issue-fields (read:user): " + str(exc))
    for repo in config["repositories"]:
        try:
            project, rows = scan(repo, opts["projects"][repo])
            digest = policy.digest([project, schema]) if schema else None
            checks[repo] = dict(schema=digest, statuses=list(project["statuses"]), items=len(rows))
            if not digest or opts["schema"].get(repo) != digest:
                errors.append(repo + ": Schema nicht bestätigt")
            author = config.get("publishers", {}).get(repo, {})
            if (author.get("auto_publish") is not True or author.get("login","").lower() != repo.split("/")[0]
                    or not author.get("name") or not author.get("email")):
                errors.append(repo + ": Publikation nicht autorisiert")
            for row in rows:
                if row["status"] != "Todo" or row["state"] != "OPEN" or not schema:
                    continue
                path = f'repos/{repo}/issues/{row["issue"]}'
                issue = prepare.get(path)
                if (issue["node_id"] != row["issue_id"] or issue["state"] != "open"
                        or (issue.get("type") or {}).get("name") != row["kind"]):
                    raise ValueError("Issue zwischenzeitlich geändert")
                select = selections(schema, prepare.get(path+"/issue-field-values"))
                items.append(dict(row, settings=select, dependencies=issue["issue_dependencies_summary"]["blocked_by"],
                                  request=policy.digest([issue["title"], issue["body"] or ""]), schema=digest))
        except (RuntimeError, ValueError, KeyError, TypeError) as exc:
            errors.append(repo + ": " + str(exc))
    if not (type(opts["slots"]) is int and opts["slots"] > 0 and 1 <= opts["timeout"] <= runs.MAX_TIMEOUT
            and 1 <= opts.get("coding_timeout",runs.MAX_CODING_TIMEOUT) <= runs.MAX_CODING_TIMEOUT
            and opts["interval"] >= 1 and opts["cooldown"] > 0):
        errors.append("Ungültige Scheduler-Grenzen")
    if opts.get("native_confirmed") is not True:
        errors.append("Native Workflows nicht bestätigt")
    return dict(ready=bool(checks) and not errors, errors=errors, projects=checks, items=items)


def observe(run):
    a = run["admission"]
    config = github.settings()
    repo = run["repo"]
    if repo not in config["repositories"]:
        raise ValueError("Repo gesperrt")
    schema, rows = scan(repo, config["scheduler"]["projects"][repo])
    for row in rows:
        if row["item"] == a["item"] and all(row[k] == a[k] for k in
                ("project","field","statuses","repo_id","issue_id","issue","type_id","kind")):
            return row
    raise ValueError("Projektzuordnung oder Typ geändert")


def transition(row, target):
    allowed = {"Todo":{"In Progress","Blocked"}, "In Progress":{"In Review","Blocked"},
               "In Review":{"In Progress","Blocked"}}
    if target not in allowed.get(row["status"], set()) or row["state"] != "OPEN":
        raise ValueError("Status nicht autorisiert")
    run = dict(repo=row["repo"], admission=row)
    current = observe(run)
    if current["status"] == target:
        return
    if current["status"] != row["status"] or current["state"] != "OPEN":
        raise ValueError("Status zwischenzeitlich geändert")
    lifecycle.graphql("""mutation($input:UpdateProjectV2ItemFieldValueInput!){
      updateProjectV2ItemFieldValue(input:$input){projectV2Item{id}}}""",
      dict(input=dict(projectId=row["project"], itemId=row["item"], fieldId=row["field"],
                      value=dict(singleSelectOptionId=row["statuses"][target]))))
    if observe(run)["status"] != target:
        raise ValueError("Status nicht bestätigt")
