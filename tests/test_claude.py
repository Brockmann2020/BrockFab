"""Claude Code as second provider. Container tests run the real CLI without network."""
import asyncio
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from factory import controller, policy, relay, runs, runtime, scheduler, workspace
from factory.__main__ import execute, parser
from factory.providers import cli

PROFILE = dict(provider="claude", model="claude-opus-5-5", effort="high", service_tier="default")


def example():
    return json.loads((policy.ROOT / "config/profiles.example.json").read_text())


def issue(provider=None, effort=None, kind="Documentation"):
    return dict(kind=kind, type_id="t", types={kind: "t"}, repo="owner/project",
                settings=dict(Provider=provider, Effort=effort, Priority=None))


class HostTests(unittest.TestCase):
    def approved(self):
        config = example()
        config["scheduler"]["anthropic"]["enabled"] = True
        config["roles"]["architecture"]["authorized"] += ["sonnet-medium", "sonnet-high", "opus-medium", "opus-high"]
        return config

    def test_locked_by_default(self):
        config = example()
        with self.assertRaisesRegex(ValueError, "Provider nicht freigegeben"):
            scheduler.route(issue("Anthropic"), config)
        config["scheduler"].pop("anthropic")
        self.assertEqual(scheduler.route(issue(), config)["provider"], "OpenAI")
        config["scheduler"]["anthropic"] = dict(example()["scheduler"]["anthropic"], enabled=True)
        with self.assertRaisesRegex(ValueError, "Profil für Rolle nicht freigegeben"):
            scheduler.route(issue("Anthropic"), config)

    def test_explicit_routing(self):
        config = self.approved()
        for effort, name, level in ((None, "sonnet", "high"), ("Low", "sonnet", "medium"),
                                    ("Medium", "sonnet", "high"), ("High", "opus", "medium"),
                                    ("Max", "opus", "high")):
            choice = scheduler.route(issue("Anthropic", effort), config)
            self.assertEqual((choice["provider"], choice["effort"]), ("Anthropic", effort or "Medium"))
            self.assertEqual(choice["profile"], dict(PROFILE, model=f"claude-{name}-5-5", effort=level))
        self.assertEqual(scheduler.route(issue(), config)["effort"], "Low")
        self.assertTrue(scheduler.route(issue("Anthropic"), config, ["Anthropic"])["paused"])
        self.assertFalse(scheduler.route(issue("Anthropic"), config, ["OpenAI"])["paused"])
        with self.assertRaises(ValueError):
            scheduler.route(issue("Google"), config)

    def test_no_silent_switch(self):
        choice = scheduler.route(issue(), self.approved(), ["OpenAI"])
        self.assertEqual((choice["provider"], choice["paused"]), ("OpenAI", True))
        self.assertEqual(choice["profile"]["provider"], "codex")

    def test_incomplete_settings_stay_local(self):
        config = self.approved()
        for broken in (dict(enabled=True), dict(enabled=True, effort={"Low": "sonnet-medium"}),
                       dict(enabled=True, default="Medium", effort={"Low": "sonnet-medium"})):
            config["scheduler"]["anthropic"] = broken
            self.assertEqual(scheduler.route(issue(), config)["provider"], "OpenAI")
            with self.assertRaisesRegex(ValueError, "Effort-Zuordnung fehlt für Anthropic"):
                scheduler.route(issue("Anthropic"), config)

    def test_only_coding_may_run_for_an_hour(self):
        opts = self.approved()["scheduler"]
        self.assertEqual([scheduler.duration(dict(isolated=i), opts) for i in (True, False)], [3600, 1200])
        self.assertEqual(scheduler.duration(dict(isolated=True), dict(opts, coding_timeout=900)), 900)
        for role, longest in (("coding", 3600), ("architecture", 1200)):
            with self.assertRaisesRegex(ValueError, str(longest)):
                runs.spawn("github", longest + 1, PROFILE, snapshot=(dict(role=role), {}))

    def test_login_lifetime_before_claim(self):
        config = dict(self.approved(), repositories=["owner/project"])
        config["scheduler"]["enabled"] = True
        config["roles"]["coding"]["authorized"] = ["opus-high"]
        config["sbx"]["claude_image"] = "sha256:pinned"
        row = dict(issue("Anthropic", "Max", "Feature"), issue=1, issue_id="1", state="OPEN",
                   status="Todo", dependencies=0, created="1", request="hash")
        config["scheduler"]["scopes"] = {"1": dict(request="hash", repo=row["repo"], paths=["a.py"])}
        entry = dict(model=PROFILE["model"], name="Opus", efforts=["high"])
        needed = config["scheduler"]["coding_timeout"] + cli.LOGIN_MARGIN
        # Remaining seconds, reported error, expected launch.
        cases = ((needed + 60, None, True), (needed - 60, None, False),
                 (None, "Login-Ende", True), ("login", "login-claude", True))
        for remaining, error, launched in cases:
            details = dict(authentication="claude.ai", models=[entry])
            if remaining == "login":
                details = dict(error="login")
            elif remaining:
                details["expires"] = int((time.time() + remaining) * 1000)
            with self.subTest(remaining=remaining), tempfile.TemporaryDirectory() as state, \
                    patch.dict(os.environ, XDG_STATE_HOME=state), patch("factory.coding.require"), \
                    patch("factory.board.preflight", return_value=dict(ready=True, items=[dict(row)])), \
                    patch("factory.runtime.docker", return_value=json.dumps(details)) as docker, \
                    patch("factory.scheduler.launch") as launch:
                db = scheduler.registry()
                self.addCleanup(db.close)
                self.assertEqual(scheduler.tick(config, db), [])
                self.assertEqual(launch.called, launched)
                self.assertEqual(docker.call_args.args[-2:], ("sha256:pinned", "check"))
                if launched:
                    self.assertRegex(str(launch.call_args.args[1].get("error")), error or "^None$")

    def test_coding_requires_matching_client(self):
        config = self.approved()
        config["roles"]["coding"]["authorized"] = ["opus-high"]
        with patch("factory.coding.require") as require:
            scheduler.route(issue("Anthropic", "Max", "Feature"), config)
        require.assert_called_once_with(config, "owner/project", "claude", "coding")

    def test_profile_and_fixture(self):
        config = self.approved()
        with patch("factory.github.settings", return_value=config), \
                patch("factory.runtime.docker", side_effect=AssertionError):
            args = ["spawn", "--fixture", "architecture-ok", "--provider", "claude", "--dry-run"]
            with self.assertRaisesRegex(ValueError, "weicht vom Profil ab"):
                execute(parser().parse_args(args))
            plan = execute(parser().parse_args(args + ["--profile", "opus-high"]))
            self.assertEqual(plan["profile"], PROFILE)
            args[2] = "coding"
            with self.assertRaises(ValueError):
                execute(parser().parse_args(args + ["--profile", "opus-high"]))

    def test_preflight(self):
        entry = dict(model=PROFILE["model"], name="Opus", efforts=["high"])
        with patch("factory.runtime.docker") as docker:
            docker.return_value = json.dumps(dict(authentication="claude.ai", models=[entry]))
            self.assertEqual(cli.verify(PROFILE)["authentication"], "claude.ai")
            command = docker.call_args.args
            self.assertIn(runtime.CLAUDE, command)
            self.assertIn(runtime.CLAUDE_HOME, command)
            self.assertNotIn(runtime.CODEX_VOLUME, str(command))
            with self.assertRaisesRegex(ValueError, "nicht verfügbar"):
                cli.verify(dict(PROFILE, effort="max"))
            docker.return_value = json.dumps(dict(authentication="chatgpt", models=[entry]))
            with self.assertRaisesRegex(RuntimeError, "login-claude"):
                cli.verify(PROFILE)
            docker.return_value = '{"error":"plan"}'
            with self.assertRaisesRegex(RuntimeError, "Claude Pro"):
                cli.verify(PROFILE)

    def test_separate_logins(self):
        with patch("factory.runtime.docker") as docker:
            for provider, own, other in (("claude", runtime.CLAUDE_VOLUME, runtime.CODEX_VOLUME),
                                         ("codex", runtime.CODEX_VOLUME, runtime.CLAUDE_VOLUME)):
                runtime.create("a" * 32, 5, provider)
                self.assertIn(own, str(docker.call_args))
                self.assertNotIn(other, str(docker.call_args))
            runtime.create("a" * 32, 5)
            self.assertNotIn("--mount", docker.call_args.args)
            self.assertIn("--network=none", docker.call_args.args)

    def test_coding_client(self):
        run = dict(profile=PROFILE, sbx=dict(provider_image="codex", claude_image="claude"))
        self.assertEqual(controller.client(run), ("claude", "claude", runtime.CLAUDE_VOLUME))
        mount = dict(Type="volume", Name=runtime.CODEX_VOLUME, Destination="/home/node", RW=False)
        info = dict(HostConfig=dict(NetworkMode="none", Privileged=False, ReadonlyRootfs=True,
                                    CapDrop=["ALL"]), Mounts=[mount], Config=dict(User="1000:1000"))
        with self.assertRaises(ValueError):
            controller.validate(info, runtime.CLAUDE_VOLUME)
        mount["Name"] = runtime.CLAUDE_VOLUME
        controller.validate(info, runtime.CLAUDE_VOLUME)
        with patch("factory.runtime.docker", return_value="unix:///var/run/docker.sock"), \
                patch.dict(os.environ), self.assertRaisesRegex(ValueError, "Pin"):
            os.environ.pop("DOCKER_HOST", None)
            controller.check_host(dict(provider_image="sha256:" + "a" * 64), "claude")
        self.assertIn("Kontingent", str(controller.ProviderExit(15, "claude")))
        self.assertIn("check-profile", str(controller.ProviderExit(19, "claude")))


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_destinations(self):
        for target in ("platform.claude.com:443", "claude.ai:443", "chatgpt.com:443"):
            with self.assertRaisesRegex(ValueError, "denied"):
                await relay.connect(target, "claude")
        with self.assertRaisesRegex(ValueError, "denied"):
            await relay.connect("api.anthropic.com:443")

    async def test_budget(self):
        # Every request resends all earlier command outputs.
        history = sum(range(workspace.MAX_TURNS + 1)) * 65536
        self.assertGreater(relay.BUDGETS["claude"], history * 1.5)

        async def connect(target, provider):
            return asyncio.StreamReader(), Mock(drain=AsyncMock())

        frames = [[0, "listening"], [1, "open", "host"]] + [[1, "data", "YWFhYQ=="]] * 3
        for provider, limit in (("codex", 8), ("claude", 12)):
            reader = asyncio.StreamReader()
            reader.feed_data("".join(json.dumps(f, separators=(",", ":")) + "\n" for f in frames).encode())
            reader.feed_data(b'[1,"close"]\n')
            reader.feed_eof()
            serve = relay.serve(reader, Mock(drain=AsyncMock()), Mock(), provider)
            with patch.object(relay, "connect", connect), \
                    patch.dict(relay.BUDGETS, {"codex": 1, "claude": 1, provider: limit}):
                if provider == "claude":
                    await serve
                else:
                    with self.assertRaisesRegex(ValueError, "Tunnel limit"):
                        await serve


