"""Atomic DB-only archives. Verification and retention use the same on-disk format."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

DUMP = "itsp_unified.dump"
MANIFEST = "MANIFEST.sha256"
KEEP_DAILY = 14
DAY = "daily-%Y%m%dT%H%M%SZ"


class BackupError(RuntimeError):
    """Diagnostics contain fixed operation names only."""


def daily_name(name: str) -> bool:
    try:
        return datetime.strptime(name, DAY).strftime(DAY) == name
    except ValueError:
        return False


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify(folder: Path) -> str:
    if not daily_name(folder.name) or folder.is_symlink() or not folder.is_dir():
        raise BackupError("Invalid archive directory")
    if {item.name for item in folder.iterdir()} != {DUMP, MANIFEST}:
        raise BackupError("Unexpected archive contents")
    dump, manifest = folder / DUMP, folder / MANIFEST
    for item in (dump, manifest):
        if item.is_symlink() or not item.is_file() or item.stat().st_nlink != 1:
            raise BackupError("Unsafe archive file")
    if manifest.stat().st_size > 128 or dump.stat().st_size == 0:
        raise BackupError("Invalid archive size")
    record = re.fullmatch(rb"([a-f0-9]{64})  itsp_unified\.dump\n", manifest.read_bytes())
    if not record or file_digest(dump) != record[1].decode("ascii"):
        raise BackupError("Invalid backup checksum")
    return record[1].decode("ascii")


def prune(directory: Path, newest: str) -> None:
    """Only count verified snapshots. Keep broken/unknown/held and future folders untouched."""
    valid = 0
    for folder in sorted(directory.iterdir(), reverse=True):
        if folder.name > newest or not daily_name(folder.name):
            continue
        try:
            verify(folder)
        except BackupError:
            continue
        valid += 1
        if valid > KEEP_DAILY:
            # Never use recursive deletion or interpret filenames supplied by a manifest.
            (folder / DUMP).unlink()
            (folder / MANIFEST).unlink()
            folder.rmdir()


@contextmanager
def exclusive(state: Path):
    import fcntl

    descriptor = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("Deployment, rollback or backup is in progress") from None
        # The release CLI passes this descriptor to mutating Compose subprocesses.
        yield descriptor
    finally:
        os.close(descriptor)


def durable_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def export(compose: list[str], folder: Path) -> None:
    db = [*compose, "exec", "-T", "db"]
    dump = folder / DUMP
    with dump.open("xb") as out:
        subprocess.run([*db, "pg_dump", "-U", "installer", "-d", "itsp_unified", "-Fc",
                        "--lock-wait-timeout=5s", "--no-password"], check=True,
                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.PIPE, timeout=3600)
        out.flush()
        os.fsync(out.fileno())
    with dump.open("rb") as data:
        subprocess.run([*db, "pg_restore", "--list"], check=True, stdin=data,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600)
    with (folder / MANIFEST).open("xb") as out:
        out.write(f"{file_digest(dump)}  {DUMP}\n".encode("ascii"))
        out.flush()
        os.fsync(out.fileno())
    verify(folder)
    durable_directory(folder)


def publish(compose: list[str], directory: Path, name: str) -> None:
    destination = directory / name
    if destination.is_symlink() or destination.exists():
        raise BackupError("Snapshot name already exists")
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=directory) as temporary:
        stage = Path(temporary) / name
        stage.mkdir(mode=0o700)
        export(compose, stage)
        stage.rename(destination)
        durable_directory(directory)


def record(base: Path, stage: str) -> None:
    log = base / "logs" / "backup.log"
    log.parent.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with log.open("a", encoding="ascii") as output:
        output.write(f"[{stamp}] [BACKUP] stage={stage}\n")


def run(base: Path, compose: list[str]) -> None:
    directory = base / "backups"
    name = datetime.now(timezone.utc).strftime(DAY)
    stage = "lock"
    try:
        with exclusive(base / "state"):
            for journal_name in ("release.pending.json", "rollback.pending.json"):
                journal = base / "state" / journal_name
                if journal.exists() or journal.is_symlink():
                    raise BackupError("Complete the pending deployment recovery before backup")
            record(base, "start")
            stage = "publish"
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise BackupError("Unsafe backup root")
            publish(compose, directory, name)
            record(base, "published")
            stage = "prune"
            prune(directory, name)
            record(base, "complete")
    except (OSError, subprocess.SubprocessError, BackupError):
        record(base, f"failed_{stage}")
        raise
