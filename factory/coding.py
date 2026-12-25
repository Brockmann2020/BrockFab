"""Host-only coding supervisor. This module never executes project code on the host."""
import fcntl
import json
import os
import resource
import signal
import subprocess
import sys
import threading
import time

from . import coding_scope, controller, github, lifecycle, policy, runs, sbx, workspace


def readiness(config, provider="codex"):
    report = sbx.doctor(config)
    try:
        controller.check_host(config.get("sbx") or {}, provider)
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        report["errors"].append(str(exc))
    report["ready"] = not report["errors"]
    return report


def require(config, repo, provider="codex", role="coding"):
    coding_scope.profile(config, repo, role)
    report = readiness(config, provider)
    if not report["ready"]:
        raise ValueError("Coding disabled: " + "; ".join(report["errors"]))


def bound(run):
    ticket = json.loads((runs.directory(run["id"])/"source/input.json").read_text())
    if (run["role"] not in ("coding", "architecture") or run["mode"] != "github" or run["backend"] != "sbx"
            or run["id"] != ticket["id"] or run["sandbox_id"] != "bf-" + run["id"]
            or ticket["sbx"] != run["sbx"] or ticket["owner_key"] != run["owner_key"]
            or ticket["profile"] != run["profile"] or policy.digest(ticket) != run["input_hash"]):
        raise ValueError("Unbound sandbox run")
    return ticket


def check_admission(run):
    from . import scheduler
    ticket = lifecycle.guard(run)
    coding_scope.verify_binding(run, ticket, github.settings())
    scheduler.confirm(run, ticket)
    return ticket


def create(run):
    bound(run)
    sbx.create(run)


def execute(run, script, *, data=b""):
    remaining = run["deadline"] - time.time()
    if remaining <= 0:
        raise TimeoutError("Run expired")
    return sbx.execute(run, script, data=data, timeout=min(remaining, sbx.LONGEST + 60))


def cleanup(run):
    bound(run)
    try:
        # Never destroy the VM on the strength of the local run name alone.
        sbx.cleanup(run)
    finally:
        controller.cleanup(run)


class SandboxJob:
    """The supervisor creates one VM, imports source and quarantines the export."""
    def __init__(self, run):
        self.run = run

    def ready(self):
        require(github.settings(), self.run["repo"], self.run["profile"]["provider"])

    def create(self):
        # The VM itself is acquired asynchronously after the claim is persisted.
        bound(self.run)
        check_admission(self.run)
        return None

    def start(self, source):
        if source != runs.directory(self.run["id"])/"source":
            raise ValueError("Unexpected sandbox source")
        start(self.run)

    def inspect(self):
        return inspect(self.run)

    def cancel(self):
        cancel(self.run)

    def collect(self, output):
        if not output.is_dir() or output.is_symlink():
            raise ValueError("Missing quarantined sandbox output")

    def cleanup(self):
        cleanup(self.run)


def start(run):
    """Pass the process lock across exec, including the startup window."""
    folder = runs.directory(run["id"])
    with (folder/"supervisor.lock").open("xb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "factory.coding", run["id"], str(lock.fileno())],
            cwd=policy.ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(lock.fileno(),))
        threading.Thread(target=proc.wait, daemon=True).start()


def cancel(run):
    bound(run)
    (runs.directory(run["id"])/"cancel").touch()


