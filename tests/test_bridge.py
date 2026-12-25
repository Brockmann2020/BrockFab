"""Offline-only checks of the isolated provider protocol."""
import asyncio
import io
import json
import os
import subprocess
import tarfile
import unittest
from unittest.mock import patch

from factory import policy, relay, runtime
from factory.providers import cli


class BridgeTests(unittest.TestCase):
    def test_schema(self):
        schema = cli.coding_schema()
        self.assertEqual(set(schema["required"]), {"status", "question", "script", "summary"})
        self.assertEqual(schema["properties"]["summary"]["required"], list(policy.REPORT_FIELDS["coding"]))
        self.assertNotIn("command", cli.EDIT_SCHEMA["properties"]["status"]["enum"])


@unittest.skipUnless(os.getenv("FACTORY_DOCKER_TESTS") == os.getenv("FACTORY_CODEX_TESTS") == "1",
                     "set FACTORY_DOCKER_TESTS=1 FACTORY_CODEX_TESTS=1")
class BridgeContainerTests(unittest.TestCase):
    def bridge(self, mode, check=False, replies=1):
        cid = runtime.docker(
            "create", "-i", "--network=none", "--pull=never", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--tmpfs=/tmp:rw,noexec,nosuid,size=32m",
            "--user=1000:1000", "--entrypoint=sh", "-e", "GH_TOKEN=synthetic",
            "-e", "OPENAI_API_KEY=synthetic", "-e", "NO_PROXY=*", runtime.ARCHITECTURE, "-c",
            'PATH=/input:$PATH exec node /input/codex.mjs 12 coding')
        self.addCleanup(runtime.docker, "rm", "-f", cid)
        files = {
            "mode": mode.encode(),
            "codex": b'#!/bin/sh\nexec node /input/peer.cjs "$@"\n',
            "peer.cjs": (policy.FIXTURES / "bridge-peer.cjs").read_bytes(),
            "codex.mjs": (policy.ROOT / "docker/codex.mjs").read_bytes(),
            "task.mjs": (policy.ROOT / "docker/task.mjs").read_bytes(),
            "references.mjs": (policy.ROOT / "docker/references.mjs").read_bytes()
        }
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.mode = 0o755 if name == "codex" else 0o644
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        runtime.docker("cp", "-", cid + ":/input/", data=buffer.getvalue())
        profile = dict(provider="codex", model="gpt-6.2-sol", effort="high", service_tier="default")
        ticket = dict(policy.fixture("coding"), profile=profile, private="DO_NOT_FORWARD")
        reply = dict(exit_code=3, stdout="mock", stderr="", extra="DO_NOT_FORWARD")
        frames = [dict(ticket=ticket, rules={"AGENTS.md":"offline"}, files=["example.py"],
                       checks=["exit 7"], schema=cli.coding_schema())] + [reply]*replies
        if check:
            frames.insert(0, {"check":True})
        data = "".join(json.dumps(frame)+"\n" for frame in frames)
        result = subprocess.run(["docker","start","-ai",cid],input=data,capture_output=True,
                                text=True,timeout=20)
        self.assertNotIn("synthetic",result.stdout)
        return result.returncode, [json.loads(line) for line in result.stdout.splitlines()]

    def test_coding_round_trip(self):
        code, messages = self.bridge("normal",check=True)
        self.assertEqual(code,0)
        catalog,command,report = messages
        self.assertEqual(catalog["authentication"],"chatgpt")
        self.assertEqual(command["script"],"exit 3")
        self.assertEqual(command["status"],"command")
        self.assertEqual(command["effective"],report["effective"])
        self.assertEqual(report["status"],"ok")
        self.assertEqual(report["script"],"")
        policy.report_text("coding",report["summary"])

    def test_correction_after_final_answer(self):
        code, messages = self.bridge("normal",replies=2)
        self.assertEqual((code,[m["status"] for m in messages]),(0,["command","ok","ok"]))

    def test_needs_input(self):
        code, messages = self.bridge("question",replies=0)
        self.assertEqual(code,0)
        self.assertEqual(messages[0]["question"],"Missing tool?")

    def test_reject_unsafe_server(self):
        for mode, expected in (("speed",18),("effort",12),("api",10),("mcp",13),("tool",13),
                               ("extra",16),("oversized",16)):
            with self.subTest(mode=mode):
                self.assertEqual(self.bridge(mode),(expected,[]))


    def test_relay_with_synthetic_endpoint(self):
        for provider, host, denied in (("codex", "chatgpt.com:443", "api.anthropic.com:443"),
                                       ("claude", "api.anthropic.com:443", "platform.claude.com:443")):
            with self.subTest(provider=provider):
                self.check_relay(provider, host, denied)

    def check_relay(self, provider, host, denied):
        cid = runtime.docker("create", "--network=none", "--pull=never", "--cap-drop=ALL",
                             "--security-opt=no-new-privileges", "--user=1000:1000",
                             "--entrypoint=sleep", runtime.ARCHITECTURE, "30")
        self.addCleanup(runtime.docker, "rm", "-f", cid)
        runtime.docker("cp",str(policy.ROOT/"docker/relay.mjs"),cid+":/opt/relay.mjs")
        runtime.docker("start",cid)
        observed = []

        async def connect(destination, client):
            self.assertEqual(client, provider)
            observed.append(destination)
            stream = asyncio.StreamReader()
            class Endpoint:
                def write(self, data):
                    observed.append(data)
                    stream.feed_data(b"synthetic-response")
                async def drain(self):
                    pass
                def close(self):
                    stream.feed_eof()
            return stream, Endpoint()

        probe = r"""
const net = require("node:net");
const assert = require("node:assert/strict");
setTimeout(() => process.exit(1), 5000).unref();
function check(dest, expected) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(19090, "127.0.0.1", () => {
      socket.write("CONNECT " + dest + " HTTP/1.1\r\nHost: " + dest + "\r\n\r\n");
    });
    socket.on("error", reject);
    socket.once("data", head => {
      assert.match(head.toString(), expected);
      if (dest !== "ALLOWED") { socket.destroy(); return resolve(); }
      socket.once("data", reply => {
        assert.equal(reply.toString(), "synthetic-response");
        socket.destroy();
        resolve();
      });
      socket.write("synthetic-request");
    });
  });
}
(async () => {
  await check("github.com:443", /403/);
  await check("127.0.0.1:443", /403/);
  await check("DENIED", /403/);
  await check("ALLOWED", /200/);
  console.log("ok");
})();
""".replace("ALLOWED", host).replace("DENIED", denied)
        with patch.object(relay, "connect", connect), relay.tunnel(cid, provider):
            self.assertEqual(runtime.docker("exec",cid,"node","-e",probe),"ok")
        self.assertEqual(observed,[host,b"synthetic-request"])
