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
        self.calls = []
        self.issue = dict(state="open", title="ADR", body="Read this", updated_at="today",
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
            return dict(full_name="owner/project", default_branch="main")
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
            self.assertTrue(name.startswith("architecture/42-"))
            self.assertNotIn(name, self.heads)
            self.heads[name] = self.sha
            raise RuntimeError("interrupted after branch")
        if action == "pulls":
            self.pulls.append(dict(state="open", number=7, body=payload["body"], html_url="https://github.com/owner/project/pull/7",
                                   base=dict(ref="main", sha=self.base, repo=dict(full_name="owner/project")),
                                   head=dict(ref=payload["head"], sha=self.sha, repo=dict(full_name="owner/project"))))
            raise RuntimeError("interrupted after PR")
        self.fail(endpoint)

    def create(self, run_id, timeout, codex, mode):
        self.assertTrue(codex)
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
        self.assertFalse(self.calls)
        with self.assertRaisesRegex(RuntimeError, "after branch"):
            command(*publish)
        with self.assertRaisesRegex(RuntimeError, "after PR"):
            command(*publish)
        links = command(*publish)["links"]
        self.assertEqual(command(*publish)["links"], links)
        self.assertEqual(links[-1], self.pulls[0]["html_url"])
        self.assertEqual(self.calls, ["git/trees", "git/commits", "git/refs", "pulls"])
        self.assertEqual(command("status", rid)["state"], "succeeded")