def inspect(run):
    """A missing supervisor with no completed export is never relaunched."""
    bound(run)
    folder = runs.directory(run["id"])
    with (folder/"supervisor.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(running=True)
        if (folder/"cancel").exists():
            return dict(running=False, state="cancelled", exit_code=130)
        if (folder/"completion.json").exists():
            return dict(running=False, **json.loads((folder/"completion.json").read_text()))
        return dict(running=False, state="failed", exit_code=1,
                    error="Supervisor interrupted; verify isolated resources before re-admission")


def checkpoint(run, stage):
    folder = runs.directory(run["id"])
    runs.write(folder/"stage.json", json.dumps(dict(stage=stage, at=runs.now())))
    with (folder/"logs.txt").open("a") as log:
        log.write(f"{runs.now()} {stage}\n")


def supervise(run, *, alarm_active=False):
    folder = runs.directory(run["id"])
    started = time.monotonic()
    cold = None
    def stage(name):
        checkpoint(run, name)
    try:
        stage("creating")
        ticket = check_admission(run)
        create(run)
        stage("isolated")
        cold = round(time.monotonic()-started, 3)
        check_admission(run)
        with sbx.hold(run), controller.session(run) as agent:
            collected = workspace.solve(run, ticket, lambda *a, **kw: execute(run,*a,**kw), agent, stage)
        result = dict(state="validating", exit_code=0, collected_hash=collected)
    except InterruptedError:
        result = dict(state="cancelled", exit_code=130)
    except workspace.Rejected as exc:
        result = dict(state="failed", exit_code=1, error=str(exc))
    except runs.Stalled as exc:
        result = dict(state="timed_out", exit_code=124, error=str(exc))
    except TimeoutError:
        result = dict(state="timed_out", exit_code=124, error="Sandbox deadline exceeded")
    except controller.ProviderExit as exc:
        result = dict(state="timed_out" if exc.code == 124 else "failed", exit_code=exc.code, error=str(exc))
    except Exception as exc:
        # Do not expose command output, raw provider errors or credentials in logs.
        step = json.loads((folder/"stage.json").read_text())["stage"]
        result = dict(state="failed", exit_code=1, error=f"Sandbox {step}: {type(exc).__name__}")
    finally:
        if alarm_active:
            signal.setitimer(signal.ITIMER_REAL, 0)
    metrics = dict(cold_seconds=cold, elapsed_seconds=round(time.monotonic()-started, 3),
                   supervisor_max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    runs.write(folder/"metrics.json", json.dumps(metrics))
    runs.write(folder/"completion.json", json.dumps(result))
    stage("cleanup")
    cleanup(run)
    stage("removed")


def refresh(run, job, stop=False):
    if run["state"] not in runs.ACTIVE:
        return run
    if stop:
        job.cancel()
        runs.save(run, state="stopping")
    state = job.inspect()
    folder = runs.directory(run["id"])
    if (folder/"stage.json").exists():
        run["stage"] = json.loads((folder/"stage.json").read_text())["stage"]
    if state.pop("running"):
        return run
    # Failed cleanup keeps the slot reserved. Recovery may retry only verified cleanup.
    try:
        job.cleanup()
    except (RuntimeError, ValueError, OSError) as exc:
        runs.save(run, cleanup_error=str(exc))
        raise RuntimeError("Sandbox cleanup unconfirmed; job held") from exc
    run.pop("cleanup_error",None)
    if state["state"] == "validating":
        try:
            validated = runs.validate(run)
            if validated["output_hash"] != state["collected_hash"]:
                raise ValueError("Changed after quarantine")
            state.update(validated)
        except (ValueError, KeyError, TypeError, OSError, RecursionError):
            state.update(state="failed", error="Invalid sandbox result", exit_code=1)
    runs.save(run, removed=True, finished=runs.now(), **state)
    if run["state"] != "needs_input":
        lifecycle.sync(run)
    return run


def main(rid, fd):
    os.umask(0o077)
    folder = runs.directory(rid)
    with os.fdopen(int(fd), "wb") as lock:
        if not os.path.samestat(os.fstat(lock.fileno()),(folder/"supervisor.lock").stat()):
            raise ValueError("Missing ownership lock")
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        run = runs.load(rid)
        bound(run)
        if run["state"] != "running":
            raise ValueError("Launch revoked")
        (folder/"started.once").touch(exist_ok=False)
        deadline = time.monotonic() + min(run["timeout"],run["deadline"]-time.time())

        def alarm(sig, frame):
            if (folder/"cancel").exists() or sig == signal.SIGTERM:
                signal.setitimer(signal.ITIMER_REAL,0)
                raise InterruptedError()
            if time.monotonic() >= deadline:
                signal.setitimer(signal.ITIMER_REAL,0)
                raise TimeoutError()

        signal.signal(signal.SIGTERM,alarm)
        signal.signal(signal.SIGALRM,alarm)
        signal.setitimer(signal.ITIMER_REAL,.25,.25)
        supervise(run, alarm_active=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
