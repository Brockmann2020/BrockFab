import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from factory import board, branches, github, policy, publisher, scheduler


def row(i=1, **kwargs):
    x = dict(issue=i, issue_id=str(i), repo="owner/project", state="OPEN",
             status="Todo", dependencies=0, settings=dict.fromkeys(board.OPTIONS),
             kind="Documentation", types={"Documentation":"t"}, type_id="t", created=str(i))
    return dict(x, **kwargs)


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((policy.ROOT/"config/profiles.example.json").read_text())
        self.config["repositories"] = ["owner/project"]
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ",{"XDG_STATE_HOME":self.temp}))
        self.db = scheduler.registry()
        self.addCleanup(self.db.close)

    def test_discard_revoked_result(self):
        from factory import runs
        admission = row()
        rid = scheduler.claim(self.db, admission)
        scheduler.mark(self.db, rid, "held")
        job = self.db.execute("SELECT * FROM jobs").fetchone()
        runs.directory(rid).mkdir(parents=True)
        run = dict(id=rid, admission=admission, state="ready_for_publish")
        runs.save(run)
        with patch("factory.lifecycle.guard", return_value={}), patch.object(board, "observe") as observe:
            observe.return_value = {"status": "In Progress"}
            with self.assertRaises(ValueError):
                scheduler.discard(self.db, job)
            observe.return_value = {"status": "Backlog"}
            for key in ("write_started", "comment_pending", "publication_sha", "pr_pending"):
                runs.save(dict(run), **{key: True})
                with self.assertRaises(ValueError):
                    scheduler.discard(self.db, job)
            runs.save(run)
            scheduler.discard(self.db, job)
        self.assertEqual(runs.load(rid)["state"], "discarded")
        self.assertEqual(scheduler.status(self.db)[0]["state"], "cancelled")
        self.assertNotEqual(scheduler.claim(self.db, admission), rid)

    def test_question_retry(self):
        from factory import runs
        repo = "owner/project"
        self.config["publishers"][repo] = dict(login="test", auto_publish=True)
        run = dict(id="a"*32, issue=1, repo=repo, mode="github", role="architecture",
                   admission=row(), state="needs_input", question="Which file?")
        runs.directory(run["id"]).mkdir(parents=True)
        comments = []

        def post(endpoint, payload):
            self.assertEqual(endpoint, "repos/owner/project/issues/1/comments")
            comments.append(dict(payload, id=7, user={"login": "test"}))
            raise RuntimeError("interrupted")

        with patch.object(github, "settings", return_value=self.config), \
                patch.object(publisher, "authorize"), patch.object(runs, "validate", return_value=run), \
                patch("factory.prepare.get", return_value=comments), patch.object(publisher, "post", post):
            with self.assertRaises(ValueError):
                publisher.ask(dict(run, question="Closes #7"))
            with self.assertRaises(RuntimeError):
                publisher.ask(run)
            run = runs.load(run["id"])
            publisher.ask(run)
        self.assertEqual(len(comments), 1)
        self.assertIn("Which file?", comments[0]["body"])
        self.assertEqual(run["question_id"], 7)
        self.assertNotIn("comment_id", run)

    def blocked(self, error="Effort-Zuordnung fehlt", **issue):
        """One blocked job on a simulated GitHub. Returns tick, comments and the board row."""
        repo = "owner/project"
        self.config["scheduler"]["enabled"] = True
        self.config["publishers"][repo] = dict(login="test", auto_publish=True)
        current = row(**{"status": "Blocked", **issue})
        rid = scheduler.claim(self.db, row())
        scheduler.mark(self.db, rid, "blocked", error)
        remote = dict(comments=[], login="test", lose=None)

        def get(endpoint):
            return {"login": remote["login"]} if endpoint == "user" else list(remote["comments"])

        def post(endpoint, payload):
            self.assertEqual(endpoint, "repos/owner/project/issues/1/comments")
            if remote["lose"] != "request":
                remote["comments"].append(dict(payload, id=7, user={"login": "test"}))
            if remote["lose"]:
                raise RuntimeError("interrupted")

        for target, value in ((("board", "preflight"), lambda _: dict(ready=True, items=[])),
                              (("board", "observe"), lambda _: dict(current)),
                              (("prepare", "get"), get), (("publisher", "post"), post)):
            self.enterContext(patch(f"factory.{target[0]}.{target[1]}", value))
        return rid, lambda: scheduler.tick(self.config, self.db)[0], remote, current

    def test_blocked_reason_is_commented_once(self):
        rid, tick, remote, _ = self.blocked()
        for _ in range(3):
            self.assertEqual((tick()["comment"], len(remote["comments"])), ("done", 1))
        body = remote["comments"][0]["body"]
        self.assertTrue(body.startswith(f"<!-- factory-blocked:{rid} -->\nBlocked"))
        self.assertIn("Reason: Effort-Zuordnung fehlt\n", body)

    def test_blocked_reason_hides_unsafe_text(self):
        for error in ("@someone", "/home/user/file", "token: value", "Closes #7"):
            with self.subTest(error=error):
                _, tick, remote, _ = self.blocked(error)
                self.assertEqual(tick()["comment"], "done")
                self.assertNotIn(error, remote["comments"][0]["body"])
                self.assertIn("not safe to publish", remote["comments"][0]["body"])
                self.db.execute("DELETE FROM jobs")

    def test_blocked_reason_after_lost_reply(self):
        _, tick, remote, _ = self.blocked()
        remote["lose"] = "reply"
        self.assertEqual(tick()["comment"], "pending")
        self.assertEqual((tick()["comment"], len(remote["comments"])), ("done", 1))

    def test_unconfirmed_reason_is_never_repeated(self):
        _, tick, remote, _ = self.blocked()
        remote["lose"] = "request"
        self.assertEqual(tick()["comment"], "pending")
        remote["lose"] = None
        job = tick()
        self.assertEqual((job["comment"], remote["comments"]), ("pending", []))
        self.assertIn("manuell abgleichen", job["comment_error"])

    def test_blocked_reason_respects_board_and_identity(self):
        _, tick, remote, current = self.blocked(status="Backlog")
        self.assertIsNone(tick()["comment"])
        current["status"] = "Blocked"
        remote["login"] = "other"
        self.assertEqual((tick()["comment"], remote["comments"]), ("failed", []))
        remote["login"] = "test"
        self.assertEqual((tick()["comment"], len(remote["comments"])), ("done", 1))

    def test_question_needs_no_second_comment(self):
        from factory import runs
        rid, tick, remote, _ = self.blocked()
        runs.directory(rid).mkdir(parents=True)
        runs.save(dict(id=rid, scope=[], repo="owner/project", issue=1, state="needs_input", question_id=7))
        self.assertIsNone(tick()["comment"])
        self.assertEqual(remote["comments"], [])

    def test_eligibility(self):
        for arg in [dict(status=x) for x in ("Blocked","Backlog","In Progress","In Review","Done")] + [
                dict(state="CLOSED"),dict(repo="foreign/repo"),dict(dependencies=1)]:
            self.assertFalse(scheduler.queue([row(**arg)],self.config,{}))

    def test_fallback_is_bounded(self):
        providers = {"OpenAI","Anthropic"}
        self.assertEqual(scheduler.provider_choice(None, providers, ["OpenAI"]), "Anthropic")
        self.assertEqual(scheduler.provider_choice("OpenAI", providers, ["OpenAI"]), "OpenAI")
        with self.assertRaises(ValueError):
            scheduler.provider_choice("Google", providers, [])

    def test_priority_and_fifo(self):
        items = [row(i) for i in range(1,5)]
        items[2]["settings"]["Priority"] = "Urgent"
        queue = scheduler.queue(items,self.config,{"1":2,"2":1,"3":3,"4":1})
        self.assertEqual([x["issue"] for x in queue],[3,2,4,1])
        self.assertEqual(queue[1]["effort"], "Low")
        self.assertEqual(queue[1]["profile"]["effort"],"high")

    def test_cooldown_pin_and_unknown(self):
        self.assertTrue(scheduler.route(row(),self.config,["OpenAI"])["paused"])
        for task in (row(kind=None),row(kind="Review"),row(type_id="other"),
                     row(settings={"Provider":"Google","Effort":"Low"})):
            with self.assertRaises(ValueError):
                scheduler.route(task,self.config)

    def test_schema(self):
        schema = {k:(i,dict(zip(v,range(len(v))))) for i,(k,v) in enumerate(board.OPTIONS.items())}
        self.assertIsNone(board.selections(schema,[])["Provider"])
        value = dict(issue_field_name="Provider",issue_field_id=0,data_type="single_select",
                     single_select_option=dict(name="OpenAI",id=0),value=0)
        self.assertEqual(board.selections(schema,[value])["Provider"],"OpenAI")
        with self.assertRaises(ValueError):
            board.selections(schema,[dict(value,issue_field_id=42)])

    @patch("factory.board.scan", return_value=({"statuses":{}},[]))
    @patch("factory.board.fields",side_effect=RuntimeError("403"))
    def test_fail_closed(self,fields,scan):
        self.config["scheduler"]["projects"]["owner/project"]=1
        self.assertFalse(board.preflight(self.config)["ready"])
        with self.assertRaises(ValueError):
            scheduler.tick(self.config,self.db)
        self.assertFalse(scheduler.status(self.db))

    @patch("factory.lifecycle.graphql")
    @patch("factory.board.observe")
    def test_transition(self,read,write):
        x = row(project="p",item="i",field="f",statuses={"In Progress":"A"})
        read.side_effect = [x,dict(x,status="In Progress"),dict(x,status="In Progress")]
        board.transition(x,"In Progress")
        board.transition(x,"In Progress")
        write.assert_called_once()
        with self.assertRaises(ValueError):
            board.transition(x,"Done")

    @patch("factory.lifecycle.graphql")
    @patch("factory.board.observe",return_value=row(status="Backlog"))
    def test_manual_move(self,read,write):
        with self.assertRaises(ValueError):
            board.transition(row(),"Blocked")
        write.assert_not_called()

    def test_claim_survives_restart(self):
        scheduler.claim(self.db,row())
        other = scheduler.registry()
        self.addCleanup(other.close)
        with self.assertRaises(sqlite3.IntegrityError):
            scheduler.claim(other,row())
        with patch("factory.runs.spawn") as worker:
            scheduler.reconcile(other,other.execute("select * from jobs").fetchone(),self.config)
            worker.assert_not_called()
        self.assertEqual(scheduler.status(other)[0]["state"],"held")

    @patch("factory.board.preflight",return_value={"ready":True,"items":[row(i) for i in range(4)]})
    @patch("factory.scheduler.launch")
    def test_two_slots(self,start,preflight):
        self.config["scheduler"]["enabled"]=True
        scheduler.tick(self.config,self.db)
        self.assertEqual(start.call_count,2)

    @patch("factory.lifecycle.graphql")
    def test_pagination(self,query):
        def page(more):
            field = dict(id="f",options=[dict(name=k,id=k) for k in board.STATUSES])
            repo = dict(id="repo",isPrivate=True,viewerPermission="WRITE",
                        issueTypes=dict(nodes=[dict(id=k,name=k) for k in branches.TYPES],
                                        pageInfo=dict(hasNextPage=False)))
            items = dict(nodes=[dict(isArchived=False,fieldValueByName=None,
                                     content={"__typename":"PullRequest"})],
                         pageInfo=dict(hasNextPage=more,endCursor="next"))
            return dict(repository=repo,viewer=dict(login="Brockmann2020",projectV2=dict(
                id="p",field=field,viewerCanUpdate=True,items=items)))
        query.side_effect=[page(True),page(False)]
        self.assertEqual(board.scan("brockmann2020/noesis",1)[1],[])
        self.assertEqual(query.call_args.args[1]["cursor"],"next")


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.t = dict(id="a"*32,repo="owner/project",issue=2,role="architecture",category="documentation")

    def test_types(self):
        for kind,prefix in (("Documentation","docs/issue-"),("Architecture","adr/0006-"),
                            ("Bug","bug/"),("Feature","feat/"),("Investigation",None)):
            task = branches.request(dict(type=dict(name=kind),body="ADR ID: 0006"),["docs/adr/0006-a.md"])
            assigned = branches.assign(dict(self.t,**task),{})
            self.assertEqual(list(assigned.values()),[prefix+"2-"+self.t["id"]] if prefix else [])
        for kind in (None,"Architecture","Review"):
            with self.assertRaises(ValueError):
                branches.request(dict(type=dict(name=kind)),[])

    def test_investigations(self):
        for mode,keys in branches.MODES.items():
            task = dict(self.t,role="investigative",category="investigation",result_mode=mode)
            self.assertEqual(branches.assign(task,{}),{k:"spike/"+k+"/2-"+self.t["id"] for k in keys})

    def test_policy_freeze(self):
        t = self.t
        branches.freeze(t,{})
        names = branches.assign(t,{})
        config = {"branches":{t["repo"]:{"templates":{"documentation":"docs/{issue}-{run}"}}}}
        self.assertEqual(branches.assign(t,config),names)
        config["branches"][t["repo"]]["protected"]=["docs/*"]
        with self.assertRaises(ValueError):
            branches.assign(t,config)

    def test_reject_substitution(self):
        for changes in (dict(category=None),dict(category="bug"),dict(adr_id="0001"),
                        dict(role="review"),dict(id="bad"),dict(issue=False),
                        dict(base="docs/issue-2-"+self.t["id"])):
            with self.assertRaises(ValueError):
                branches.assign(dict(self.t,**changes),{})
        with self.assertRaises(ValueError):
            branches.assign(self.t,{"branches":{"owner/project":{"templates":{"documentation":"feat/{issue}-{run}"}}}})

    def test_untrusted_report(self):
        for text in ("Closes #22","Fixes owner/repo#42","https://example.com","GH_TOKEN=foo","@person"):
            with self.assertRaises(ValueError):
                publisher.safe_text(text)
