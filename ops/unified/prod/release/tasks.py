"""Only a read-only task directory is mounted. The approval and receipt stay private."""

import os
from pathlib import Path
import tempfile

from rollback.host import write_journal
from rollback.task_state import marker_path, receipt_digest, status

from .revision import ReleaseError


def sync_directory(directory: Path) -> None:
    if os.name == "posix":
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def pause(state: Path) -> None:
    """Only called after verifying the database identity under the deployment lock."""
    directory = state / "tasks"
    directory.mkdir(mode=0o755, exist_ok=True)
    marker = marker_path(state)
    marker.unlink(missing_ok=True)
    directory.chmod(0o755)  # The deploy CLI has a private umask. Shop runs as a different UID.
    sync_directory(directory)
    (state / "tasks.ready").unlink(missing_ok=True)
    sync_directory(state)


def prepare(state: Path) -> None:
    """An earlier receipt, even for the same commit, cannot authorize a failed attempt."""
    if marker_path(state).exists():
        raise ReleaseError("Unexpected activation before verification")
    write_journal(state / "tasks.ready", f"{receipt_digest(state)}\npaused\n")


def activate(state: Path, sha: str) -> None:
    if status(state, sha, retry=True) == "enabled":
        return
    marker = marker_path(state)
    # Persist approved intent first. A missing marker then fails check until explicit retry.
    write_journal(state / "tasks.ready", f"{receipt_digest(state)}\nenabled\n")
    handle = tempfile.NamedTemporaryFile(dir=state, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(f"{sha}\n".encode("ascii"))
            handle.flush()
            temporary.chmod(0o644)
            os.fsync(handle.fileno())
        os.replace(temporary, marker)
        sync_directory(marker.parent)
    finally:
        temporary.unlink(missing_ok=True)
