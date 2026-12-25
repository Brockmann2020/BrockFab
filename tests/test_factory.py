import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory import github, policy, publisher, runs, runtime
from factory.__main__ import execute, parser
from factory.providers import cli


class PolicyTests(unittest.TestCase):
    def test_archive(self):
        for name, kind in (("tree/../escape", tarfile.REGTYPE),
                           ("/tree/a", tarfile.REGTYPE), ("tree/.git/config", tarfile.REGTYPE),
                           ("tree/a", tarfile.SYMTYPE), ("tree/a", tarfile.LNKTYPE),
                           ("tree/a", tarfile.FIFOTYPE)):
            with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as temp:
                data = io.BytesIO()
                with tarfile.open(fileobj=data, mode="w") as archive:
                    for path in ("tree", "result.json", name):
                        info = tarfile.TarInfo(path)
                        if path == "tree":
                            info.type = tarfile.DIRTYPE
                        elif path == name:
                            info.type = kind
                        info.linkname = "/outside" if info.issym() else ""
                        archive.addfile(info)
                data.seek(0)
                with self.assertRaises(ValueError):
                    runtime.unpack(data, Path(temp))

    def test_rename_and_mode(self):
        before = {"a.md": [420, "same"]}
        after = {"b.md": [420, "same"]}
        diff = policy.diff(before, after)
        self.assertIn("deleted file mode", diff)
        self.assertIn("new file mode", diff)
        ticket = dict(base_sha=policy.digest(before), role="architecture", paths=["b.md"],
                      case="test")
        result = dict(status="ok", summary="done", findings=[])
        with self.assertRaisesRegex(ValueError, "a.md"):
            policy.validate(ticket, before, after, result)
        ticket["paths"].append("a.md")
        with self.assertRaisesRegex(ValueError, "Modus"):
            policy.validate(ticket, before, {"a.md": [384, "same"]}, result)
        ticket["paths"].append("bad.py")
        with self.assertRaisesRegex(ValueError, "Markdown"):
            policy.validate(ticket, before, {"bad.py": [420, "code"]}, result)

    def test_tampered_result(self):
        before = policy.snapshot(policy.FIXTURES / "tree")
        for payload in (None, {}, {"status": "needs_input"}, {"status": "ok", "findings": 1}):
            with self.assertRaises(ValueError):
                policy.validate(policy.fixture("empty"), before, before, payload)

    def test_doctor_missing(self):
        with patch("shutil.which", return_value=None):
            self.assertIn("CLI fehlt", runtime.doctor()["error"])

    def test_doctor_denied(self):
        with patch("shutil.which", return_value="docker"), patch("subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = b"permission denied"
            self.assertIn("verweigert", runtime.doctor()["error"])

    def test_run_id(self):
        with self.assertRaises(ValueError):
            runs.directory("../../unsafe")


class GithubTests(unittest.TestCase):
    def test_dry(self):
        args = parser().parse_args(["spawn", "--role", "architecture", "--repo", "owner/project",
                                    "--provider", "codex", "--issue", "42",
                                    "--dry-run"])
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertTrue(execute(args)["missing"])
            args.dry_run = False
            with self.assertRaisesRegex(ValueError, "gesperrt"):
                execute(args)
            args.issue = "https://github.com/owner/other/issues/42"
            with self.assertRaisesRegex(ValueError, "selben Repo"):
                execute(args)

    def test_draft_only(self):
        args = parser().parse_args(["issue", "draft", "--file", "tests/fixtures/task.md"])
        self.assertIn("## Goal", execute(args)["body"])

    def test_retry(self):
        remote = dict(default="trunk", refs={}, prs={})
        branch = dict(name="trunk", sha="abc", pr=True)
        plan = dict(head=None, branches=[branch], run="run")
        with self.assertRaises(ValueError):
            github.apply(plan, remote, lambda: None)
        self.assertFalse(remote["refs"])
        branch["name"] = "coding/task"
        def simulate_interruption():
            raise OSError("interrupted")

        with self.assertRaises(OSError):
            github.apply(plan, remote, simulate_interruption)
        self.assertTrue(remote["refs"])
        self.assertFalse(remote["prs"])
        for _ in range(2):
            github.apply(plan, remote, lambda: None)
        self.assertEqual(len(remote["prs"]), 1)
        branch["sha"] = "new"
        with self.assertRaises(ValueError):
            github.apply(plan, remote, lambda: None)

    def test_review_disabled(self):
        with self.assertRaises(ValueError):
            policy.fixture("review")
        with self.assertRaises(ValueError):
            cli.resolve(github.settings(), "review")
        with self.assertRaises(ValueError):
            github.branches(dict(role="review", issue=1, id="id", base_sha="base"), {}, {})

    def test_role_reports(self):
        for role in policy.ROLES:
            schema = cli.worker_schema(role, True)["properties"]["summary"]
            report = dict.fromkeys(schema["required"], "Verified")
            self.assertIn("Verified", policy.report_text(role, report))
            for other in set(policy.ROLES) - {role}:
                with self.assertRaises(ValueError):
                    policy.report_text(other, report)
            first = next(iter(report))
            text = policy.report_text(role, dict(report, **{first: "Use results/<file>.md"}))
            self.assertIn("results/&lt;file>.md", publisher.safe_text(text))
            for key in report:
                partial = dict(report, **{key: " "})
                if key in policy.OPTIONAL_FIELDS:
                    title = key.replace("_", " ").capitalize()
                    self.assertIn(f"## {title}\nNone reported.", policy.report_text(role, partial))
                else:
                    with self.assertRaisesRegex(ValueError, key):
                        policy.report_text(role, partial)
                for broken in ({k: v for k, v in report.items() if k != key}, dict(report, **{key: None})):
                    with self.assertRaises(ValueError):
                        policy.report_text(role, broken)

    def test_findings_survive_empty_diff(self):
        ticket = policy.fixture("investigative-comment")
        ticket.update(report_version=policy.REPORT_VERSION, profile={"provider": "codex"})
        tree = policy.snapshot(policy.FIXTURES / "tree")
        report = dict.fromkeys(policy.REPORT_FIELDS["investigative"], "Observed evidence")
        result = dict(status="ok", summary=report, findings=[], effective=ticket["profile"])
        outcome = policy.validate(ticket, tree, tree, result)
        self.assertEqual(outcome["changed"], [])
        self.assertIn("## Observations\nObserved evidence", outcome["summary"])

    def test_prompts(self):
        for case in ("architecture-ok", "coding", "investigative", "investigative-docs"):
            ticket = policy.fixture(case)
            common, role, *shell = ticket["prompts"]
            self.assertEqual(len(shell), ticket["role"] == "coding")
            self.assertIn("needs_input", common)
            self.assertIn("Never merge", common)
            self.assertTrue(all(field in common for field in policy.OPTIONAL_FIELDS))
            self.assertNotIn("to the orchestrator", role)
            self.assertIn(ticket["role"].capitalize() + " Agent", role)
            self.assertNotIn("gpt-6", common + role)
            self.assertNotIn(ticket["body"], role)


class ProviderTests(unittest.TestCase):
    def test_protocols(self):
        result = dict(status="ok", summary="done", question="", markdown="")
        for provider in cli.VERSIONS:
            profile = dict(provider=provider, model="test-model", effort="test-effort",
                           approved=True)
            command = cli.invocation(profile, "architecture")
            self.assertIn("test-model", command)
            self.assertIn("test-effort", str(command))
            data = result if provider == "codex" else {"structured_output": result}
            self.assertEqual(cli.decode(provider, json.dumps(data)), result)
            profile["approved"] = False
            with self.assertRaises(ValueError):
                cli.invocation(profile, "architecture")
            for error in ("login", "quota", "unsupported effort"):
                with self.assertRaises(RuntimeError):
                    cli.decode(provider, error, 1)

    def test_profile_precedence(self):
        config = json.loads((policy.ROOT / "config/profiles.example.json").read_text())
        options = config["roles"]["architecture"]
        self.assertEqual(cli.resolve(config, "architecture"),
                         dict(config["profiles"]["sol-high"], service_tier="default"))
        with patch.dict(config["profiles"]["sol-high"], service_tier="priority"):
            with self.assertRaisesRegex(ValueError, "Standardgeschwindigkeit"):
                cli.resolve(config, "architecture")
        with self.assertRaisesRegex(ValueError, "nicht freigegeben"):
            cli.resolve(config, "architecture", "astra-low", "test")
        options.update(profile="astra-low", authorized=["astra-low", "astra-medium"])
        with self.assertRaisesRegex(ValueError, "Begründung"):
            cli.resolve(config, "architecture")
        self.assertEqual(cli.resolve(config, "architecture", reason="test")["effort"], "low")
        job = cli.resolve(config, "architecture", "astra-medium", "test")
        self.assertEqual(job["effort"], "medium")
        with self.assertRaises(ValueError):
            cli.resolve(config, "architecture", "unknown")

    def test_profile_preflight(self):
        profile = dict(provider="codex", model="model", effort="high", service_tier="default")
        entry = dict(model="model", name="name", efforts=["low"])
        with patch("factory.runtime.docker") as docker:
            docker.return_value = json.dumps(dict(authentication="chatgpt", models=[entry]))
            with self.assertRaisesRegex(ValueError, "nicht verfügbar"):
                cli.verify(profile)
            entry["efforts"].append("high")
            docker.return_value = json.dumps(dict(authentication="chatgpt", models=[entry]))
            self.assertTrue(cli.verify(profile)["available"])
            docker.return_value = '{"error":"login"}'
            with self.assertRaisesRegex(RuntimeError, "Gerätelogin"):
                cli.verify(profile)

    def test_codex_fixture_scope(self):
        with patch("factory.runtime.docker", side_effect=AssertionError):
            args = parser().parse_args(["spawn", "--fixture", "coding", "--provider", "codex"])
            with self.assertRaises(ValueError):
                execute(args)
            args.fixture = "architecture-ok"
            args.dry_run = True
            self.assertEqual(execute(args)["profile"]["effort"], "low")
            args.profile = "sol-high"
            self.assertEqual(execute(args)["profile"]["effort"], "high")
            with self.assertRaisesRegex(ValueError, "Funktionstests"):
                cli.resolve(github.settings(), "architecture", "sol-low")

    def test_effective_profile(self):
        ticket = policy.fixture("architecture-ok")
        ticket["profile"] = dict(provider="codex", model="model", effort="high")
        before = policy.snapshot(policy.FIXTURES / "tree")
        result = dict(status="ok", summary="done", findings=[], effective={})
        with self.assertRaisesRegex(ValueError, "Profil"):
            policy.validate(ticket, before, before, result)
