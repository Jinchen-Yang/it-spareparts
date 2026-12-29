"""Production promotion for an existing, write-frozen unified database."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import subprocess
import sys

from bin import daily_backup
from rollback.host import SwitchError

from . import tasks
from .recovery import MIGRATIONS, Attempt, frozen, legacy_stopped, pending, recover
from .revision import ReleaseError, checkout, recorded
from .stack import WORKERS, Stack


def log(base: Path, stage: str) -> None:
    directory = base / "logs"
    directory.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with (directory / "deploy.log").open("a", encoding="ascii") as output:
        output.write(f"[{stamp}] [DEPLOY] stage={stage}\n")


def migrate(stack: Stack, attempt: Attempt) -> None:
    root = stack.base / "backups"
    if root.is_symlink() or not root.is_dir():
        raise ReleaseError("Expected an existing backup directory")
    root = root / "pre-migration"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink():
        raise ReleaseError("Unexpected pre-migration backup link")
    name = datetime.now(timezone.utc).strftime(daily_backup.DAY)
    command = ["env", f"RELEASE_SHA={stack.revision.sha}", *stack.compose_args]
    daily_backup.publish(command, root, name)
    print(f"PRE_MIGRATION_BACKUP=backups/pre-migration/{name}", flush=True)
    frozen(stack, attempt.database)
    log(stack.base, "migrate")
    for job in MIGRATIONS:
        attempt.step(stack.base / "state", job)
        print(f"STEP={job}", flush=True)
        stack.compose(
            "--profile", "migrate", "run", "--rm", "--no-deps", "--pull", "never",
            "-T", job, timeout=3600,
        )

    frozen(stack, attempt.database)


def promote(stack: Stack) -> None:
    state = stack.base / "state"
    if pending(state):
        raise ReleaseError("Complete pending release recovery first")
    images = stack.images()
    attempt = Attempt(stack.revision, frozen(stack))
    attempt.step(state, "backup")
    try:
        tasks.pause(state)
        migrate(stack, attempt)
        log(stack.base, "deploy")
        attempt.step(state, "shared")
        stack.start("shared-api", "shop-collab")
        attempt.step(state, "api")
        stack.start("itsp-api", "shop-api")
        attempt.step(state, "web")
        stack.start("web")
        stack.probe()
        attempt.step(state, "workers")
        stack.start(*WORKERS)
        attempt.step(state, "verify")
        log(stack.base, "verify")
        stack.verify(images)
        legacy_stopped(stack)
        if checkout(stack.base, stack.revision.tag) != stack.revision:
            raise ReleaseError("Checkout changed during release")
        attempt.step(state, "receipt")
        stack.revision.record(state, images)
        if recorded(stack.base) != (stack.revision, images):
            raise ReleaseError("Failed to confirm release receipt")
        tasks.prepare(state)
        attempt.finish(state)
    except (Exception, KeyboardInterrupt):
        try:
            attempt.compensate(stack)
        except (Exception, KeyboardInterrupt) as exc:
            raise ReleaseError("Partial promotion: maintain freeze and run release recovery") from exc
        raise
    print("TASKS=paused")


def execute(base: Path, args: argparse.Namespace) -> str:
    state = base / "state"
    with daily_backup.exclusive(state) as lock_fd:
        journal = state / "rollback.pending.json"
        if journal.exists() or journal.is_symlink():
            raise ReleaseError("Complete pending rollback recovery first")
        if args.command != "recover" and pending(state):
            raise ReleaseError("Complete pending release recovery first")
        if args.command in ("check", "activate"):
            revision, previous_images = recorded(base)
            if args.command == "activate" and args.tag != revision.tag:
                raise ReleaseError("Requested activation differs from release receipt")
        else:
            revision = checkout(base, args.tag)
        stack = Stack(base, revision)
        stack.lock_fd = lock_fd
        stack.definitions()
        if args.command in ("check", "activate"):
            if stack.images() != previous_images:
                raise ReleaseError("Images differ from release receipt")
            stack.verify(previous_images)
            legacy_stopped(stack)
            if args.command == "activate":
                if recorded(base) != (revision, previous_images):
                    raise ReleaseError("Receipt changed during activation")
                log(base, "activate")
                tasks.activate(state, revision.sha)
            print(f"TASKS={tasks.status(state, revision.sha)}")
        elif args.command == "recover":
            recover(stack)
        elif args.command == "build":
            log(base, "build")
            stack.compose("build", "itsp-api", "shop-api", "web", timeout=3600)
            stack.images()
        elif args.command == "apply":
            promote(stack)
        else:
            raise ReleaseError("Unknown release action")
        return revision.sha


def run(base: Path, args: argparse.Namespace) -> None:
    try:
        sha = execute(base, args)
    except (Exception, KeyboardInterrupt):
        if args.command != "check":
            log(base, "failed")
        raise
    if args.command != "check":
        log(base, "complete")
    print(f"RELEASE_{args.command.upper()}_OK={sha}")


def interrupt(signum, frame):
    raise KeyboardInterrupt()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("check")
    actions.add_parser("build").add_argument("tag")
    apply = actions.add_parser("apply", allow_abbrev=False)
    apply.add_argument("tag")
    apply.add_argument(
        "--confirm-frozen", required=True, action="store_true",
        help="External writes frozen, services drained and raw files backed up",
    )
    activate = actions.add_parser("activate", allow_abbrev=False)
    activate.add_argument("tag")
    activate.add_argument(
        "--confirm-verified", required=True, action="store_true",
        help="Manual acceptance complete, allow background tasks to start",
    )
    restore = actions.add_parser("recover", allow_abbrev=False)
    restore.add_argument("tag")
    restore.add_argument("--confirm-frozen", required=True, action="store_true")
    os.umask(0o077)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    try:
        run(Path(__file__).resolve().parents[1], args)
    except (ReleaseError, SwitchError, daily_backup.BackupError) as exc:
        print(f"Release failed: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(f"Release failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
