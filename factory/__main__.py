import argparse
import json
import sys
from pathlib import Path

from . import github, policy, runs, runtime
from .providers import cli as providers


def parser():
    cli = argparse.ArgumentParser(prog="python3 -m factory")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("preflight","queue","jobs","tick","serve"):
        commands.add_parser(name)
    recover = commands.add_parser("recover")
    recover.add_argument("id")
    action = recover.add_mutually_exclusive_group()
    action.add_argument("--release", action="store_true")
    action.add_argument("--discard", action="store_true")
    action.add_argument("--merged", action="store_true")
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--providers", action="store_true")
    doctor.add_argument("--sbx", action="store_true")
    commands.add_parser("list")
    check = commands.add_parser("check-profile")
    check.add_argument("--role", choices=policy.ROLES, default="architecture")
    check.add_argument("--profile")
    check.add_argument("--fixture", action="store_true")
    check.add_argument("--reason")
    prepare = commands.add_parser("prepare")
    for option in ("repo", "issue", "base"):
        prepare.add_argument("--" + option, required=True)
    for option in ("source", "path"):
        prepare.add_argument("--" + option, default=[], action="append")
    spawn = commands.add_parser("spawn")
    target = spawn.add_mutually_exclusive_group(required=True)
    target.add_argument("--fixture", choices=policy.CASES)
    target.add_argument("--repo")
    spawn.add_argument("--provider", required=True, choices=["fake", "codex", "claude"])
    spawn.add_argument("--role", choices=policy.ROLES)
    spawn.add_argument("--issue")
    spawn.add_argument("--snapshot")
    spawn.add_argument("--run-id")
    spawn.add_argument("--profile")
    spawn.add_argument("--reason")
    spawn.add_argument("--timeout", type=int, default=1200)
    spawn.add_argument("--dry-run", action="store_true")
    for action in ("status", "logs", "diff", "stop", "publish", "purge"):
        command = commands.add_parser(action)
        command.add_argument("id")
        if action in ("logs", "diff"):
            command.add_argument("--json", action="store_true")
        if action == "publish":
            command.add_argument("--simulate", action="store_true")
            command.add_argument("--approve")
    issue = commands.add_parser("issue")
    issue.add_argument("action", choices=["draft"])
    issue.add_argument("--file", type=Path, required=True)
    sync = commands.add_parser("sync")
    sync.add_argument("id")
    sync.add_argument("--event", choices=["rework", "accepted", "blocked", "resume"])
    sync.add_argument("--reason")
    return cli


def execute(args):
    command = args.command
    if command == "doctor":
        report = runtime.doctor(args.providers)
        if args.sbx:
            from . import coding
            report["sbx"] = coding.readiness(github.settings())
            report["ready"] = report["ready"] and report["sbx"]["ready"]
        return report
    if command == "check-profile":
        profile = providers.resolve(github.settings(), args.role, args.profile, args.reason,
                                    fixture=args.fixture)
        if args.role == "coding":
            from . import controller
            return controller.check_profile(github.settings().get("sbx",{}), profile)
        return providers.verify(profile)
    if command == "prepare":
        from .prepare import prepare
        return prepare(args)
    if command == "issue":
        return github.issue(args)
    if command == "spawn":
        if args.repo:
            return github.plan(args)
        ticket = policy.fixture(args.fixture)
        if args.snapshot or args.issue or (args.role and args.role != ticket["role"]):
            raise ValueError("Rolle oder Ticket passt nicht zum Fixture")
        profile = None
        if args.provider == "fake":
            if args.profile or args.reason:
                raise ValueError("Fake-Worker benötigen kein Modellprofil")
        else:
            if args.fixture != "architecture-ok":
                raise ValueError("Echter Worker nur für architecture-ok freigegeben")
            profile = providers.resolve(github.settings(), ticket["role"], args.profile,
                                        args.reason, args.provider, fixture=True)
        if args.dry_run:
            return dict(ticket, profile=profile or {"provider": "fake"}, reason=args.reason)
        return runs.spawn(args.fixture, args.timeout, profile, args.reason)
    if command == "list":
        return runs.all_runs()
    run = runs.refresh(args.id, stop=command == "stop")
    if command in ("logs", "diff"):
        data = runs.artifact(run, command)
        return {command: data} if args.json else data
    if command == "sync":
        from . import lifecycle
        return lifecycle.sync(run, args.event, args.reason)
    if command == "purge":
        return runs.purge(run)
    if command == "publish":
        return github.publish(run, args.simulate, args.approve)
    return run


def main():
    args = parser().parse_args()
    try:
        if args.command in ("preflight","queue","jobs","tick","serve","recover"):
            from . import scheduler
            result = scheduler.command(args)
        elif args.command in ("doctor", "prepare", "check-profile") or getattr(args, "dry_run", False):
            result = execute(args)
        else:
            with runs.lock():
                result = execute(args)
        if args.command == "spawn" and not args.dry_run and args.repo:
            from . import publisher
            result = publisher.finish(result)
        if isinstance(result, str):
            sys.stdout.write(result)
        else:
            print(json.dumps(result, ensure_ascii=False))
        if args.command in ("doctor","preflight","queue") and not result["ready"]:
            return 1
        if args.command == "spawn" and result.get("state") == "failed":
            return 1
        return 0
    except (KeyError, TypeError, AttributeError):
        print(json.dumps({"error": "Konfiguration oder Antwort unvollständig"}), file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
