"""Read-only release proof shared by promotion and rollback. Older stacks have no task gate."""

import hashlib
import os
from pathlib import Path
import re

from .host import SwitchError, read_snapshot


def marker_path(state: Path) -> Path:
    directory = state / "tasks"
    if directory.is_symlink() or not directory.is_dir():
        raise SwitchError("Missing or unsafe task directory")
    if any(p.name != "enabled" for p in directory.iterdir()):
        raise SwitchError("Unexpected content in task directory")
    file = directory / "enabled"
    if file.is_symlink() or (file.exists() and (not file.is_file() or file.stat().st_nlink != 1)):
        raise SwitchError("Unsafe task marker")
    return file


def receipt_digest(state: Path) -> str:
    return hashlib.sha256(read_snapshot(state / "release.env").encode()).hexdigest()


def _status(state: Path, sha: str, digest: str, *, retry: bool = False) -> str:
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise SwitchError("Invalid task release")
    intent = read_snapshot(state / "tasks.ready")
    if intent not in (f"{digest}\npaused\n", f"{digest}\nenabled\n"):
        raise SwitchError("Release receipt differs from verified promotion")
    activated = intent.endswith("\nenabled\n")
    marker = marker_path(state)
    if os.name == "posix" and marker.parent.stat().st_mode & 0o777 != 0o755:
        raise SwitchError("Task directory must be accessible to the worker UID")
    if not marker.exists():
        if activated and not retry:
            raise SwitchError("Activation marker missing: recheck and repeat explicit activation")
        return "paused"
    if not activated or marker.read_bytes() != f"{sha}\n".encode("ascii"):
        raise SwitchError("Task marker differs from release")
    if os.name == "posix" and marker.stat().st_mode & 0o777 != 0o644:
        raise SwitchError("Task marker permissions differ from release")
    return "enabled"


def status(state: Path, sha: str, *, retry: bool = False) -> str:
    return _status(state, sha, receipt_digest(state), retry=retry)


def deployment_hash(state: Path) -> str:
    """Preserve original approvals for old journals, but bind new approvals to activation."""
    receipt = read_snapshot(state / "release.env")
    digest = hashlib.sha256(receipt.encode()).hexdigest()
    if not any(p.exists() or p.is_symlink() for p in (state / "tasks", state / "tasks.ready")):
        return digest
    versions = [line.removeprefix("RELEASE_SHA=") for line in receipt.splitlines()
                if line.startswith("RELEASE_SHA=")]
    if len(versions) != 1:
        raise SwitchError("Ambiguous task release")
    mode = _status(state, versions[0], digest)
    return hashlib.sha256(f"{digest}\n{mode}\n".encode("ascii")).hexdigest()
