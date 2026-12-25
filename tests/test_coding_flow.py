"""Offline Feature and Bug lifecycle. No Docker fallback outside this test."""
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from factory import board, coding, controller, github, policy, runs, runtime, sbx, scheduler

REPO = "owner/project"
TEST = "python3 -B check.py"
SOURCE = {"AGENTS.md":"Offline test only", "app42.py":"answer = 0\n","app43.py":"answer = 1\n",
          "guide-token.md":"See [x](old.md)\n", "check.py":"import app42,app43\nassert 42 in (app42.answer,app43.answer)\n", ".env":"excluded"}
BASE = "a"*40


def task(n):
    kind = {42:"Feature",43:"Bug"}[n]
    return dict(issue=n, issue_id=f"I{n}", repo=REPO, repo_id="R", status="Todo",
                kind=kind, type_id="t", types={kind:"t"}, dependencies=0, state="OPEN",
                request=policy.digest([kind,"Fix answer"]), schema="schema",
                settings=dict.fromkeys(board.OPTIONS), created=str(n))


class Remote:
    def __init__(self):
        self.rows = {i:task(i) for i in (42,43)}
        self.refs = {"main":BASE}
        self.pulls = {}
        self.comments = {}
        self.calls = []
        self.blobs = {hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest(): (name,b)
                      for name,body in SOURCE.items() for b in [body.encode()]}

    def transition(self, row, status):
        assert status in ("In Progress","In Review","Blocked")
        self.rows[row["issue"]]["status"] = status

    def get(self, endpoint):
        if endpoint == "user":
            return {"login":"pilot"}
        root = "repos/"+REPO
        if endpoint == root:
            return dict(node_id="R", private=True, full_name=REPO, default_branch="main")
        path = endpoint.removeprefix(root+"/")
        if path.startswith("issues/"):
            n = int(path.split("/")[1])
            if "comments" in path:
                return self.comments.get(n,[])
            row = self.rows[n]
            return dict(node_id=row["issue_id"], state="open", title=row["kind"],
                        type=dict(name=row["kind"]), body="Fix answer",
                        html_url=f"https://github.com/{REPO}/issues/{n}")
        if path == "branches/main":
            return dict(name="main", commit={"sha":BASE}, protected=True)
        if path.startswith("git/trees/"):
            return dict(tree=[dict(path=name, sha=sha, type="blob", mode="100644", size=len(data))
                              for sha,(name,data) in self.blobs.items()])
        if path.startswith("git/blobs/"):
            sha = path.split("/")[-1]
            return dict(sha=sha, encoding="base64", content=base64.b64encode(self.blobs[sha][1]).decode())
        if path.startswith("git/commits/"):
            return dict(tree=dict(sha="c"*40))
        if path.startswith("git/matching-refs/heads/"):
            name = path.removeprefix("git/matching-refs/heads/")
            return ([dict(ref="refs/heads/"+name, object={"sha":self.refs[name]})]
                    if name in self.refs else [])
        if path.startswith("pulls/"):
            return self.pulls[int(path.split("/")[1])]
        if path.startswith("pulls?"):
            from urllib.parse import parse_qs
            name = parse_qs(path.split("?")[1])["head"][0].split(":")[1]
            return [pr for pr in self.pulls.values() if pr["head"]["ref"] == name]
        raise AssertionError(endpoint)

    def post(self, endpoint, data):
        path = endpoint.removeprefix("repos/"+REPO+"/")
        self.calls.append(path)
        if path=="git/trees":
            assert len(data["tree"]) == 1
            assert data["tree"][0]["path"] in ("app42.py","app43.py")
            assert data["tree"][0]["content"] == "answer = 42\n"
            return dict(sha="d"*40)
        if path=="git/commits":
            assert data["parents"] == [BASE]
            return dict(sha=policy.digest(data)[:40])
        if path=="git/refs":
            name = data["ref"].removeprefix("refs/heads/")
            assert name not in self.refs
            self.refs[name] = data["sha"]
            return {}
        if path=="pulls":
            name = data["head"]
            n = int(name.split("/")[1].removeprefix("issue-").split("-")[0])
            assert data["body"].startswith(f"Closes #{n}\n")
            repo = dict(full_name=REPO)
            pr = dict(state="open",number=n+10,draft=False,title=data["title"],body=data["body"],
                      user={"login":"pilot"},html_url=f"https://github.com/{REPO}/pull/{n+10}",
                      head=dict(ref=name,sha=self.refs[name],repo=repo),base=dict(ref="main",sha=BASE,repo=repo))
            self.pulls[n+10] = pr
            return pr
        if path.endswith("/comments"):
            n = int(path.split("/")[1])
            assert n not in self.comments
            self.comments[n] = [dict(id=n,user={"login":"pilot"},body=data["body"])]
            return self.comments[n][0]
        raise AssertionError(path)


