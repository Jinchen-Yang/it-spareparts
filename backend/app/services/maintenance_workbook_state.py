"""Shared concurrency state for maintenance project workbooks."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from sqlalchemy import event, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, SessionTransaction

from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState


_REVISION_BUMPS_KEY = "_maintenance_workbook_revision_bumps"


class _RevisionBumps:
    """Mirror the database savepoints on this transaction's connection.

    Session rollback events alone miss nested transaction close() and
    connection-level savepoints. A savepoint remembers the length of the
    ordered set, so releasing an inner one still permits an outer rollback.
    """

    def __init__(self, connection: Connection):
        self.connection = connection
        self.projects: dict[str, None] = {}
        self.checkpoints: list[int] = []
        event.listen(connection, "savepoint", self.savepoint)
        event.listen(connection, "release_savepoint", self.release)
        event.listen(connection, "rollback_savepoint", self.rollback)

    def savepoint(self, connection, name):
        self.checkpoints.append(len(self.projects))

    def release(self, connection, name, context):
        if self.checkpoints:
            self.checkpoints.pop()

    def rollback(self, connection, name, context):
        # A savepoint already open at the first bump predates every marker.
        retained = self.checkpoints.pop() if self.checkpoints else 0
        while len(self.projects) > retained:
            self.projects.popitem()

    def detach(self):
        event.remove(self.connection, "savepoint", self.savepoint)
        event.remove(self.connection, "release_savepoint", self.release)
        event.remove(self.connection, "rollback_savepoint", self.rollback)


def _clear_finished_revision_bumps(
    db: Session,
    transaction: SessionTransaction,
) -> None:
    registry = db.info.get(_REVISION_BUMPS_KEY)
    if registry is not None and registry[0] is transaction:
        registry[1].detach()
        db.info.pop(_REVISION_BUMPS_KEY, None)


def _workbook_data_version(project_id: str, revision: int) -> str:
    return hashlib.sha256(f"{project_id}:{revision}".encode("utf-8")).hexdigest()


def get_or_create_workbook_state(
    db: Session,
    *,
    project_id: str,
    lock: bool = False,
) -> MaintenanceProjectWorkbookState:
    """Return the project concurrency row, creating revision zero idempotently."""

    db.execute(
        insert(MaintenanceProjectWorkbookState)
        .values(
            project_id=project_id,
            revision=0,
            data_version=_workbook_data_version(project_id, 0),
        )
        .on_conflict_do_nothing(index_elements=["project_id"])
    )
    statement = select(MaintenanceProjectWorkbookState).where(
        MaintenanceProjectWorkbookState.project_id == project_id
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return db.execute(statement).scalar_one()


def lock_workbook_states(
    db: Session,
    *,
    project_ids: Iterable[str | None],
) -> dict[str, MaintenanceProjectWorkbookState]:
    """Create and lock project workbook states in one canonical order.

    Callers must invoke this before locking project/order/assignment/detail
    facts.  Lock one row at a time: ``ORDER BY`` on a multi-row ``FOR UPDATE``
    query does not itself guarantee the physical row-lock acquisition order.
    """

    states: dict[str, MaintenanceProjectWorkbookState] = {}
    for project_id in sorted(
        {str(value).strip() for value in project_ids if str(value or "").strip()}
    ):
        states[project_id] = get_or_create_workbook_state(
            db,
            project_id=project_id,
            lock=True,
        )
    return states


def bump_workbook_revision(
    db: Session,
    *,
    project_id: str,
) -> MaintenanceProjectWorkbookState:
    """Bump once inside the caller's transaction after an operating-fact write."""

    state = get_or_create_workbook_state(db, project_id=project_id, lock=True)
    return bump_locked_workbook_revision(db, state=state)


def bump_locked_workbook_revision(
    db: Session,
    *,
    state: MaintenanceProjectWorkbookState,
) -> MaintenanceProjectWorkbookState:
    """Bump a locked state at most once per root Session transaction.

    A savepoint rollback discards just the bumps it undoes. Releasing it
    keeps the markers for the rest of the root transaction.
    """

    transaction = db.get_transaction()
    registry = db.info.get(_REVISION_BUMPS_KEY)
    if registry is None or registry[0] is not transaction:
        registry = (transaction, _RevisionBumps(db.connection()))
        db.info[_REVISION_BUMPS_KEY] = registry
        if not event.contains(db, "after_transaction_end", _clear_finished_revision_bumps):
            event.listen(db, "after_transaction_end", _clear_finished_revision_bumps)
    bumped_project_ids = registry[1].projects
    if state.project_id in bumped_project_ids:
        return state

    state.revision += 1
    state.data_version = _workbook_data_version(state.project_id, state.revision)
    db.flush()
    bumped_project_ids[state.project_id] = None
    return state
