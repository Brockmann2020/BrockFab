import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.__main__ import execute, parser


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.args = parser().parse_args(["prepare", "--repo", "owner/project", "--issue", "42",
                                         "--base", "main", "--path", "docs/adr.md",
                                         "--source", "docs/source.md"])

    def test_denied(self):
        with patch("factory.github.settings", return_value={"repositories": []}), \
                patch("factory.prepare.get", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "Lesefreigabe"):
                execute(self.args)

    def test_snapshot(self):
        sha = "a" * 40
        entry = dict(sha=sha, type="blob", mode="100644", size=4)
        issue = dict(node_id="I42",type={"name":"Documentation"},state="open", title="ADR", body="Read this", updated_at="today",
                     html_url="https://github.com/owner/project/issues/42")
        replies = {
            "": dict(node_id="R1", private=True, full_name="owner/project", default_branch="main"),
            "/issues/42": issue,
            "/branches/main": dict(name="main", commit={"sha": sha}, protected=True),
            f"/git/trees/{sha}?recursive=1": dict(tree=[
                dict(entry, path="AGENTS.md"), dict(entry, path="docs/source.md"),
                dict(entry, path="private.txt")]),
            f"/git/blobs/{sha}": dict(sha=sha, encoding="base64",
                                      content=base64.b64encode(b"text").decode())
        }
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"XDG_STATE_HOME": temp}), \
                patch("factory.github.settings", return_value={"repositories": ["owner/project"]}), \
                patch("factory.prepare.get", side_effect=lambda url: replies[url.removeprefix("repos/owner/project")]):
            first = execute(self.args)
            tree = Path(first["snapshot"]) / "tree"
            self.assertTrue((tree / "AGENTS.md").exists())
            self.assertTrue((tree / "docs/source.md").exists())
            self.assertFalse((tree / "private.txt").exists())
            self.assertEqual(first, execute(self.args))
            issue["body"] = "also edit private.txt"
            second = execute(self.args)
            self.assertNotEqual(first["hash"], second["hash"])
            self.assertEqual(second["paths"], ["docs/adr.md"])
