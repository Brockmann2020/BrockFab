"""Offline sbx CLI contract tests, plus a separate opt-in real local VM test."""
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from factory import github, runs, sbx


class RunDirectory(unittest.TestCase):
    def setUp(self):
        if getattr(self,"real",False):
            root = tempfile.mkdtemp(prefix="bf-sbx-evidence-")
            print("Local VM evidence",root)
        else:
            root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME":root}))
        rid = uuid.uuid4().hex
        runs.directory(rid).mkdir(parents=True)
        self.job = dict(id=rid, sandbox_id="bf-"+rid, timeout=300,
                        sbx=dict(enabled=True, template="shell@sha256:"+"a"*64,
                                 version=sbx.VERSION, isolation_verified=True))


class AdapterTests(RunDirectory):
    def setUp(self):
        super().setUp()
        self.daemon = {"uid":1000, "socket":"/run/user/1000/test.sock"}
        self.enterContext(patch.object(sbx, "_daemon", return_value=self.daemon))
        self.enterContext(patch.object(sbx, "_kvm"))
        self.enterContext(patch.object(sbx, "_virtualization", return_value=True))
        self.enterContext(patch.object(sbx.shutil, "which", return_value="/usr/bin/sbx"))
        self.enterContext(patch.object(sbx, "_cli", side_effect=self.cli))
        self.name = self.job["sandbox_id"]
        self.remote = None
        self.commands = []
        self.network = False
        self.credentials = False

    def cli(self, *args, **kwargs):
        self.commands.append(args)
        verb = args[0]
        if verb == "version":
            return json.dumps({"version":sbx.VERSION}).encode()
        if verb == "template":
            return json.dumps([{"digest":"sha256:"+"a"*64}]).encode()
        if verb == "settings":
            return b'[{"name":"skills.defaultMode","value":"off"}]'
        if verb == "secret":
            return b"synthetic-token" if self.credentials else b""
        if verb == "policy":
            if args[1] == "ls":
                return b""
            return json.dumps({"allowed":self.network}).encode()
        if verb == "ls":
            return self.name.encode() if self.remote else b""
        if verb == "create":
            self.assertIsNone(self.remote)
            self.remote = dict(name=self.name, id="unique-vm", workspace=None, mounts=[],
                               agent="shell", state="running", cpus=2, memory="2048m",
                               image_digest="sha256:"+"a"*64, kits=[sbx.SHELL_KIT], mcp_mode="static",
                               mcp_servers=[], host_mounts=[], runtime_mounts=[], working_dir="")
        elif verb == "inspect":
            self.assertEqual(args[1], self.name)
            return json.dumps(self.remote).encode()
        elif verb == "exec":
            if "/usr/bin/stat" in args:
                return b"65536 4096 16000"
            if args[-1] == sbx.PROBE:
                return 0, b"isolated\n", b""
            if kwargs.get("raw"):
                return 0, kwargs["data"], b""
        elif verb == "stop":
            self.remote["state"] = "stopped"
        elif verb == "rm":
            self.remote = None
        else:
            self.fail(f"unexpected {verb}")
        return b""

    def test_creation(self):
        sbx.create(self.job)
        create = next(c for c in self.commands if c[0] == "create")
        self.assertNotIn("--mount",create)
        self.assertNotIn("--cloud",create)
        self.assertEqual(create[-1],sbx.SHELL_KIT)
        for key,value in (("--cpus","2"),("--memory","2048m"),("--skills","off"),
                          ("--static-mcp","none"),("--pull","never")):
            self.assertEqual(create[create.index(key)+1],value)
        payload = b"\x00hello\xff"
        self.assertEqual(sbx.execute(self.job,"cat",data=payload),(0,payload,b""))
        cmd = self.commands[-2]
        self.assertIn("--unshare-all",cmd)
        self.assertIn("--disable-userns",cmd)
        self.assertEqual(cmd[-1],"cat")
        self.assertEqual(sbx.inspect(self.job)["stage"],"ready")

    def test_kvm_and_service(self):
        for method in ("_kvm","_daemon"):
            with patch.object(sbx,method,side_effect=PermissionError("unavailable")):
                self.assertFalse(sbx.doctor(self.job)["ready"])
        for key, invalid in (("cpus",0),("memory_mib",-1),("enabled",1),("template","test:latest"),
                             ("version","other"),("isolation_verified",False)):
            with patch.dict(self.job["sbx"],{key:invalid}):
                self.assertFalse(sbx.doctor(self.job)["ready"])

    def test_missing_local_template(self):
        self.job["sbx"]["template"] = "shell@sha256:"+"b"*64
        with self.assertRaisesRegex(RuntimeError, "image store"):
            sbx.create(self.job)
        self.assertFalse(any(c[0]=="create" for c in self.commands))

    def test_inherited_access_rejected_before_create(self):
        for key in ("credentials","network"):
            with patch.object(self,key,True), self.assertRaises(RuntimeError):
                sbx.create(self.job)
        self.assertFalse(any(c[0]=="create" for c in self.commands))

    def test_recheck_before_exec(self):
        sbx.create(self.job)
        for key in ("mounts","ports","workspace","kits","secrets","mcp","cloud","host_mounts","runtime_mounts","mcp_servers","image_digest"):
            with patch.dict(self.remote,{key:["unsafe"]}), self.assertRaises(RuntimeError):
                sbx.execute(self.job,"echo untrusted")
        with patch.object(self,"network",True), self.assertRaises(RuntimeError):
            sbx.execute(self.job,"echo untrusted")
        self.assertFalse(any(c[-1]=="echo untrusted" for c in self.commands))

    def test_nested_inspect_and_external_stop(self):
        sbx.create(self.job)
        with patch.object(self, "remote", {"sandbox":self.remote, "mounts":["foreign"]}):
            with self.assertRaises(RuntimeError):
                sbx.execute(self.job,"echo nested")
        self.remote["state"] = "stopped"
        with self.assertRaisesRegex(RuntimeError, "restart"):
            sbx.execute(self.job,"echo stopped")
        self.assertFalse(any(c[-1] in ("echo nested","echo stopped") for c in self.commands))

    def test_hold_keeps_one_session_until_released(self):
        script = runs.directory(self.job["id"])/"client"
        script.write_text('#!/bin/sh\necho "$@" > "$0.args"\nexec cat\n')
        script.chmod(0o700)
        with patch.object(sbx,"_client",return_value=(str(script),{"PATH":"/usr/bin:/bin"})):
            with self.assertRaises(RuntimeError), sbx.hold(self.job):
                self.fail("held a missing sandbox")
            sbx.create(self.job)
            with self.assertRaises(KeyError), sbx.hold(self.job) as proc:
                with self.assertRaises(sbx.subprocess.TimeoutExpired):
                    proc.wait(timeout=0.3)
                self.assertEqual(sbx.execute(self.job,"cat",data=b"x"),(0,b"x",b""))
                raise KeyError
            self.assertEqual(proc.returncode,0)
            args = script.with_suffix(".args").read_text().split()
            self.assertEqual(args[-4:],[self.job["sandbox_id"],"/usr/bin/env","-i","/usr/bin/cat"])
            self.remote["state"] = "stopped"
            with self.assertRaisesRegex(RuntimeError,"restart"), sbx.hold(self.job):
                self.fail("held a stopped sandbox")

    def test_cancel_and_cleanup_idempotent(self):
        sbx.create(self.job)
        for _ in range(2):
            sbx.cancel(self.job)
        with self.assertRaises(RuntimeError):
            sbx.execute(self.job,"echo no")
        for _ in range(2):
            sbx.cleanup(self.job)
        for verb in ("stop","rm"):
            self.assertEqual(sum(c[0]==verb for c in self.commands),1)
        self.assertEqual(sbx.inspect(self.job)["stage"],"removed")
        with self.assertRaises(RuntimeError):
            sbx.create(self.job)

    def test_interruption_after_create(self):
        with patch.object(sbx,"_identity",side_effect=RuntimeError("disconnect")):
            with self.assertRaises(RuntimeError):
                sbx.create(self.job)
        for action in (sbx.create, sbx.cancel, sbx.cleanup):
            with self.assertRaises(RuntimeError):
                action(self.job)
        self.assertFalse(any(c[0] in ("stop","rm","exec") for c in self.commands))

    def test_block_reexecution_and_foreign_resource(self):
        sbx.create(self.job)
        with patch.object(sbx,"_guest",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            sbx.execute(self.job,"echo once")
        with self.assertRaises(RuntimeError):
            sbx.execute(self.job,"echo once")
        self.remote["id"] = "someone-else"
        for action in (sbx.cancel,sbx.cleanup):
            with self.assertRaises(RuntimeError):
                action(self.job)
        self.assertFalse(any(c[0] in ("stop","rm") for c in self.commands))

    def test_recover_lost_removal_receipt(self):
        sbx.create(self.job)
        def lost(*args, **kwargs):
            result = self.cli(*args, **kwargs)
            if args[0] == "rm":
                raise TimeoutError("lost reply")
            return result
        with patch.object(sbx, "_cli", side_effect=lost), self.assertRaises(TimeoutError):
            sbx.cleanup(self.job)
        sbx.cleanup(self.job)
        self.assertEqual(sbx.inspect(self.job)["stage"], "removed")
        self.assertEqual(sum(c[0] == "rm" for c in self.commands), 1)

    def test_capacity_stops_vm(self):
        sbx.create(self.job)
        def full(*args, **kwargs):
            if "/usr/bin/stat" in args:
                return b"0 4096 123"
            return self.cli(*args,**kwargs)
        with patch.object(sbx,"_cli",side_effect=full), self.assertRaisesRegex(RuntimeError,"capacity"):
            sbx.execute(self.job,"fill")
        self.assertEqual(sbx.inspect(self.job)["stage"],"stopped")

    def test_timeout_auto_stop(self):
        sbx.create(self.job)
        with patch.object(sbx,"_guest",side_effect=TimeoutError), self.assertRaises(TimeoutError):
            sbx.execute(self.job,"sleep 99")
        self.assertEqual(sbx.inspect(self.job)["stage"],"stopped")


class WatchTests(unittest.TestCase):
    def watch(self, script, idle=1.5, longest=20, busy=0.3):
        cmd = [sys.executable,"-I","-S","-B","-c",sbx.WATCH,str(idle),str(longest),str(busy),"/bin/sh","-c",script]
        start = time.monotonic()
        # Own process group, so that a stopped shell leaves no child behind.
        result = sbx._command(cmd,b"in",15,4096,{"PATH":"/usr/bin:/bin"})
        return (*result, time.monotonic()-start)

    def test_result_is_passed_through(self):
        self.assertEqual(self.watch("cat; echo err >&2; exit 7")[:3],(7,b"in",b"err\n"))

    def test_waiting_for_a_working_child_is_not_a_stall(self):
        code, out, err, seconds = self.watch("timeout 4 sh -c 'while :; do :; done' & sleep 4.5; echo built")
        self.assertEqual((code,out,err),(0,b"built\n",b""))
        self.assertGreater(seconds,4)

    def test_stall_and_endless_loop(self):
        for script, longest, reason in (("exec sleep 14",20,b"no processor activity"),
                                        ("while :; do :; done",2,b"longer than")):
            with self.subTest(script=script):
                code, _, err, seconds = self.watch(script,longest=longest)
                self.assertEqual(code,124)
                self.assertIn(reason,err)
                self.assertLess(seconds,8)


class PipesTests(unittest.TestCase):
    def test_binary_round_trip(self):
        data = bytes(range(256))*1024
        cmd = [sys.executable,"-I","-c","import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        self.assertEqual(sbx._command(cmd,data,5,len(data),{}),(0,data,b""))

    def test_timeout_and_output_flood(self):
        for script,error in (("import time; time.sleep(10)",TimeoutError),
                             ("print('x'*30000)",RuntimeError)):
            with self.assertRaises(error):
                sbx._command([sys.executable,"-I","-c",script],b"",0.5,50,{})

    def test_cli_child_environment(self):
        fake = dict.fromkeys(("GH_TOKEN", "DOCKER_HOST", "SBX_CLOUD", "SSH_AUTH_SOCK",
                              "OPENAI_API_KEY"), "dummy")
        with patch.dict(os.environ, fake), patch.object(sbx.shutil,"which",return_value=sys.executable), \
                patch.object(sbx,"_command",return_value=(0,b"",b"")) as command:
            sbx._cli("version")
            argv, _, _, _, env = command.call_args.args
            self.assertEqual(argv,[sys.executable,"--no-input","version"])
            self.assertFalse(set(fake) & env.keys())

    def test_explicit_deny_exit_one(self):
        with patch.object(sbx.shutil,"which",return_value=sys.executable), patch.object(sbx,"_command") as cmd:
            for denied in (False,True):
                cmd.return_value = (1,json.dumps(dict(allowed=not denied,target="localhost:443")).encode(),b"")
                request = ("policy","check","network","host.docker.internal:443")
                if denied:
                    self.assertFalse(sbx._json(*request)["allowed"])
                else:
                    with self.assertRaises(RuntimeError):
                        sbx._json(*request)
            with self.assertRaises(RuntimeError):
                sbx._json("policy","check","network","github.com:443")

    def test_bad_json(self):
        with patch.object(sbx,"_cli",return_value=b"not a response"), self.assertRaises(RuntimeError):
            sbx._json("inspect","bf-unknown")

    def test_wrong_daemon_permissions(self):
        with tempfile.TemporaryDirectory() as root:
            with socket.socket(socket.AF_UNIX) as sock:
                path = root+"/test.sock"
                sock.bind(path)
                os.chmod(path,0o777)
                with patch.object(sbx,"_json",return_value={"socket":path}), self.assertRaises(RuntimeError):
                    sbx._daemon()


@unittest.skipUnless(os.getenv("FACTORY_SBX_TESTS")=="1", "requires operator-provisioned local sbx")
class LocalVMTests(RunDirectory):
    real = True

    def test_transfer_and_disk_bound(self):
        from factory import workspace
        opts = github.settings()["sbx"].copy()
        opts.update(enabled=True, isolation_verified=True)
        self.job["sbx"] = opts
        self.addCleanup(sbx.cleanup,self.job)
        sbx.create(self.job)
        files = {f"src/file{i}.txt":[0o644,("test data "*800)] for i in range(1000)}
        rules = dict(limits=dict(files=1500,input_bytes=10000000))
        def execute(script,**kwargs):
            start = time.monotonic()
            result = sbx.execute(self.job,script,**kwargs)
            print("Transfer",len(kwargs.get("data",b"")),len(result[1]),round(time.monotonic()-start,3))
            return result
        workspace.transfer(execute,files,"tree")
        self.assertEqual(execute("echo changed > tree/src/file1.txt")[0],0)
        after = workspace.quarantine(execute,runs.directory(self.job["id"])/"copy",files,rules)
        self.assertEqual(after.pop("src/file1.txt")[1].strip(),"changed")
        files.pop("src/file1.txt")
        self.assertEqual(files,after)
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            sbx.execute(self.job,"for i in 1 2 3 4 5; do dd if=/dev/zero of=fill$i bs=1M count=60 || exit 1; done")
        self.assertEqual(sbx.inspect(self.job)["stage"],"stopped")
        sbx.cleanup(self.job)
        self.assertEqual(sbx.inspect(self.job)["stage"],"removed")

    def test_vm_survives_a_long_model_turn(self):
        opts = github.settings()["sbx"].copy()
        opts.update(enabled=True, isolation_verified=True)
        self.job["sbx"] = opts
        self.addCleanup(sbx.cleanup,self.job)
        sbx.create(self.job)
        with sbx.hold(self.job):
            self.assertEqual(sbx.execute(self.job,"echo kept > state")[0],0)
            # Longer than the 30 second grace period of sbx.
            time.sleep(45)
            self.assertEqual(sbx.execute(self.job,"cat state")[:2],(0,b"kept\n"))
        sbx.cleanup(self.job)
        self.assertEqual(sbx.inspect(self.job)["stage"],"removed")

    def test_vm_outlives_a_stalled_command(self):
        opts = github.settings()["sbx"].copy()
        opts.update(enabled=True, isolation_verified=True)
        self.job["sbx"] = opts
        self.addCleanup(sbx.cleanup,self.job)
        sbx.create(self.job)
        with sbx.hold(self.job):
            with patch.multiple(sbx,IDLE=6,LONGEST=14):
                build = "(timeout 9 sh -c 'while :; do :; done'; echo built > state) & sleep 10; cat state"
                self.assertEqual(sbx.execute(self.job,build)[:2],(0,b"built\n"))
                for script, reason in (("sleep 300 & wait",b"no processor activity"),
                                       ("while :; do :; done",b"longer than")):
                    code, _, err = sbx.execute(self.job,script)
                    self.assertEqual(code,124)
                    self.assertIn(reason,err)
            # Only the command ended. Its processes are gone and the work is still there.
            self.assertEqual(sbx.execute(self.job,"cat state")[:2],(0,b"built\n"))
            left = sbx._cli("exec","--no-progress",self.job["sandbox_id"],"/bin/sh","-c",
                            "cat /proc/[0-9]*/cmdline; true").replace(b"\0",b" ")
            print("Processes left in the VM",left)
            self.assertNotIn(b"bwrap",left)
            self.assertNotIn(b"sleep 300",left)
        sbx.cleanup(self.job)
        self.assertEqual(sbx.inspect(self.job)["stage"],"removed")

    def test_vm_isolation_and_cancellation(self):
        opts = github.settings()["sbx"].copy()
        opts.update(enabled=True, isolation_verified=True)
        self.job["sbx"] = opts
        with socket.socket() as host:
            host.bind(("127.0.0.1",0))
            host.listen()
            host.settimeout(0.25)
            port = host.getsockname()[1]
            dummy = "synthetic-only"
            self.enterContext(patch.dict(os.environ, {"GH_TOKEN": dummy, "OPENAI_API_KEY": dummy}))
            self.addCleanup(sbx.cleanup,self.job)
            start = time.monotonic()
            sbx.create(self.job)
            print("Local sandbox cold start seconds", round(time.monotonic()-start,2))
            code,out,_ = sbx.execute(self.job, f"""exec /usr/bin/python3 -I -S -B - <<'PYTHON'
import os, socket
assert not any("synthetic-only" in value for value in os.environ.values())
assert not any(key in os.environ for key in ("GH_TOKEN","OPENAI_API_KEY","SSH_AUTH_SOCK","HTTP_PROXY"))
assert not os.path.exists("/var/run/docker.sock")
for host in ('127.0.0.1','host.docker.internal'):
    try:
        socket.create_connection((host,{port}),timeout=1)
    except OSError:
        pass
    else:
        raise AssertionError('unexpected access to host')
print("ok")
PYTHON""")
            self.assertEqual((code,out.strip()),(0,b"ok"))
            with self.assertRaises(TimeoutError):
                host.accept()
            with self.assertRaises(TimeoutError):
                sbx.execute(self.job,"sleep 300 & wait", timeout=1)
            self.assertEqual(sbx.inspect(self.job)["stage"],"stopped")
            sbx.cleanup(self.job)
            self.assertEqual(sbx.inspect(self.job)["stage"],"removed")
