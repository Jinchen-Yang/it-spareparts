"""Shared concurrency state for maintenance project workbooks."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from sqlalchemy import event, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, SessionTransaction

from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState


_REVISION_BUMPS_KEY = "_maintenance_workbook_revision_bumps"


def _discard_rolled_back_revision_bumps(
    db: Session,
    transaction: SessionTransaction,
) -> None:
    registry = db.info.get(_REVISION_BUMPS_KEY)
    if registry is None:
        return
    bumps = registry[1]
    for project_id, origin in list(bumps.items()):
        # A released inner savepoint still belongs to its outer savepoint;
        # rolling that outer savepoint back also undoes the inner bump.
        current = origin
        while current is not None:
            if current is transaction:
                del bumps[project_id]
                break
            current = current.parent


def _clear_finished_revision_bumps(
    db: Session,
    transaction: SessionTransaction,
) -> None:
    registry = db.info.get(_REVISION_BUMPS_KEY)
    if registry is not None and registry[0] is transaction:
        # Do not retain a finished root transaction and its savepoint chain
        # in a long-lived Session after either commit or rollback.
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

    Each first bump records its enclosing savepoint (or root transaction).
    A savepoint rollback discards just the bumps it undoes; releasing it keeps
    the markers for the rest of the root transaction.
    """

    transaction = db.get_transaction()
    registry = db.info.get(_REVISION_BUMPS_KEY)
    if registry is None or registry[0] is not transaction:
        registry = (transaction, {})
        db.info[_REVISION_BUMPS_KEY] = registry
        # Attach each handler once per Session. Neither captures the Session.
        if not event.contains(db, "after_soft_rollback", _discard_rolled_back_revision_bumps):
            event.listen(db, "after_soft_rollback", _discard_rolled_back_revision_bumps)
        if not event.contains(db, "after_transaction_end", _clear_finished_revision_bumps):
            event.listen(db, "after_transaction_end", _clear_finished_revision_bumps)
    bumped_project_ids = registry[1]
    if state.project_id in bumped_project_ids:
        return state

    state.revision += 1
    state.data_version = _workbook_data_version(state.project_id, state.revision)
    db.flush()
    bumped_project_ids[state.project_id] = db.get_nested_transaction() or transaction
    return state
