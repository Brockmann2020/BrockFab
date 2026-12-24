import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from factory import policy, runtime
from factory.providers import cli


def offline_codex(mismatch="", *options):
    script = """printf '#!/bin/sh\\nexec node /input/stub.cjs\\n' > /tmp/codex
chmod +x /tmp/codex
export PATH=/tmp:/usr/local/bin:/usr/bin:/bin
exec node /opt/codex.mjs 10"""
    return runtime.docker("create", *options, "--pull=never", "--network=none",
                          "--cap-drop=ALL", "--security-opt=no-new-privileges",
                          "--env", "MISMATCH=" + mismatch, "--entrypoint=sh",
                          runtime.ARCHITECTURE, "-ec", script)


@unittest.skipUnless(os.getenv("FACTORY_DOCKER_TESTS") == "1", "set FACTORY_DOCKER_TESTS=1")
class DockerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = dict(os.environ, XDG_STATE_HOME=self.temp.name)
        self.ids = []
        self.addCleanup(self.stop_remaining)

    def stop_remaining(self):
        for run_id in self.ids:
            self.cli("stop", run_id)

    def cli(self, *args, error=False):
        result = subprocess.run([sys.executable, "-m", "factory", *args],
                                capture_output=True, text=True, env=self.env, timeout=40)
        if error:
            self.assertNotEqual(result.returncode, 0)
            return json.loads(result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def start(self, case, seconds="20"):
        run = self.cli("spawn", "--fixture", case, "--provider", "fake", "--timeout", seconds)
        self.ids.append(run["id"])
        return run

    def finish(self, case, state, seconds="20"):
        run = self.start(case, seconds)
        for _ in range(60):
            result = self.cli("status", run["id"])
            if result["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(result["state"], state, result)
        self.assertTrue(result["removed"])
        self.assertEqual(self.cli("status", run["id"]), result)
        return result

    def test_restart_and_approval(self):
        run = self.finish("architecture-ok", "succeeded")
        rid = run["id"]
        self.assertEqual(run["changed"], ["docs/adr/0001-example.md"])
        self.assertIn("Status: Draft", self.cli("diff", rid, "--json")["diff"])
        self.assertIn("finished", self.cli("logs", rid, "--json")["logs"])
        self.cli("publish", rid, error=True)
        args = ["publish", rid, "--simulate"]
        approval = self.cli(*args)["approval"]
        self.cli(*args, "--approve", "invalid", error=True)
        published = self.cli(*args, "--approve", approval)
        self.assertEqual(len(published["prs"]), 1)
        self.assertEqual(published, self.cli(*args, "--approve", approval))
        path = Path(run["artifacts"]) / "output/tree" / run["changed"][0]
        path.write_text(path.read_text() + "unapproved")
        self.cli(*args, "--approve", approval, error=True)

    def test_parallel_stop(self):
        first = self.start("long")
        state = runtime.inspect(first["container"], first["id"])
        self.assertTrue(state["Running"])
        info = json.loads(runtime.docker("inspect", first["container"]))[0]
        self.assertEqual(info["Config"]["User"], "10001:10001")
        self.assertFalse(info["Mounts"])
        host = info["HostConfig"]
        self.assertEqual(host["NetworkMode"], "none")
        self.assertEqual(host["Memory"], 2 * 1024**3)
        self.assertEqual(host["NanoCpus"], 2_000_000_000)
        self.assertEqual(host["PidsLimit"], 256)
        self.assertIn("ALL", host["CapDrop"])
        self.assertIn("no-new-privileges", host["SecurityOpt"])
        self.cli("spawn", "--fixture", "long", "--provider", "fake", error=True)
        self.cli("spawn", "--fixture", "architecture-ok", "--provider", "fake", error=True)
        second = self.start("long-other")
        self.assertNotEqual(first["container"], second["container"])
        self.assertEqual(len(self.cli("list")), 2)
        self.cli("spawn", "--fixture", "coding", "--provider", "fake", error=True)
        self.assertEqual(self.cli("stop", first["id"])["state"], "cancelled")
        self.assertEqual(self.cli("status", second["id"])["state"], "running")
        self.assertEqual(self.cli("stop", second["id"])["state"], "cancelled")

    def test_purge(self):
        run = self.finish("empty", "succeeded")
        self.cli("purge", run["id"])
        self.ids.remove(run["id"])
        self.assertFalse(Path(run["artifacts"]).exists())
        self.assertEqual(self.cli("list"), [])

    def test_vanished(self):
        run = self.start("long")
        runtime.stop(run["container"])
        runtime.remove(run["container"])
        self.assertEqual(self.cli("status", run["id"])["state"], "failed")

    def test_failures(self):
        for case in ("crash", "forbidden-code", "forbidden-path"):
            with self.subTest(case=case):
                run = self.finish(case, "failed")
                self.cli("diff", run["id"], error=True)
        self.finish("long", "timed_out", "1")
        self.assertIn("question", self.finish("missing-scope", "needs_input"))
        self.assertEqual(self.finish("empty", "succeeded")["changed"], [])

    def test_investigation_no_pr(self):
        for case, count in (("investigative-comment", 0), ("investigative-experiment", 1)):
            run = self.finish(case, "succeeded")
            args = ["publish", run["id"], "--simulate"]
            plan = self.cli(*args)
            remote = self.cli(*args, "--approve", plan["approval"])
            self.assertEqual(len(remote["refs"]), count)
            self.assertEqual(len(remote["comments"]), 1)
            self.assertFalse(remote["prs"])
            self.assertEqual(self.cli(*args, "--approve", plan["approval"]), remote)

    def test_other_roles(self):
        for role in ("coding", "investigative-docs", "investigative"):
            with self.subTest(role=role):
                run = self.finish(role, "succeeded")
                args = ["publish", run["id"], "--simulate"]
                preview = self.cli(*args)
                remote = self.cli(*args, "--approve", preview["approval"])
                self.assertEqual(len(remote["prs"]), 1)
                if role == "investigative-docs":
                    self.assertEqual(len(remote["refs"]), 1)
                    self.assertTrue(next(iter(remote["refs"])).startswith("spike/result/"))
                if role == "investigative":
                    first, second = preview["plan"]["branches"]
                    self.assertEqual(first["base"], second["base"])
                    self.assertIn(first["name"], second["diff"])
                    self.assertIn(first["sha"], second["diff"])
                    self.assertNotIn("b/experiment.py", second["diff"])
                    self.assertIn(second["name"], remote["prs"])

    @unittest.skipUnless(os.getenv("FACTORY_CODEX_TESTS") == "1", "requires architecture image")
    def test_codex_protocol_offline(self):
        source = Path(self.temp.name) / "source"
        shutil.copytree(policy.FIXTURES / "tree", source / "tree")
        shutil.copyfile(policy.FIXTURES / "codex-stub.cjs", source / "stub.cjs")
        ticket = policy.fixture("architecture-ok")
        ticket["report_version"] = policy.REPORT_VERSION
        ticket["profile"] = dict(provider="codex", model="gpt-6.2-sol", effort="high", service_tier="default")
        (source / "input.json").write_text(json.dumps(ticket))
        (source / "schema.json").write_text(json.dumps(cli.worker_schema("architecture", False)))
        for mismatch, code in (("effort", "12"), ("speed", "18"), ("", "0")):
            cid = offline_codex(mismatch)
            self.addCleanup(runtime.remove, cid)
            runtime.start(cid, source)
            self.assertEqual(runtime.docker("wait", cid), code)
            if code == "0":
                output = Path(self.temp.name) / "output"
                output.mkdir()
                runtime.collect(cid, output)
                result = json.loads((output / "result.json").read_text())
                validated = policy.validate(ticket, policy.snapshot(source / "tree"),
                                            policy.snapshot(output / "tree"), result)
                self.assertEqual(validated["changed"], [policy.ADR])
