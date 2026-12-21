import unittest
from unittest.mock import patch

from factory import branches, lifecycle, policy


class PilotTests(unittest.TestCase):
    def test_automatic_publication(self):
        from factory import publisher
        run = dict(mode="github", role="architecture", repo="test/repo", id="x", state="running", admission={"status":"Todo"})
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

    def test_assignment(self):
        ticket = dict(id="a"*32, role="architecture", category="documentation", repo="test/repo", issue=20)
        rules = {"templates": {"documentation": "docs/{issue}-{run}"}}
        config = {"branches": {"test/repo": rules}}
        name = "docs/20-" + ticket["id"]
        self.assertEqual(branches.assign(ticket, config)["architecture"], name)
        with self.assertRaises(ValueError):
            branches.assign(dict(ticket, default_branch=name), config)
        rules["protected"] = ["docs/*"]
        with self.assertRaises(ValueError):
            branches.assign(ticket, config)
        rules["templates"]["documentation"] = "bad../{issue}-{run}"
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
