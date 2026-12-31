"""Crash journal and compensating stop for a release that began from database only."""

from dataclasses import asdict, dataclass
import json
from pathlib import Path

from rollback.host import read_snapshot, write_journal
from rollback.plan import assert_legacy_stopped

from . import tasks
from .revision import ReleaseError, Revision
from .stack import SERVICES, Stack, check_running

JOURNAL = "release.pending.json"
MIGRATIONS = ("migrate-itsp", "migrate-shop", "db-check")
START_STEPS = ("shared", "api", "web", "workers", "verify", "receipt")


def pending(state: Path) -> bool:
    file = state / JOURNAL
    return file.exists() or file.is_symlink()


def legacy_stopped(stack: Stack) -> None:
    snapshot = read_snapshot(stack.base / "state/running_containers.before")
    assert_legacy_stopped(stack.host, snapshot, {c.id for c in stack.host.project()})


def frozen(stack: Stack, expected: str | None = None) -> str:
    db = check_running(stack.host.project(), {"db"})["db"]
    if expected is not None and db.id != expected:
        raise ReleaseError("Database changed during release")
    stack.check_storage(db)
    legacy_stopped(stack)
    return db.id


@dataclass
class Attempt:
    revision: Revision
    database: str
    stage: str = "backup"
    previous: str | None = None

    @classmethod
    def load(cls, state: Path, revision: Revision) -> "Attempt":
        try:
            data = json.loads(read_snapshot(state / JOURNAL))
            attempt = cls(revision=Revision(**data.pop("revision")), **data)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ReleaseError("Invalid release recovery journal") from None
        if (attempt.revision != revision or not isinstance(attempt.database, str)
                or not attempt.database or attempt.stage not in ("backup", *MIGRATIONS, *START_STEPS)
                or (attempt.previous is not None and not isinstance(attempt.previous, str))):
            raise ReleaseError("Release recovery journal does not match checkout")
        return attempt

    def step(self, state: Path, stage: str) -> None:
        if stage == "receipt":
            path = state / "release.env"
            if path.exists() or path.is_symlink():
                self.previous = read_snapshot(path)
        self.stage = stage
        write_journal(state / JOURNAL, json.dumps(asdict(self)))

    def finish(self, state: Path) -> None:
        (state / JOURNAL).unlink()
        tasks.sync_directory(state)

    def compensate(self, stack: Stack) -> None:
        """Never kill a migration, replay an old writer, or downgrade a database."""
        state = stack.base / "state"
        current = stack.host.project()
        db = check_running([c for c in current if c.service == "db"], {"db"})["db"]
        if db.id != self.database:
            raise ReleaseError("Database changed during release recovery")
        stack.check_storage(db)
        for container in current:
            if not container.stopped and (container.transient or container.service not in SERVICES):
                raise ReleaseError("Inspect running one-off or orphan before recovery")
        tasks.pause(state)
        if self.stage in START_STEPS:
            stack.compose("stop", *sorted(SERVICES - {"db"}), timeout=360)
        frozen(stack, self.database)
        if self.stage == "receipt":
            if self.previous is None:
                (state / "release.env").unlink(missing_ok=True)
            else:
                write_journal(state / "release.env", self.previous)
        self.finish(state)


def recover(stack: Stack) -> None:
    state = stack.base / "state"
    if not pending(state):
        # A repeated request must never stop an already completed deployment.
        frozen(stack)
        return
    attempt = Attempt.load(state, stack.revision)
    print(f"RECOVERY_STAGE={attempt.stage}", flush=True)
    attempt.compensate(stack)
