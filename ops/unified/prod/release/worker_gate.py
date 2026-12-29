"""Read-only startup gate for both API lifespans and the four worker commands.

Mounted in the unified production containers. The release command clears the
marker while the stack is stopped, even on a repeat deployment of the same SHA.
Removing it later does not drain running workers. Stop them before a new deploy.
"""

import asyncio
from contextlib import AbstractAsyncContextManager, asynccontextmanager
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time

MARKER = Path("/run/itsp-tasks/enabled")
POLL_SECONDS = 0.5
MODULES = {"app.worker", "app.agents.worker", "app.xgj.open_worker", "app.nocodb_worker"}


def expected_marker() -> bytes:
    revision = os.environ.get("ITSP_TASK_RELEASE", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise RuntimeError("Task gate requires the full release revision")
    if MARKER.parent.is_symlink() or not MARKER.parent.is_dir():
        raise RuntimeError("Task release directory unavailable")
    return (revision + "\n").encode("ascii")


def enabled(expected: bytes) -> bool:
    try:
        info = MARKER.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        with MARKER.open("rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except FileNotFoundError:
        return False


async def _start_when_ready(
    tasks: AbstractAsyncContextManager, expected: bytes, stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        if enabled(expected):
            async with tasks:
                await stop.wait()
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass


@asynccontextmanager
async def gated_tasks(tasks: AbstractAsyncContextManager):
    """Keep API health probes available while waiting for explicit activation."""
    expected = expected_marker()
    if enabled(expected):
        # On a routine restart, retain normal startup and shutdown semantics.
        async with tasks:
            yield
        return
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(_start_when_ready(tasks, expected, stop))
        try:
            yield
        finally:
            stop.set()


def _terminate(signum, frame):
    # PID 1 must exit promptly if Compose stops us while waiting.
    raise SystemExit(0)


def run(command: list[str]) -> None:
    if len(command) != 3 or command[:2] != ["python", "-m"] or command[2] not in MODULES:
        raise SystemExit("Unknown worker command")
    expected = expected_marker()
    while not enabled(expected):
        time.sleep(POLL_SECONDS)
    os.execv(sys.executable, [sys.executable, "-m", command[2]])


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _terminate)
    run(sys.argv[1:])
