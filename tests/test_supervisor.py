"""Offline supervisor, recovery and guest boundary checks."""
import asyncio
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from factory import coding, controller, policy, relay, runs, workspace


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME":tmp}))
        self.enterContext(patch("factory.lifecycle.sync"))
        self.cleanup = self.enterContext(patch("factory.coding.cleanup"))
        self.start = self.enterContext(patch("factory.coding.start"))
        self.validate = self.enterContext(patch("factory.runs.validate", return_value={"state":"ready_for_publish","output_hash":"ok"}))

    def job(self):
        rid = uuid.uuid4().hex
        folder = runs.directory(rid)
        (folder/"source").mkdir(parents=True)
        ticket = dict(id=rid, owner_key=uuid.uuid4().hex, sbx={}, profile={})
        (folder/"source/input.json").write_text(json.dumps(ticket))
        run = dict(**ticket, role="coding", backend="sbx", sandbox_id="bf-"+rid,
                   mode="github", input_hash=policy.digest(ticket))
        runs.save(run, state="running")
        return run, folder

    def test_interrupted_stages_never_relaunch_or_publish(self):
        for stage in ("creating","executing","exporting","collected"):
            run, folder = self.job()
            coding.checkpoint(run,stage)
            (folder/"output").mkdir()
            for _ in range(2):
                state = runs.refresh(run["id"])
                self.assertEqual(state["state"],"failed")
                self.assertEqual(state["stage"],stage)
        self.assertEqual(self.cleanup.call_count,4)
        self.validate.assert_not_called()
        self.start.assert_not_called()

    def test_cancel_during_lock_then_collect_once(self):
        run, folder = self.job()
        with (folder/"supervisor.lock").open("xb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(runs.refresh(run["id"], stop=True)["state"],"stopping")
            self.assertTrue((folder/"cancel").exists())
            self.cleanup.assert_not_called()
        (folder/"completion.json").write_text('{"state":"validating","exit_code":0}')
        for _ in range(2):
            self.assertEqual(runs.refresh(run["id"])["state"],"cancelled")
        self.cleanup.assert_called_once()
        self.validate.assert_not_called()

    def test_hold_until_verified_cleanup(self):
        run, folder = self.job()
        (folder/"completion.json").write_text('{"state":"validating","exit_code":0,"collected_hash":"ok"}')
        self.cleanup.side_effect = [RuntimeError("unconfirmed"),None]
        with self.assertRaisesRegex(RuntimeError, "held"):
            runs.refresh(run["id"])
        self.assertIn(runs.load(run["id"])["state"], runs.ACTIVE)
        self.validate.assert_not_called()
        for _ in range(2):
            self.assertEqual(runs.refresh(run["id"])["state"],"ready_for_publish")
        self.validate.assert_called_once()
        self.start.assert_not_called()

    def test_lost_provider_and_deadline(self):
        for error, expected in ((TimeoutError(), "timed_out"), (runs.Stalled("silent"), "timed_out"), (InterruptedError(), "cancelled"),
                                (controller.ProviderExit(15), "failed")):
            run, folder = self.job()
            with patch("factory.coding.check_admission",side_effect=error):
                coding.supervise(run)
            result = runs.refresh(run["id"])
            self.assertEqual(result["state"],expected)
            if isinstance(error, runs.Stalled):
                self.assertEqual(result["error"],"silent")
        self.validate.assert_not_called()

    def test_silent_provider(self):
        # Answers after one second. Only missing provider data may end the turn.
        script = "import sys,time; sys.stdin.readline(); time.sleep(2.5); print('{}',flush=True)"
        for alive in (True, False):
            with subprocess.Popen([sys.executable,"-I","-c",script], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as proc, patch.object(controller,"SILENCE",0.5):
                start = time.monotonic()
                last = time.monotonic if alive else lambda: start
                if alive:
                    self.assertEqual(controller.exchange(proc,{},"claude",last),{})
                else:
                    with self.assertRaisesRegex(runs.Stalled,"no data"):
                        controller.exchange(proc,{},"claude",last)
                proc.kill()

    def test_wrong_owner(self):
        run, folder = self.job()
        with self.assertRaises(ValueError):
            coding.cancel(dict(run,owner_key="not-the-owner"))
        self.assertFalse((folder/"cancel").exists())


class TransportTests(unittest.TestCase):
    def test_long_output_is_shortened(self):
        self.assertEqual(workspace.shorten(b"abc",3),"abc")
        text = workspace.shorten(b"start"+b"x"*1000+b"end",100)
        self.assertTrue(text.startswith("start") and text.endswith("end") and "[908 bytes omitted" in text,text)

    def test_reject_unsafe_manifest(self):
        row = ["app.py",0o644,"YQ=="]
        for manifest in ([["../app.py",0o644,""]], [["/tmp/x",0o644,""]], [row,row],
                         [["a",0o755,""]], [["a",0o644,"bad!"]], [row]*257,
                         [["large",0o644,"YWFh"*180000]], {"files":[]}, [[1,2]]):
            with tempfile.TemporaryDirectory() as root:
                output = json.dumps(manifest).encode()
                with self.assertRaises((ValueError,FileExistsError)):
                    workspace.quarantine(lambda _,**kw: (0,output,b""),Path(root)/"out")

    def test_provider_mount_and_identity(self):
        from factory import runtime
        run = dict(id="1"*32,owner_key="2"*32,sbx=dict(provider_image="offline"))
        mount = dict(Type="volume", Name=runtime.CODEX_VOLUME, Destination="/home/node", RW=False)
        host = dict(NetworkMode="none",Privileged=False,ReadonlyRootfs=True,CapDrop=["ALL"])
        info = dict(HostConfig=host, Mounts=[mount], Config=dict(User="1000:1000",Labels={}),
                    Name="/bf-provider-"+run["id"], Image="offline")
        controller.validate(info)
        for obj, change in [(mount,dict(RW=True)),(mount,dict(Type="bind")),
                            (host,dict(NetworkMode="bridge")),(host,dict(Privileged=True))]:
            with patch.dict(obj,change), self.assertRaises(ValueError):
                controller.validate(info)
        with patch("factory.runtime.docker",return_value=json.dumps(info)) as docker:
            with self.assertRaisesRegex(RuntimeError,"Foreign"):
                controller.cleanup(run)
            docker.assert_called_once()


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_arbitrary_destinations(self):
        loop = asyncio.get_running_loop()
        with patch.object(loop,"getaddrinfo",return_value=[(0,0,0,"",("127.0.0.1",443))]) as resolve:
            for endpoint in ("github.com:443","chatgpt.com:80","host.docker.internal:443",
                             "auth.openai.com.evil:443","169.254.169.254:80","chatgpt.com:443"):
                with self.assertRaises(ValueError):
                    await relay.connect(endpoint)
            resolve.assert_called_once()