class CodingFlow:
    real = False

    def setUp(self):
        opts = dict(github.settings().get("sbx",{})) if self.real else {}
        opts.update(enabled=True, isolation_verified=True, repositories={
            REPO:dict(checks=[TEST],publish=["app42.py","app43.py"])})
        if self.real:
            tmp = tempfile.mkdtemp(prefix="bf-sbx-flow-")
            print("Local VM evidence",tmp)
        else:
            tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME":tmp}))
        self.remote = remote = Remote()
        config = json.loads((policy.ROOT/"config/profiles.example.json").read_text())
        config.update(repositories=[REPO], sbx=opts, publishers={
            REPO:dict(login="pilot",name="Test",email="example@example.org",auto_publish=True)})
        config["roles"]["coding"].update(enabled=True,authorized=["sol-high"])
        config["scheduler"].update(enabled=True,native_confirmed=True,timeout=300,schema={REPO:"schema"},
            scopes={r["issue_id"]:dict(repo=REPO,request=r["request"],base="main",full=True,
                                       paths=[f"app{r['issue']}.py"],sources=["check.py"]) for r in remote.rows.values()})
        self.config = config
        self.db = scheduler.registry()
        self.addCleanup(self.db.close)
        self.pool = self.enterContext(concurrent.futures.ThreadPoolExecutor(2))
        self.futures = {}
        self.barrier = threading.Barrier(2,timeout=120)
        self.containers = {}
        self.enterContext(patch("factory.github.settings",return_value=config))
        self.enterContext(patch("factory.prepare.get",side_effect=remote.get))
        self.post = self.enterContext(patch("factory.publisher.post",side_effect=remote.post))
        self.enterContext(patch("factory.controller.cleanup"))
        self.enterContext(patch("factory.controller.check_host"))
        self.enterContext(patch("factory.controller.session",side_effect=self.stub))
        self.enterContext(patch("factory.coding.start",side_effect=self.start))
        self.enterContext(patch("factory.board.preflight",return_value=dict(ready=True,items=list(remote.rows.values()))))
        self.enterContext(patch("factory.board.observe",side_effect=lambda r:remote.rows[r["admission"]["issue"]].copy()))
        self.enterContext(patch("factory.board.transition",side_effect=remote.transition))
        self.enterContext(patch("factory.lifecycle.graphql",side_effect=lambda _,v:dict(repository={
            "pullRequest":{"closingIssuesReferences":{"nodes":[{"id":"I"+str(v["n"]-10)}]}}})))
        if not self.real:
            self.enterContext(patch("factory.sbx.doctor",return_value=dict(ready=True,errors=[])))
            self.enterContext(patch("factory.sbx.create",side_effect=self.create))
            self.enterContext(patch("factory.sbx.hold",side_effect=lambda _:contextlib.nullcontext()))
            self.enterContext(patch("factory.sbx.execute",side_effect=self.execute))
            self.enterContext(patch("factory.sbx.cleanup",side_effect=self.cleanup))

    def start(self,run):
        self.assertEqual(self.remote.rows[run["issue"]]["status"],"In Progress")
        self.futures[run["id"]] = self.pool.submit(coding.supervise,dict(run))

    def create(self,run):
        cid = runtime.docker("run","-d","--pull=never","--network=none","--read-only","--cap-drop=ALL",
                             "--security-opt=no-new-privileges","--user=10001:10001",
                             "--tmpfs=/tmp:rw,size=32m,mode=1777","-w","/tmp",
                             "python:3.12-slim","sleep","300")
        self.containers[run["id"]] = cid

    def execute(self,run,script,*,data,timeout):
        script = script.replace("/usr/bin/python3", "/usr/local/bin/python3")
        proc = subprocess.run(["docker","exec","-i",self.containers[run["id"]],"sh","-c",script],
                              input=data,capture_output=True,timeout=timeout)
        return proc.returncode,proc.stdout,proc.stderr

    def cleanup(self,run):
        cid = self.containers.pop(run["id"],None)
        if cid:
            runtime.docker("rm","-f",cid)

    @contextlib.contextmanager
    def stub(self,run):
        self.barrier.wait()
        n = run["issue"]
        cmds = iter([(None,f'test ! -e .env && test ! -e ../other && echo {n} > ../other'),
                     (0,TEST), (1,f"printf 'answer = 42\\n' > app{n}.py"),
                     (0,TEST), (0,f'test "$(cat ../other)" = {n}'), (0,"")])
        def answer(request):
            expected,script = next(cmds,(1,""))
            if expected is None:
                self.assertEqual(request["rules"],{"AGENTS.md":"Offline test only"})
                self.assertNotIn(".env",request["files"])
            else:
                self.assertEqual(request["exit_code"],expected)
            return dict(effective=run["profile"],status="command" if script else "ok",
                        script=script,question="",summary=dict.fromkeys(policy.REPORT_FIELDS["coding"],"Checked"))
        yield answer

    def test_feature_and_bug(self):
        before = (policy.ROOT/"README.md").read_bytes()
        jobs = scheduler.tick(self.config,self.db)
        self.assertEqual([j["state"] for j in jobs],["running","running"],jobs)
        for rid,future in self.futures.items():
            future.result(timeout=340)
            folder = runs.directory(rid)
            self.assertEqual(json.loads((folder/"completion.json").read_text())["state"],"validating",
                             (folder/"logs.txt").read_text())
            if self.real:
                print((folder/"metrics.json").read_text())
        for _ in range(2):
            jobs = scheduler.tick(self.config,self.db)
            self.assertEqual([j["state"] for j in jobs],["review","review"],jobs)
        self.assertEqual(len(self.futures),2)
        for key in ("owner_key","sandbox_id"):
            self.assertEqual(len({runs.load(rid)[key] for rid in self.futures}),2)
        for n,prefix in ((42,"feat"),(43,"bug")):
            rid = next(j["id"] for j in jobs if j["issue"]==f"I{n}")
            run = runs.load(rid)
            self.assertIn(f"{prefix}/{n}-{rid}",self.remote.refs)
            self.assertEqual(self.remote.rows[n]["status"],"In Review")
            self.assertEqual(len(self.remote.comments[n]),1)
            self.assertEqual([e["exit_code"] for e in run["evidence"]],[0,1,0,0,0,0])
            self.assertTrue(run["removed"])
            if self.real:
                self.assertEqual(sbx.inspect(run)["stage"],"removed")
        self.assertEqual(len(self.remote.pulls),2)
        self.assertFalse(self.containers)
        self.assertEqual((policy.ROOT/"README.md").read_bytes(),before)

    def test_documentation_is_corrected_before_publication(self):
        self.remote.rows[43]["status"] = "Backlog"
        name = "guide-token.md"
        row = self.remote.rows[42]
        row.update(kind="Documentation",types={"Documentation":"t"},
                   request=policy.digest(["Documentation","Fix answer"]))
        self.config["roles"]["architecture"].update(enabled=True,authorized=["sol-high"])
        self.config["scheduler"]["scopes"]["I42"].update(request=row["request"],paths=[name],sources=["AGENTS.md"])
        check = f"grep -q old ../base/{name} && if grep -n old {name}; then exit 1; fi"
        self.config["sbx"]["repositories"][REPO]["documentation"] = dict(publish=[name],checks=[check])
        seen = []
        @contextlib.contextmanager
        def session(run):
            self.assertEqual((run["role"],run["backend"],run["timeout"]),("architecture","sbx",3600))
            # Tampering with the copies, a foreign file, a bad report and a failing check come first.
            steps = iter([("mkdir ../base ../verify && echo x > app42.py",None), ("","Done"),
                          (f"echo 'answer = 0' > app42.py; echo 'See [x](old.md) twice' > {name}",None),
                          ("","Done"), (f"echo 'See [x](new.md)' > {name}",None),
                          ("","See https://example.org"), ("","Done")])
            def reply(request):
                seen.append(request)
                script, text = next(steps)
                return dict(effective=run["profile"],status="command" if script else "ok",script=script,
                            question="",summary=dict.fromkeys(policy.REPORT_FIELDS["architecture"],text or ""))
            yield reply
        def publish(endpoint,data):
            if endpoint.endswith("/git/trees"):
                self.assertEqual([(x["path"],x["content"]) for x in data["tree"]],[(name,"See [x](new.md)\n")])
                return dict(sha="d"*40)
            return self.remote.post(endpoint,data)
        self.post.side_effect = publish
        with patch("factory.controller.session",side_effect=session):
            jobs = scheduler.tick(self.config,self.db)
            self.assertEqual(len(self.futures),1,jobs)
            next(iter(self.futures.values())).result(timeout=340)
        self.assertEqual(seen[0]["checks"],[check])
        rejected = [x["stderr"] for x in seen[1:] if "host rejected" in x["stderr"]]
        self.assertEqual(len(rejected),3)
        for text, reason in zip(rejected,("outside the ticket scope","check 1 failed","contains a link")):
            self.assertIn(reason,text)
        self.assertIn("app42.py",rejected[0])
        self.assertTrue(any("1:See" in x.get("stdout","") for x in seen))
        job = scheduler.tick(self.config,self.db)[0]
        self.assertEqual(job["state"],"review",job)
        self.assertIn(f"docs/issue-42-{job['id']}",self.remote.refs)
        self.assertEqual(self.remote.rows[42]["status"],"In Review")
        self.assertIn("command hashes",self.remote.comments[42][0]["body"])


