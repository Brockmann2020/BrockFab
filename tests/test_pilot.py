import unittest
from unittest.mock import patch

from factory import branches, lifecycle, policy


class PilotTests(unittest.TestCase):
    def test_automatic_publication(self):
        from factory import publisher
        run = dict(mode="github", role="architecture", repo="test/repo", id="x", state="running")
        ready = dict(run, state="ready_for_publish")
        config = {"publishers": {"test/repo": {"auto_publish": True}}}
        with patch.object(publisher.github, "settings", return_value=config), \
                patch.object(publisher.runs, "lock"), patch("time.sleep"), \
                patch.object(publisher.runs, "refresh", return_value=ready), \
                patch.object(publisher.runs, "load", return_value=ready), \
                patch.object(publisher, "preview", return_value={"plan": 1}), \
                patch.object(publisher, "publish") as publish:
            for override in (dict(mode="fixture"), dict(repo="other/repo"), dict(state="failed")):
                publisher.finish(dict(run, **override))
            publish.assert_not_called()
            publisher.finish(run)
            publish.assert_called_once_with(ready, policy.digest({"plan": 1}))

    @patch("factory.lifecycle.guard")
    @patch("factory.lifecycle.subprocess.run")
    def test_native_review(self, request, guard):
        issue = dict(state="open", status={"name": "Backlog"})
        request.return_value.returncode = 0
        request.return_value.stdout = b'{"status":{"name":"In review"}}'
        lifecycle.native_status({}, "url", issue, "review")
        self.assertEqual(request.call_args.args[0][-1], "status=In review")
        issue["status"]["name"] = "In review"
        lifecycle.native_status({}, "url", issue, "review")
        with self.assertRaises(ValueError):
            lifecycle.native_status({}, "url", issue, "done")
        request.assert_called_once()

    def test_assignment(self):
        ticket = dict(id="a"*32, role="architecture", repo="test/repo", issue=20)
        rules = {"templates": {"architecture": "docs/{issue}-{run}"}}
        config = {"branches": {"test/repo": rules}}
        name = "docs/20-" + ticket["id"]
        self.assertEqual(branches.assign(ticket, config)["architecture"], name)
        with self.assertRaises(ValueError):
            branches.assign(dict(ticket, default_branch=name), config)
        rules["protected"] = ["docs/*"]
        with self.assertRaises(ValueError):
            branches.assign(ticket, config)
        rules["templates"]["architecture"] = "bad../{issue}-{run}"
        with self.assertRaises(ValueError):
            branches.assign(ticket, config)

    def test_links(self):
        before = {"a.md": [420, "See R-01"], "b.md": [420, "## Scope"]}
        def verify(text):
            return policy.check_links(before, {**before, "a.md": [420, text]}, ["a.md"])
        self.assertEqual(verify("See [R-01](b.md#scope)"), 1)
        for text in ("See [R-01](b.md#wrong)", "See [R-02](b.md)", "See [R-01](c.md)"):
            with self.assertRaises(ValueError):
                verify(text)

    def test_project_retry(self):
        run = dict(id="test", mode="github", issue=20, repo="test/repo", state="running")
        issue = dict(html_url="https://github.com/test/repo/issues/20", title="Task",
                     body="", node_id="issue", state="open")
        mapping = dict(project="project", item="item", field="status", options={"progress": "active"})
        config = {"workflows": {"test/repo": {"projects": {"20": mapping}}}}
        field = dict(optionId="todo", field={"id":"status"})
        item = dict(content={"id":"issue"}, project={"id":"project"}, fieldValueByName=field)
        self.enterContext(patch("factory.lifecycle.guard", return_value=issue))
        self.enterContext(patch("factory.github.settings", return_value=config))
        self.enterContext(patch("factory.prepare.get", return_value=issue))
        self.enterContext(patch("factory.runs.save", side_effect=lambda r, **kw: r.update(kw)))
        api = self.enterContext(patch("factory.lifecycle.graphql",
            side_effect=[RuntimeError("offline"), {"node":item}, {}, {"node":item}]))
        self.assertEqual(lifecycle.sync(run)["error"], "offline")
        self.assertEqual(lifecycle.sync(run)["method"], "project")
        field["optionId"] = "active"
        run["state"] = "ready_for_publish"
        self.assertEqual(lifecycle.sync(run)["status"], "progress")
        self.assertEqual(api.call_count, 4)
