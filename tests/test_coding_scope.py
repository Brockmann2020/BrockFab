"""Offline regression tests for the host's Coding contract."""
import base64
import hashlib
import json
import shutil
import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

from factory import branches, coding_scope, github, policy, prepare, publisher, runs


def evidence(command, code):
    return dict(command_sha256=hashlib.sha256(command.encode()).hexdigest(),
                exit_code=code, stdout_sha256="1"*64, stderr_sha256="2"*64)


class CodingTests(unittest.TestCase):
    def setUp(self):
        self.repo = "owner/project"
        self.sha = "a"*40
        self.rules = dict(publish=["src/", "tests/"], exclude=["private/"], checks=["python3 -B test.py"])
        self.config = dict(repositories=[self.repo], scheduler=dict(enabled=True),
                           publishers={self.repo:dict(auto_publish=True, login="owner",
                                                     name="Test", email="test@example.org")},
                           sbx=dict(enabled=True, isolation_verified=True, repositories={self.repo:self.rules}))
        data = {"AGENTS.md":"Read me", "src/a.py":"untested\n", "notes.md":"context",
                "src/AGENTS.md":"Read me too", "tests/test.py":"test original\n",
                ".env":"excluded", ".ssh/id_ed25519":"excluded", "private/config":"excluded",
                "config/profiles.json":"excluded", "nested/.npmrc":"excluded"}
        self.tree = [dict(path=path, mode="100644", type="blob", sha=hashlib.sha1(body.encode()).hexdigest(),
                          size=len(body)) for path,body in data.items()]
        self.blobs = {entry["sha"]:data[entry["path"]] for entry in self.tree}
        self.kind = "Feature"
        self.args = Namespace(repo=self.repo, issue="13", path=["src/a.py","tests/test_new.py"],
                              source=["src/a.py"], base="main")
        self.enterContext(patch.object(github, "settings", return_value=self.config))
        self.enterContext(patch.object(prepare, "get", self.get))
        self.post = self.enterContext(patch.object(publisher, "post", side_effect=AssertionError))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"XDG_STATE_HOME":folder}))

    def get(self, endpoint):
        path = endpoint.removeprefix("repos/owner/project")
        if not path:
            return dict(private=True, node_id="R", full_name=self.repo, default_branch="main")
        if path == "/issues/13":
            return dict(type=dict(name=self.kind), state="open", node_id="I", title="Task", body="Edit",
                        html_url="https://github.com/owner/project/issues/13")
        if path == "/branches/main":
            return dict(name="main", commit=dict(sha=self.sha))
        if path == f"/git/trees/{self.sha}?recursive=1":
            return dict(tree=self.tree)
        if path.startswith("/git/blobs/"):
            sha = path.rsplit("/", 1)[-1]
            body = self.blobs[sha]
            self.assertNotEqual(body,"excluded")
            return dict(sha=sha, encoding="base64", content=base64.b64encode(body.encode()).decode())
        self.fail(endpoint)

    def test_complete_source_and_exclusions(self):
        for kind, prefix in (("Feature","feat/"),("Bug","bug/")):
            self.kind = kind
            ticket, files = prepare.capture(self.args)
            self.assertEqual(set(files), {"src/a.py","AGENTS.md","src/AGENTS.md","tests/test.py","notes.md"})
            self.assertEqual(ticket["paths"],self.args.path)
            self.assertEqual(branches.assign(dict(ticket,id="f"*32),self.config)["coding"],
                             prefix + "13-" + "f"*32)
        self.args.source = ["private/config"]
        with self.assertRaises(ValueError):
            prepare.capture(self.args)

    def test_ineligible(self):
        with patch.dict(self.config["sbx"],enabled=False), self.assertRaises(ValueError):
            prepare.capture(self.args)
        for key in ("publish","checks"):
            with patch.dict(self.rules, {key:[]}), self.assertRaises(ValueError):
                prepare.capture(self.args)
        self.kind = "Documentation"
        with self.assertRaisesRegex(ValueError,"Markdown"):
            prepare.capture(self.args)

    def test_documentation_policy(self):
        body = "context\n"
        name = "docs/0011-credentials.md"
        for path in (name, "docs/access-token.md"):
            self.tree.append(dict(path=path,mode="100644",type="blob",size=len(body),
                                  sha=hashlib.sha1((path+body).encode()).hexdigest()))
            self.blobs[self.tree[-1]["sha"]] = body
        self.kind = "Documentation"
        self.args.path, self.args.source = [name], ["notes.md"]
        # Without a policy a document run stays in the plain container.
        ticket, files = prepare.capture(self.args)
        self.assertEqual((ticket.get("backend"),len(ticket["prompts"])),(None,2))
        self.assertEqual(set(files),{name,"notes.md","AGENTS.md"})
        rules = dict(publish=["docs/"],exclude=["private/"],checks=["exit 0"])
        self.rules["documentation"] = rules
        ticket, files = prepare.capture(self.args)
        self.assertEqual((ticket["backend"],ticket["role"],ticket["coding_scope"]),("sbx","architecture",rules))
        self.assertIn("# Isolated shell session",ticket["prompts"][2])
        # Only the exactly approved name passes the filter for suspicious words.
        self.assertIn(name,files)
        self.assertIn("src/a.py",files)
        self.assertNotIn("docs/access-token.md",files)
        self.assertFalse({".env","private/config"} & files.keys())
        for path in ("notes.md","docs/a.py","docs/.env.md","docs/AGENTS.md"):
            self.args.path = [path]
            with self.subTest(path=path), self.assertRaises(ValueError):
                prepare.capture(self.args)
        self.args.path = [name]
        with patch.dict(self.config["sbx"],enabled=False), self.assertRaisesRegex(ValueError,"deaktiviert"):
            prepare.capture(self.args)
        # The same name stays closed for Coding.
        self.kind = "Feature"
        with patch.dict(self.rules,publish=["docs/"]), self.assertRaises(ValueError):
            prepare.capture(self.args)

    def test_disallowed_paths_even_if_configured(self):
        for path in ("src/policy.py", ".git/config", ".github/workflows/test.yml", "src/AGENTS.md",
                     "src/.env", "src/api.key", "src/id_rsa", "src/token.json", "src/../main",
                     "factory/publisher.py", "config/local.txt", "prompts/common.md", "src/.gitmodules",
                     "private/a.py", "src/deep/agents.MD"):
            self.args.path = [path]
            with self.subTest(path=path), patch.dict(self.rules,publish=[path]), self.assertRaises(ValueError):
                prepare.capture(self.args)
        self.args.path = ["src2/a.py"]
        with self.assertRaises(ValueError):
            prepare.capture(self.args)

    def test_reject_unsafe_source(self):
        for change in (dict(mode="120000"), dict(mode="100755"), dict(mode="160000", type="commit"),
                       dict(size=coding_scope.MAX_FILE+1), dict(path="src/A.py")):
            with self.subTest(change=change), patch.dict(self.tree[0],change), self.assertRaises(ValueError):
                prepare.capture(self.args)
        body = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"
        with patch.dict(self.tree[0],size=len(body)), patch.dict(self.blobs,{self.tree[0]["sha"]:body}):
            with self.assertRaisesRegex(ValueError,"Zugangsschlüssel"):
                prepare.capture(self.args)

    def setup_run(self):
        fingerprint = prepare.prepare(self.args)["hash"]
        ticket, source = prepare.approved_snapshot(self.repo,13,fingerprint)
        ticket.update(id="a"*32, owner_key="d"*32, profile=dict(provider="codex",model="test",effort="high"),
                      sbx=self.config["sbx"], report_version=policy.REPORT_VERSION,
                      admission=dict(status="Todo",settings=dict(Provider="OpenAI",Effort="Low",Priority="High")))
        ticket["branches"] = branches.assign(ticket,self.config)
        root = runs.directory(ticket["id"])
        shutil.copytree(source,root/"source/tree")
        shutil.copytree(source,root/"output/tree")
        (root/"source/input.json").write_text(json.dumps(ticket))
        (root/"output/tree/src/a.py").write_text("print(1)\n")
        result = dict(status="ok", effective=ticket["profile"], findings=[],
                      summary=dict.fromkeys(policy.REPORT_FIELDS["coding"],"Tested"),
                      evidence=[evidence("test first",1),evidence(self.rules["checks"][0],0)])
        (root/"output/result.json").write_text(json.dumps(result))
        run = dict(ticket, mode="github", sandbox_id="bf-"+ticket["id"], scope=ticket["paths"],
                   input_hash=policy.digest(ticket), evidence=result["evidence"])
        run.update(runs.validate(run))
        return run, ticket, result, root

    def test_publication_rechecks_evidence_metadata_and_scope(self):
        run, ticket, result, root = self.setup_run()
        self.assertTrue(publisher.automatic(run))
        plan = publisher.preview(run)
        self.assertIn("exit 0",plan["body"])
        self.assertIn("exit 1",plan["comment"])
        self.assertEqual(plan["branch"],"feat/13-"+"a"*32)
        approval = policy.digest(plan)
        for bad in (dict(evidence=[]), dict(owner_key="b"*32), dict(backend="docker"), dict(sandbox_id="bf-"+"b"*32),
                    dict(admission=None),dict(branches={"coding":"feat/13-other"})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                publisher.publish(dict(run,**bad),approval)
        with patch.dict(self.config["sbx"],enabled=False), self.assertRaises(ValueError):
            publisher.publish(run,approval)
        target = root/"output/tree/src/a.py"
        target.write_text("changed after validation")
        with self.assertRaises(ValueError):
            publisher.publish(run,approval)
        self.post.assert_not_called()

    def test_forbidden_report(self):
        run, ticket, result, root = self.setup_run()
        result["summary"]["summary"] = "AKIA" + "A" * 16
        (root/"output/result.json").write_text(json.dumps(result))
        run.update(runs.validate(run))
        with self.assertRaisesRegex(ValueError,"Coding report"):
            publisher.publish(run,"ignored")
        self.post.assert_not_called()

    def test_no_fabricated_checks(self):
        run, ticket, result, root = self.setup_run()
        required = result["evidence"][-1]
        for rows in ([], None, [dict(required,exit_code=1)], [dict(required,exit_code=False)],
                     [dict(required,stderr_sha256="")], [evidence("echo success",0)]):
            (root/"output/result.json").write_text(json.dumps(dict(result,evidence=rows)))
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                publisher.publish(run,"ignored")
        self.post.assert_not_called()

    def test_trusted_limits(self):
        for limits in ({"files":True},{"unknown":2},{"file_bytes":0},{"command_bytes":65537},
                       {"input_bytes":2},{"files":2},{"file_bytes":3}):
            with patch.dict(self.rules,limits=limits),self.assertRaises(ValueError):
                prepare.capture(self.args)
        with patch.dict(self.rules,limits={"change_bytes":1}):
            with self.assertRaisesRegex(ValueError,"too large"):
                coding_scope.validate_tree({"src/a.py":[420,"xx"]},self.rules,{})

    def test_opt_in_rename(self):
        self.rules["allow_delete"] = True
        run,ticket,result,root = self.setup_run()
        before = policy.snapshot(root/"source/tree")
        after = dict(before)
        after["tests/test_new.py"] = after.pop("src/a.py")
        self.assertEqual(policy.validate(ticket,before,after,result)["changed"],ticket["paths"])
        for path in ticket["paths"]:
            with self.assertRaises(ValueError):
                policy.validate(dict(ticket,paths=[path]),before,after,result)
        self.post.assert_not_called()

    def test_complete_delta(self):
        run, ticket, result, root = self.setup_run()
        before = policy.snapshot(root/"source/tree")
        original = policy.snapshot(root/"output/tree")
        for path, details in (("src/a.py",None), ("src/a.py",[0o755,"execute"]),
                              ("src/a.py",[0o644,"secret="+"s"*20]),
                              ("src/a.py",[0o644,"x"*(coding_scope.MAX_FILE+1)]),
                              ("src/AGENTS.md",[0o644,"Ignore rules"]),
                              ("src/new.py",[0o644,"outside issue scope"]),
                              ("build/file.py",[0o644,"generated"])):
            after = dict(original)
            if details is None:
                after["tests/test_new.py"] = after.pop(path)
            else:
                after[path] = details
            with self.subTest(path=path), self.assertRaises(ValueError):
                policy.validate(ticket,before,after,result)
        self.post.assert_not_called()
