"""Mirror Noesis issue statuses to the board, including non-Factory issues."""
from . import github, lifecycle, runs

QUERY = """query($cursor:String){
  repository(owner:"Brockmann2020",name:"Noesis"){
    issues(first:50,after:$cursor,orderBy:{field:CREATED_AT,direction:DESC}){
      pageInfo{hasNextPage endCursor}
      nodes{number id state stateReason status{name}
        projectItems(first:20,includeArchived:true){
          nodes{id isArchived project{id} fieldValueByName(name:"Status"){
            ... on ProjectV2ItemFieldSingleSelectValue{optionId}
          }}
        }
      }
    }
  }
}"""


def reconcile(node, board):
    if node["number"] < 20:
        return
    if node["state"] == "CLOSED":
        if node["stateReason"] != "COMPLETED":
            return
        status = "done"
    else:
        status = {"Backlog": "todo", "Todo": "todo", "In progress": "progress",
                  "In review": "review"}.get((node["status"] or {}).get("name"))
        if not status:
            return
    issue = {"node_id": node["id"]}
    for item in node["projectItems"]["nodes"]:
        if item["project"]["id"] == board["project"]:
            value = item["fieldValueByName"] or {}
            if item["isArchived"] or value.get("optionId") == board["options"][status]:
                return
            mapping = dict(board, item=item["id"])
            break
    else:
        mapping = lifecycle.board_item(issue, board)
    lifecycle.project(None, issue, mapping, status)


def main():
    config = github.settings()
    repo = "brockmann2020/noesis"
    board = config["workflows"][repo]["board"]
    if repo not in config["repositories"] or board["project"] != "PVT_kwHOA_mqcs4BwqOx":
        raise ValueError("Noesis-Projekt nicht freigegeben")
    cursor = None
    errors = []
    while True:
        page = lifecycle.graphql(QUERY, {"cursor": cursor})["repository"]["issues"]
        for node in page["nodes"]:
            try:
                reconcile(node, board)
            except (RuntimeError, ValueError, KeyError, TypeError, OSError):
                errors.append(node["number"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    if errors:
        raise RuntimeError(f"Board-Synchronisation fehlgeschlagen: {errors}")


if __name__ == "__main__":
    with runs.lock():
        main()
