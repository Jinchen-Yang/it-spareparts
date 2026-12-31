"""Legacy rollback operator interface. All actions share the deployment directory lock."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import signal
import sys
import time

from .host import Host, SwitchError
from .plan import preflight
from .transition import JOURNAL, LOG, execute, recover


@contextmanager
def exclusive(state: Path):
    import fcntl

    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SwitchError("deployment lock busy") from exc
        # Close our descriptor on exit. Never LOCK_UN an in-flight child's shared lock.
        yield fd
    finally:
        os.close(fd)


def configure_log(host: Host) -> None:
    handler = logging.FileHandler(host.base / "logs/rollback.log", encoding="utf-8")
    formatter = logging.Formatter("[%(asctime)s] [ROLLBACK] %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    actions = parser.add_mutually_exclusive_group(required=True)
    for mode in ("--check", "--execute", "--recover"):
        actions.add_argument(mode, action="store_true")
    parser.add_argument("--confirm-reconciled", metavar="SHA256")
    args = parser.parse_args(argv)
    if args.check and args.confirm_reconciled is not None:
        parser.error("--check takes no confirmation")
    if not args.check and not args.confirm_reconciled:
        parser.error("freeze writes, reconcile data and provide --confirm-reconciled SHA256")
    return args


def dispatch(host: Host, args: argparse.Namespace) -> None:
    release = host.state / "release.pending.json"
    if release.exists() or release.is_symlink():
        raise SwitchError("Complete pending release recovery before rollback")
    if args.recover:
        configure_log(host)
        recover(host, args.confirm_reconciled)
        print("UNIFIED_RESTORED")
        return
    journal = host.state / JOURNAL
    if journal.exists() or journal.is_symlink():
        raise SwitchError("unfinished rollback: inspect pending state and use --recover")
    plan = preflight(host)
    if args.check:
        print(f"Unified to stop: {len(plan.unified)}. Legacy to start: {len(plan.legacy)}.")
        print(f"PLAN_SHA256={plan.digest}")
        print("ROLLBACK_CHECK_OK=true")
        return
    configure_log(host)
    execute(host, plan, args.confirm_reconciled)
    print("ROLLBACK COMPLETE")


def interrupt(signum, frame):
    raise KeyboardInterrupt()


def main() -> int:
    args = arguments(sys.argv[1:])
    host = Host(Path(__file__).resolve().parents[1])
    signal.signal(signal.SIGTERM, interrupt)
    try:
        with exclusive(host.state) as lock_fd:
            host.lock_fd = lock_fd
            dispatch(host, args)
    except SwitchError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, UnicodeError, KeyboardInterrupt) as exc:
        print(f"ROLLBACK_FAILED: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