@unittest.skipUnless(os.getenv("FACTORY_DOCKER_TESTS")=="1","offline Docker shell stand-in")
class OfflineFlow(CodingFlow,unittest.TestCase):
    def completed_workers(self):
        scheduler.tick(self.config,self.db)
        self.assertEqual(len(self.futures),2)
        for future in self.futures.values():
            future.result(timeout=90)

    def test_revoked_scope_and_modified_output(self):
        self.completed_workers()
        self.remote.rows[42]["status"] = "Backlog"
        rid = next(key for key in self.futures if runs.load(key)["issue"]==43)
        (runs.directory(rid)/"output/tree/app42.py").write_text("outside scope")
        for _ in range(2):
            scheduler.tick(self.config,self.db)
        self.assertEqual(len(self.futures),2)
        # Only the blocked issue gets a comment, never the manually withdrawn one.
        self.assertEqual(self.remote.calls,["issues/43/comments"])
        self.assertIn(f"factory-blocked:{rid}",self.remote.comments[43][0]["body"])
        self.assertEqual(self.remote.rows[42]["status"],"Backlog")
        self.assertEqual(runs.load(rid)["state"],"failed")

    def test_rename_publishes_both_endpoints(self):
        self.remote.rows[43]["status"] = "Backlog"
        rules = self.config["sbx"]["repositories"][REPO]
        rules.update(allow_delete=True,checks=["test -f renamed.py && test ! -f app42.py"])
        rules["publish"].append("renamed.py")
        self.config["scheduler"]["scopes"]["I42"]["paths"].append("renamed.py")
        @contextlib.contextmanager
        def rename(run):
            cmds = iter(["mv app42.py renamed.py",""])
            def reply(_):
                script = next(cmds)
                return dict(effective=run["profile"],status="command" if script else "ok",
                            script=script,question="",summary=dict.fromkeys(policy.REPORT_FIELDS["coding"],"Renamed"))
            yield reply
        def publish(endpoint,data):
            if endpoint.endswith("/git/trees"):
                self.assertEqual(data["tree"],[
                    dict(path="app42.py",mode="100644",type="blob",sha=None),
                    dict(path="renamed.py",mode="100644",type="blob",content=SOURCE["app42.py"])])
                return dict(sha="d"*40)
            return self.remote.post(endpoint,data)
        self.post.side_effect = publish
        with patch("factory.controller.session",side_effect=rename):
            scheduler.tick(self.config,self.db)
            self.assertEqual(len(self.futures),1)
            next(iter(self.futures.values())).result(timeout=60)
        self.assertEqual(scheduler.tick(self.config,self.db)[0]["state"],"review")

    def test_tampering_with_allowed_file_or_evidence(self):
        self.completed_workers()
        for rid in self.futures:
            folder = runs.directory(rid)/"output"
            n = runs.load(rid)["issue"]
            if n==42:
                (folder/"tree/app42.py").write_text("answer = 7")
            else:
                result = json.loads((folder/"result.json").read_text())
                result["evidence"][1]["exit_code"] = 0
                (folder/"result.json").write_text(json.dumps(result))
        scheduler.tick(self.config,self.db)
        self.assert_only_errors_reported()
        for rid in self.futures:
            self.assertEqual(runs.load(rid)["state"],"failed")

    def assert_only_errors_reported(self):
        self.assertEqual(self.remote.refs,{"main":BASE})
        self.assertEqual(sorted(self.remote.calls),["issues/42/comments","issues/43/comments"])
        for rid in self.futures:
            run = runs.load(rid)
            body = self.remote.comments[run["issue"]][0]["body"]
            self.assertIn(f"factory-blocked:{rid}",body)
            self.assertIn(run["error"],body)

    def test_no_change_and_question_are_blockers(self):
        @contextlib.contextmanager
        def ask(run):
            question = "Which offline dependency?" if run["issue"]==42 else ""
            yield lambda _:dict(effective=run["profile"],status="needs_input" if question else "ok",
                                script="",question=question,
                                summary=dict.fromkeys(policy.REPORT_FIELDS["coding"],"No change required"))
        with patch("factory.controller.session",side_effect=ask):
            self.completed_workers()
        for _ in range(2):
            scheduler.tick(self.config,self.db)
        self.assertEqual(self.remote.pulls,{})
        self.assertEqual(self.remote.refs,{"main":BASE})
        self.assertEqual(len(self.remote.comments),2)
        for n in self.remote.rows:
            self.assertEqual(self.remote.rows[n]["status"],"Blocked")
            self.assertEqual(len(self.remote.comments[n]),1)

    def test_names_chosen_by_the_worker_stay_private(self):
        @contextlib.contextmanager
        def session(run):
            steps = iter(["touch 'visit evil.example' .env"])
            yield lambda _:dict(effective=run["profile"],script=(script := next(steps,"")),question="",
                                status="command" if script else "ok",
                                summary=dict.fromkeys(policy.REPORT_FIELDS["coding"],"Done"))
        with patch("factory.controller.session",side_effect=session):
            self.completed_workers()
        scheduler.tick(self.config,self.db)
        self.assert_only_errors_reported()
        for rid in self.futures:
            self.assertRegex(runs.load(rid)["error"],"after 3 corrections. The result breaks a file or report rule")
            self.assertIn(".env",(runs.directory(rid)/"logs.txt").read_text())
            self.assertNotIn("evil",json.dumps(self.remote.comments))

    def test_failing_mandatory_check(self):
        self.config["sbx"]["repositories"][REPO]["checks"] = ["exit 2"]
        self.completed_workers()
        scheduler.tick(self.config,self.db)
        self.assert_only_errors_reported()
        for rid in self.futures:
            self.assertEqual(runs.load(rid)["state"],"failed")
            self.assertRegex(runs.load(rid)["error"],"after 3 corrections.*check 1 failed with exit code 2")
            rows = [json.loads(x) for x in (runs.directory(rid)/"commands.jsonl").read_text().splitlines()]
            self.assertEqual([x["exit_code"] for x in rows if x["stage"]=="verify"],[2]*4)

    def test_recover_lost_publication_receipts(self):
        self.completed_workers()
        def lost(endpoint, data):
            posted = self.remote.post(endpoint,data)
            if ((endpoint.endswith("/pulls") and posted["number"]==52)
                    or endpoint.endswith("/issues/43/comments")):
                raise RuntimeError("lost reply")
            return posted
        self.post.side_effect = lost
        jobs = scheduler.tick(self.config,self.db)
        self.assertEqual([j["state"] for j in jobs],["held","held"],jobs)
        self.post.side_effect = self.remote.post
        for job in jobs:
            scheduler.mark(self.db,job["id"],"running")
        for _ in range(2):
            jobs = scheduler.tick(self.config,self.db)
            self.assertEqual([j["state"] for j in jobs],["review","review"],jobs)
        self.assertEqual(self.remote.calls.count("pulls"),2)
        self.assertEqual(len(self.remote.comments),2)
        self.assertEqual(self.remote.calls.count("git/refs"),2)
        self.assertEqual(len(self.futures),2)


@unittest.skipUnless(os.getenv("FACTORY_SBX_TESTS")=="1","opt in to real local microVMs")
class LocalFlow(CodingFlow,unittest.TestCase):
    real = True