@unittest.skipUnless(os.getenv("FACTORY_DOCKER_TESTS") == os.getenv("FACTORY_CLAUDE_TESTS") == "1",
                     "set FACTORY_DOCKER_TESTS=1 FACTORY_CLAUDE_TESTS=1")
class ContainerTests(unittest.TestCase):
    """The API, the login and the catalog account are synthetic. The CLI is the pinned one."""
    ENTRY = """mkdir -p /home/node/.claude && cp /input/login.json /home/node/.claude/.credentials.json
node /input/api.cjs & sleep 0.5
PATH=/input/bin:$PATH exec node /input/claude.mjs "$@" """
    # The adapter forwards no foreign variables. Only this wrapper redirects the API.
    WRAPPER = """#!/bin/sh
test -z "$ANTHROPIC_API_KEY$ANTHROPIC_AUTH_TOKEN$GH_TOKEN$NO_PROXY" || exit 99
export ANTHROPIC_BASE_URL=http://127.0.0.1:8099 NO_PROXY=127.0.0.1 CLAUDE_CODE_MAX_RETRIES=0
if test -f /input/tls.crt; then
  export HTTPS_PROXY=http://127.0.0.1:8099 SSL_CERT_FILE=/input/tls.crt NODE_EXTRA_CA_CERTS=/input/tls.crt
fi
exec /usr/local/bin/claude "$@"
"""

    def launch(self, args, mode="ok", files=None, frames=(), plan="max", lifetime=36000):
        cid = runtime.docker(
            "create", "-i", "--network=none", "--pull=never", "--cap-drop=ALL", "--memory=2g",
            "--security-opt=no-new-privileges", "--user=1000:1000", "--entrypoint=sh",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=128m", "-e", "ANTHROPIC_API_KEY=synthetic",
            "-e", "GH_TOKEN=synthetic", "-e", "NO_PROXY=*", runtime.CLAUDE, "-c", self.ENTRY, "sh", *args)
        self.addCleanup(runtime.docker, "rm", "-f", cid)
        login = dict(accessToken="synthetic-access", refreshToken="synthetic-refresh",
                     expiresAt=int((time.time() + lifetime) * 1000), subscriptionType=plan,
                     scopes=["user:inference", "user:profile"])
        content = {"mode": mode, "login.json": json.dumps(dict(claudeAiOauth=login)),
                   "bin/claude": self.WRAPPER,
                   "api.cjs": (policy.FIXTURES / "claude-api.cjs").read_text(), **(files or {})}
        for name in ("claude", "task", "references"):
            content[name + ".mjs"] = (policy.ROOT / f"docker/{name}.mjs").read_text()
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name, text in content.items():
                entry = tarfile.TarInfo(name)
                entry.mode = 0o755 if name == "bin/claude" else 0o644
                entry.size = len(text.encode())
                archive.addfile(entry, io.BytesIO(text.encode()))
        runtime.docker("cp", "-", cid + ":/input/", data=buffer.getvalue())
        result = subprocess.run(["docker", "start", "-ai", cid], capture_output=True, text=True,
                                input="".join(json.dumps(f) + "\n" for f in frames), timeout=60)
        self.assertNotIn("synthetic-", result.stdout)
        return cid, result.returncode, result.stdout

    def document(self, mode="ok", profile=PROFILE, **options):
        ticket = dict(policy.fixture("architecture-ok"), profile=profile,
                      report_version=policy.REPORT_VERSION)
        files = {"tree/" + name: value[1] for name, value in
                 policy.snapshot(policy.FIXTURES / "tree").items()}
        files.update({"input.json": json.dumps(ticket),
                      "schema.json": json.dumps(cli.worker_schema("architecture", False))})
        return ticket, *self.launch(["40"], mode, files, **options)

    def coding(self, mode="ok", check=False, replies=1, **options):
        ticket = dict(policy.fixture("coding"), profile=PROFILE, private="DO_NOT_FORWARD")
        reply = dict(exit_code=3, stdout="mock", stderr="", extra="DO_NOT_FORWARD")
        frames = [dict(ticket=ticket, rules={"AGENTS.md": "offline"}, files=["example.py"],
                       checks=["exit 7"], schema=cli.coding_schema())] + [reply] * replies
        if check:
            frames.insert(0, {"check": True})
        _, code, output = self.launch(["40", "coding"], mode, frames=frames, **options)
        return code, [json.loads(line) for line in output.splitlines()]

    def test_catalog(self):
        cases = (dict(plan="pro"), dict(plan="team"), dict(plan=None), dict(files={"login.json": "{}"}))
        with ThreadPoolExecutor(4) as pool:
            valid, *rejected = pool.map(
                lambda case: json.loads(self.launch(["check"], **case)[2]), cases)
        self.assertEqual(valid["authentication"], "claude.ai")
        self.assertGreater(valid["expires"], time.time() * 1000)
        listed = {m["model"]: m["efforts"] for m in valid["models"]}
        for name, entry in example()["profiles"].items():
            if entry["provider"] == "claude":
                self.assertIn(entry["effort"], listed[entry["model"]], name)
        self.assertEqual([r["error"] for r in rejected], ["plan", "plan", "login"])

    @unittest.skipUnless(shutil.which("openssl"), "openssl creates the synthetic certificate")
    def test_renewal_is_stored(self):
        """The token endpoint answers after six seconds, longer than the CLI outlives its stdin."""
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=platform.claude.com", "-addext",
                            "subjectAltName=DNS:platform.claude.com", "-keyout", folder + "/tls.key",
                            "-out", folder + "/tls.crt"], check=True, capture_output=True)
            files = {name: (Path(folder) / name).read_text() for name in ("tls.key", "tls.crt")}
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda left: self.launch(["check"], files=files, lifetime=left),
                                    (-60, 120, 240)))
        for cid, code, output in results:
            self.assertGreater(json.loads(output)["expires"], (time.time() + 3600) * 1000)
            archive = subprocess.run(["docker", "cp", cid + ":/home/node/.claude/.credentials.json", "-"],
                                     capture_output=True, check=True).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as stored:
                login = json.load(stored.extractfile(".credentials.json"))["claudeAiOauth"]
            self.assertEqual((code, login["refreshToken"]), (0, "synthetic-rotated"))

    def test_document(self):
        ticket, cid, code, output = self.document()
        self.assertEqual((code, output), (0, "claude profile verified\nclaude finished\n"))
        with tempfile.TemporaryDirectory() as folder:
            runtime.collect(cid, Path(folder))
            result = json.loads((Path(folder) / "result.json").read_text())
            outcome = policy.validate(ticket, policy.snapshot(policy.FIXTURES / "tree"),
                                      policy.snapshot(Path(folder) / "tree"), result)
        self.assertEqual((outcome["state"], outcome["changed"]), ("succeeded", [policy.ADR]))

    def test_document_rejections(self):
        cases = {"429": 15, "401": 10, "overage": 15, "model": 12, "speed": 18, "tool": 13}
        with ThreadPoolExecutor(3) as pool:
            codes = dict(zip(cases, pool.map(lambda mode: self.document(mode)[2], cases)))
            unknown = pool.submit(self.document, profile=dict(PROFILE, model="claude-unknown"))
            codex = pool.submit(self.document, profile=dict(PROFILE, provider="codex"))
            self.assertEqual((unknown.result()[2], codex.result()[2]), (12, 12))
        self.assertEqual(codes, cases)

    def test_coding(self):
        with ThreadPoolExecutor(3) as pool:
            normal = pool.submit(self.coding, check=True)
            question = pool.submit(self.coding, "question", replies=0)
            corrected = pool.submit(self.coding, replies=2)
            stale = pool.submit(self.coding, lifetime=60)
        code, (catalog, command, report) = normal.result()
        self.assertEqual((code, catalog["authentication"]), (0, "claude.ai"))
        self.assertEqual((command["status"], command["script"]), ("command", "exit 3"))
        self.assertEqual((report["status"], report["script"]), ("ok", ""))
        self.assertEqual(command["effective"], PROFILE)
        self.assertEqual(report["effective"], PROFILE)
        policy.report_text("coding", report["summary"])
        code, messages = question.result()
        self.assertEqual((code, messages[0]["question"]), (0, "Missing tool?"))
        self.assertEqual(stale.result(), (19, []))
        # A rejected final answer continues the same session.
        code, messages = corrected.result()
        self.assertEqual((code, [m["status"] for m in messages]), (0, ["command", "ok", "ok"]))
