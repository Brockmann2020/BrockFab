"""M1 contract test with an offline container and in-memory GitHub responses."""
import base64
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from factory import policy, runtime
from factory.__main__ import execute, parser
from test_docker import offline_codex


def command(*args):
    return execute(parser().parse_args(args))


@unittest.skipUnless(os.getenv("FACTORY_DOCKER_TESTS") == os.getenv("FACTORY_CODEX_TESTS") == "1",
                     "requires architecture image")
class PilotTests(unittest.TestCase):
    def setUp(self):
        self.base = "a" * 40
        self.sha = "b" * 40
        self.heads = {"main": self.base}
        self.pulls = []
        self.comments = []
        self.calls = []
        self.issue = dict(node_id="I42",type={"name":"Documentation"},state="open", title="ADR", body="Read this", updated_at="today",
                          html_url="https://github.com/owner/project/issues/42")
        self.config = json.loads((policy.ROOT / "config/profiles.example.json").read_text())
        self.config["repositories"] = ["owner/project"]
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": folder}))
        self.enterContext(patch("factory.github.settings", return_value=self.config))
        self.enterContext(patch("factory.prepare.get", self.get))
        self.enterContext(patch("factory.publisher.post", self.post))
        self.enterContext(patch("factory.providers.cli.verify"))
        self.enterContext(patch("factory.runtime.create", self.create))

    def get(self, endpoint):
        if endpoint == "user":
            return dict(login="pilot")
        path = endpoint.removeprefix("repos/owner/project/")
        if endpoint == "repos/owner/project":
            return dict(node_id="R1", private=True, full_name="owner/project", default_branch="main")
        if path == "issues/42":
            return self.issue
        if path == "branches/main":
            return dict(name="main", commit={"sha": self.heads["main"]}, protected=True)
        if path.startswith("git/trees/"):
            return dict(tree=[dict(path=name, sha=self.base, type="blob", mode="100644", size=4)
                              for name in ("AGENTS.md", "docs/spike.md", "private.md")])
        if path.startswith("git/blobs/"):
            return dict(sha=self.base, encoding="base64", content=base64.b64encode(b"text").decode())
        if path.startswith("git/commits/"):
            return dict(tree=dict(sha="c" * 40))
        if path.startswith("git/matching-refs/heads/"):
            name = path.removeprefix("git/matching-refs/heads/")
            if name in self.heads:
                return [dict(ref="refs/heads/" + name, object={"sha": self.heads[name]})]
            return []
        if path.startswith("issues/42/comments?"):
            return self.comments
        if path == "pulls/7":
            return self.pulls[0]
        if path.startswith("pulls?"):
            return self.pulls
        self.fail(endpoint)

    def post(self, endpoint, payload):
        action = endpoint.removeprefix("repos/owner/project/")
        self.calls.append(action)
        if action == "git/trees":
            self.assertEqual(len(payload["tree"]), 2)
            self.assertEqual(payload["tree"][0]["path"], "docs/new.md")
            self.assertIn("Status: Draft", payload["tree"][0]["content"])
            return dict(sha="d" * 40)
        if action == "git/commits":
            self.assertEqual(payload["parents"], [self.base])
            return dict(sha=self.sha)
        if action == "git/refs":
            name = payload["ref"].removeprefix("refs/heads/")
            self.assertTrue(name.startswith("docs/issue-42-"))
            self.assertNotIn(name, self.heads)
            self.heads[name] = self.sha
            raise RuntimeError("interrupted after branch")
        if action == "issues/42/comments":
            self.comments.append(dict(id=9,user={"login":"pilot"},body=payload["body"]))
            raise RuntimeError("interrupted after comment")
        if action == "pulls":
            self.pulls.append(dict(state="open", number=7, draft=False, title=payload["title"], user={"login":"pilot"}, body=payload["body"], html_url="https://github.com/owner/project/pull/7",
                                   base=dict(ref="main", sha=self.base, repo=dict(full_name="owner/project")),
                                   head=dict(ref=payload["head"], sha=self.sha, repo=dict(full_name="owner/project"))))
            raise RuntimeError("interrupted after PR")
        self.fail(endpoint)

    def create(self, run_id, timeout, provider, mode):
        self.assertEqual(provider, "codex")
        self.assertEqual(mode, "github")
        return offline_codex("", "--label", "ai-factory.mode=github",
                             "--label", "ai-factory.run=" + run_id)

    def test_snapshot_to_pr(self):
        snapshot = command("prepare", "--repo", "owner/project", "--issue", "42",
                           "--base", "main", "--path", "docs/new.md", "--path", "docs/spike.md", "--source", "docs/spike.md")
        spawn = ["spawn", "--repo", "owner/project", "--issue", "42", "--role", "architecture",
                 "--provider", "codex", "--snapshot", snapshot["hash"]]
        with patch.dict(self.issue, body="Changed"):
            with self.assertRaisesRegex(ValueError, "geändert"):
                command(*spawn)
        start = runtime.start

        def offline_start(cid, source):
            self.assertFalse((source / "tree/private.md").exists())
            shutil.copyfile(policy.FIXTURES / "codex-stub.cjs", source / "stub.cjs")
            start(cid, source)

        with patch("factory.runtime.start", offline_start):
            run = command(*spawn)
        self.assertEqual(runtime.docker("wait", run["container"]), "0")
        rid = run["id"]
        ready = command("status", rid)
        self.assertEqual(ready["state"], "ready_for_publish")
        self.assertEqual(ready["changed"], ["docs/new.md", "docs/spike.md"])
        self.assertIn("Draft", command("diff", rid))
        self.assertIsNone(command("publish", rid)["approval"])
        self.config["publishers"]["owner/project"] = dict(login="pilot", name="Test", email="test@example.org")
        approval = command("publish", rid)["approval"]
        publish = ["publish", rid, "--approve", approval]
        with self.assertRaises(ValueError):
            command("publish", rid, "--approve", "bad")
        with patch.dict(self.heads, main="e" * 40):
            with self.assertRaisesRegex(ValueError, "geändert"):
                command(*publish)
        for key,bad in (("role","coding"),("issue",7),("category","bug"),("adr_id","0401"),
                        ("repo","foreign/project"),("base_sha","d"*40),("scope",[]),
                        ("snapshot","e"*64),("branches",{"architecture":"docs/issue-42-other"}),
                        ("result_mode","comment"),("output_hash","bad")):
            from factory import publisher
            with self.subTest(key=key), self.assertRaises((ValueError,KeyError)):
                publisher.publish(dict(ready,**{key:bad}),approval)
        self.assertFalse(self.calls)
        with self.assertRaisesRegex(RuntimeError, "after branch"):
            command(*publish)
        with self.assertRaisesRegex(RuntimeError, "after PR"):
            command(*publish)
        with patch.dict(self.pulls[0], title="Human edit"):
            with self.assertRaises(ValueError):
                command(*publish)
        with self.assertRaisesRegex(RuntimeError, "after comment"):
            command(*publish)
        links = command(*publish)["links"]
        self.assertEqual(command(*publish)["links"], links)
        self.assertEqual(links[1], self.pulls[0]["html_url"])
        self.assertEqual(self.calls, ["git/trees", "git/commits", "git/refs", "pulls", "issues/42/comments"])
        self.assertEqual(command("status", rid)["state"], "succeeded")

    def test_scheduled_investigation(self):
        from factory import board, scheduler, runs
        self.issue["type"]["name"] = "Investigation"
        repo = "owner/project"
        self.config["publishers"][repo] = dict(login="pilot",name="Test",email="test@example.org",auto_publish=True)
        self.config["roles"]["investigative"]["authorized"] = ["sol-high"]
        request = policy.digest(["ADR","Read this"])
        scope = dict(repo=repo,request=request,base="main",paths=[],sources=["docs/spike.md"])
        self.config["scheduler"].update(enabled=True,native_confirmed=True,scopes={"I42":scope},schema={repo:"schema"})
        row = dict(repo=repo, repo_id="R1", issue_id="I42",issue=42,kind="Investigation",
                   type_id="t",types={"Investigation":"t"},dependencies=0,request=request,
                   schema="schema",state="OPEN",status="Todo",settings=dict.fromkeys(board.OPTIONS),
                   created="today")
        db = scheduler.registry()
        self.addCleanup(db.close)
        start = runtime.start
        def offline_start(cid,source):
            self.assertEqual(row["status"],"In Progress")
            shutil.copyfile(policy.FIXTURES/"codex-stub.cjs",source/"stub.cjs")
            start(cid,source)
        self.enterContext(patch("factory.runtime.start",offline_start))
        self.enterContext(patch.object(board,"preflight",return_value=dict(ready=True,items=[row])))
        self.enterContext(patch.object(board,"observe",side_effect=lambda _:row.copy()))
        self.enterContext(patch.object(board,"transition",side_effect=lambda _,status:row.update(status=status)))
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"running",jobs)
        rid = jobs[0]["id"]
        self.assertEqual(runtime.docker("wait",runs.load(rid)["container"]),"0")
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"held",jobs)
        self.assertEqual(self.calls,["issues/42/comments"])
        scheduler.mark(db,rid,"running")
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"review",jobs)
        self.assertEqual(row["status"],"In Review")
        self.assertEqual(self.calls,["issues/42/comments"])
        row.update(state="CLOSED",status="Done")
        self.assertEqual(scheduler.tick(self.config,db)[0]["state"],"reconciled")

    def documentation(self):
        """Prepare one scheduled Documentation issue. Returns registry, board row and link nodes."""
        from factory import board, scheduler
        repo = "owner/project"
        self.config["publishers"][repo] = dict(login="pilot", name="Test", email="test@example.org", auto_publish=True)
        request = policy.digest(["ADR","Read this"])
        scope = dict(repo=repo, request=request, base="main", full=True,
                     paths=["docs/new.md","docs/spike.md"], sources=["docs/spike.md"])
        self.config["scheduler"].update(enabled=True, native_confirmed=True, scopes={"I42":scope}, schema={repo:"schema"})
        row = dict(repo=repo,repo_id="R1",issue_id="I42",issue=42,kind="Documentation",
                   type_id="t",types={"Documentation":"t"},dependencies=0,request=request,
                   schema="schema",state="OPEN",status="Todo",settings=dict.fromkeys(board.OPTIONS),
                   created="today")
        nodes = [{"id":"I42"}]
        db = scheduler.registry()
        self.addCleanup(db.close)
        start = runtime.start
        def offline_start(cid,source):
            self.assertEqual(row["status"],"In Progress")
            shutil.copyfile(policy.FIXTURES/"codex-stub.cjs",source/"stub.cjs")
            start(cid,source)
        self.enterContext(patch("factory.runtime.start",offline_start))
        self.enterContext(patch.object(board,"preflight",return_value=dict(ready=True,items=[row])))
        self.enterContext(patch.object(board,"observe",side_effect=lambda _:row.copy()))
        self.enterContext(patch.object(board,"transition",side_effect=lambda _,status:row.update(status=status)))
        self.enterContext(patch("factory.lifecycle.graphql",return_value={
            "repository":{"pullRequest":{"closingIssuesReferences":{"nodes":nodes}}}}))
        return db, row, nodes

    def test_scheduled_documentation_recovery(self):
        from factory import scheduler, runs
        db, row, _ = self.documentation()
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"running",jobs)
        rid = jobs[0]["id"]
        self.assertEqual(runtime.docker("wait",runs.load(rid)["container"]),"0")
        for operation in ("git/refs","pulls","issues/42/comments"):
            jobs = scheduler.tick(self.config,db)
            self.assertEqual(jobs[0]["state"],"held",jobs)
            self.assertEqual(self.calls[-1],operation)
            scheduler.mark(db,rid,"running")
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"review",jobs)
        self.assertEqual(row["status"],"In Review")
        self.assertTrue(self.pulls[0]["body"].startswith("Closes #42\n"))
        self.pulls[0].update(state="closed",merged=True)
        jobs = scheduler.tick(self.config,db)
        self.assertEqual(jobs[0]["state"],"review")
        self.assertTrue(jobs[0]["error"])
        row.update(state="CLOSED",status="Done")
        self.assertEqual(scheduler.tick(self.config,db)[0]["state"],"reconciled")
        self.assertEqual(self.calls,["git/trees","git/commits","git/refs","pulls","issues/42/comments"])

    def test_late_issue_link(self):
        from factory import publisher
        plan = dict(repo="owner/project",issue_id="I42")
        def answers(*nodes):
            return patch("factory.lifecycle.graphql",side_effect=[
                {"repository":{"pullRequest":{"closingIssuesReferences":{"nodes":n}}}} for n in nodes])
        right, wrong = [{"id":"I42"}], [{"id":"I7"}]
        with patch("factory.publisher.time.sleep") as sleep:
            with answers([],[],right):
                publisher.verify_link(plan,7,10)
            self.assertEqual(sleep.call_count,2)
            for replies in ([wrong],[[],wrong],[[]]*10):
                with self.subTest(replies=replies), answers(*replies), self.assertRaises(ValueError):
                    publisher.verify_link(plan,7,10)

    def test_merged_before_final_comment(self):
        from factory import scheduler, runs
        db, row, nodes = self.documentation()
        nodes.clear()
        self.enterContext(patch("factory.publisher.time.sleep"))
        rid = scheduler.tick(self.config,db)[0]["id"]
        self.assertEqual(runtime.docker("wait",runs.load(rid)["container"]),"0")
        for reason in ("after branch","after PR","Issue-Verknüpfung"):
            scheduler.mark(db,rid,"running")
            job = scheduler.tick(self.config,db)[0]
            self.assertEqual(job["state"],"held",job)
            self.assertIn(reason,job["error"])
        calls = list(self.calls)
        nodes.append({"id":"I42"})
        recover = lambda: scheduler.command(parser().parse_args(["recover",rid,"--merged"]))[0]["state"]
        with self.assertRaisesRegex(ValueError,"Abschluss"):
            recover()
        row.update(state="CLOSED",status="Done")
        with self.assertRaisesRegex(ValueError,"gemergter"):
            recover()
        self.pulls[0].update(state="closed",merged_at="today")
        for change in (dict(body="Closes #42"),dict(user={"login":"other"}),
                       dict(head=dict(self.pulls[0]["head"],sha="f"*40))):
            with self.subTest(change=change), patch.dict(self.pulls[0],change), self.assertRaises(ValueError):
                recover()
        self.assertEqual(runs.load(rid)["state"],"ready_for_publish")
        self.assertEqual(recover(),"reconciled")
        run = runs.load(rid)
        self.assertEqual((run["state"],run["pr"],run["pr_pending"]),("succeeded",7,False))
        self.assertEqual((self.calls,self.comments),(calls,[]))
        self.assertEqual(scheduler.tick(self.config,db)[0]["state"],"reconciled")
