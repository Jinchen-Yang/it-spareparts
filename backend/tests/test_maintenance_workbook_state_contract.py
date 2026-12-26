"""工作簿状态的 PostgreSQL 契约，覆盖锁序、根事务去重与调用方提交。"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from sqlalchemy import event, select, text

from app.db import SessionLocal
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.services import maintenance_project_operations as operations
from app.services import maintenance_workbook_state as workbook_state


def test_operations_reexports_the_shared_state_functions():
    for name in (
        "_workbook_data_version", "get_or_create_workbook_state", "lock_workbook_states",
        "bump_workbook_revision", "bump_locked_workbook_revision",
    ):
        assert getattr(operations, name) is getattr(workbook_state, name)


def _projects(db, *project_ids):
    db.add_all([
        MaintenanceProject(
            project_id=project_id,
            project_code=project_id,
            display_name=project_id,
            lifecycle_status="ongoing",
        )
        for project_id in project_ids
    ])
    db.commit()


def _stored(db, project_id):
    # 直接读取数据库列，避免 identity map 掩盖尚未 flush 的修改。
    return db.connection().execute(
        select(
            MaintenanceProjectWorkbookState.revision,
            MaintenanceProjectWorkbookState.data_version,
        ).where(MaintenanceProjectWorkbookState.project_id == project_id)
    ).one_or_none()


def test_get_or_create_is_idempotent_and_preserves_existing_state(db):
    project_id = "state-existing"
    _projects(db, project_id)

    state = operations.get_or_create_workbook_state(db, project_id=project_id)
    assert state.revision == 0
    assert state.data_version == "3922ad7b65b00223fa9632a760ecbeed59b9942bde2535ecfacb50297a288fae"

    operations.bump_locked_workbook_revision(db, state=state)
    state.last_export_id = "existing-export"
    state.expense_ready_through = date(2026, 12, 1)
    db.commit()

    for lock in (False, True, False):
        again = operations.get_or_create_workbook_state(
            db, project_id=project_id, lock=lock,
        )
        assert again is state
        assert again.revision == 1
        assert again.data_version == "1915e4a5ea6587412abb40c6427884cec406f2c1fe9fb5e72884c08c61de8425"
        assert again.last_export_id == "existing-export"
        assert again.expense_ready_through == date(2026, 12, 1)
    assert db.scalars(select(MaintenanceProjectWorkbookState)).all() == [state]


def test_concurrent_creators_return_one_revision_zero_state(db):
    project_id = "state-concurrent-create"
    _projects(db, project_id)
    ready = threading.Barrier(2)

    def create_state():
        with SessionLocal() as writer:
            writer.execute(text("SET LOCAL lock_timeout = '5s'"))
            writer.execute(text("SET LOCAL statement_timeout = '10s'"))
            ready.wait(timeout=10)
            state = operations.get_or_create_workbook_state(
                writer, project_id=project_id, lock=True,
            )
            result = (state.project_id, state.revision, state.data_version)
            writer.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(create_state) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]

    expected = (project_id, 0, operations._workbook_data_version(project_id, 0))
    assert results == [expected, expected]
    assert len(db.scalars(select(MaintenanceProjectWorkbookState)).all()) == 1


def test_lock_states_normalizes_deduplicates_and_locks_one_project_at_a_time(db):
    project_ids = ["state-lock-a", "state-lock-b", "state-lock-c"]
    _projects(db, *project_ids)
    connection = db.connection()
    transaction = db.get_transaction()
    locked_ids = []

    def observe_locks(_conn, _cursor, statement, _parameters, context, _many):
        normalized = " ".join(statement.lower().split())
        if "from maintenance_project_workbook_state" in normalized and "for update" in normalized:
            # 每条 FOR UPDATE 只能针对一个项目，实际发给 PostgreSQL 的顺序必须有序。
            locked_ids.append(tuple(context.compiled_parameters[0].values()))

    event.listen(connection, "before_cursor_execute", observe_locks)
    try:
        states = operations.lock_workbook_states(
            db,
            project_ids=[
                " state-lock-c ", None, "", "  ", "state-lock-a",
                "state-lock-b", "state-lock-c",
            ],
        )
        assert operations.lock_workbook_states(db, project_ids=[None, "", " "]) == {}
    finally:
        event.remove(connection, "before_cursor_execute", observe_locks)

    assert list(states) == project_ids
    assert db.get_transaction() is transaction
    assert locked_ids == [(project_id,) for project_id in project_ids]
    assert all(state.revision == 0 for state in states.values())


def test_bump_entry_points_share_registry_flush_and_leave_commit_to_caller(db):
    project_ids = ["state-bump-a", "state-bump-b"]
    _projects(db, *project_ids)
    operations.lock_workbook_states(db, project_ids=project_ids)
    db.commit()

    states = operations.lock_workbook_states(db, project_ids=reversed(project_ids))
    transaction = db.get_transaction()
    commits = []
    record_commit = commits.append
    event.listen(db, "before_commit", record_commit)
    try:
        assert operations.bump_workbook_revision(db, project_id=project_ids[0]) is states[project_ids[0]]
        for project_id in project_ids:
            state = states[project_id]
            assert workbook_state.bump_locked_workbook_revision(db, state=state) is state
            assert operations.bump_workbook_revision(db, project_id=project_id) is state
            assert _stored(db, project_id) == (
                1, operations._workbook_data_version(project_id, 1),
            )
        assert db.get_transaction() is transaction
        assert commits == []
        with SessionLocal() as reader:
            assert [_stored(reader, project_id).revision for project_id in project_ids] == [0, 0]
    finally:
        event.remove(db, "before_commit", record_commit)

    db.rollback()
    assert [_stored(db, project_id).revision for project_id in project_ids] == [0, 0]


@pytest.mark.parametrize("finish", ["commit", "rollback"])
def test_same_session_can_bump_again_in_next_root_transaction(db, finish):
    project_id = "state-next-transaction"
    _projects(db, project_id)
    operations.get_or_create_workbook_state(db, project_id=project_id)
    db.commit()

    operations.bump_workbook_revision(db, project_id=project_id)
    first_transaction = db.get_transaction()
    getattr(db, finish)()

    state = operations.bump_workbook_revision(db, project_id=project_id)
    assert db.get_transaction() is not first_transaction
    expected = 2 if finish == "commit" else 1
    assert _stored(db, project_id) == (
        expected, operations._workbook_data_version(project_id, expected),
    )
    assert operations.bump_locked_workbook_revision(db, state=state).revision == expected
    db.commit()
    with SessionLocal() as reader:
        assert _stored(reader, project_id).revision == expected


def test_creation_and_bump_roll_back_with_caller_transaction(db):
    project_id = "state-create-rollback"
    _projects(db, project_id)
    operations.bump_workbook_revision(db, project_id=project_id)
    assert _stored(db, project_id).revision == 1
    with SessionLocal() as reader:
        assert _stored(reader, project_id) is None

    db.rollback()
    assert _stored(db, project_id) is None
    recreated = operations.get_or_create_workbook_state(db, project_id=project_id)
    assert recreated.revision == 0
    assert recreated.data_version == operations._workbook_data_version(project_id, 0)


@pytest.mark.parametrize("first_in_savepoint", [False, True])
def test_released_savepoint_shares_root_transaction_bump(db, first_in_savepoint):
    project_id = "state-savepoint-release"
    _projects(db, project_id)
    operations.get_or_create_workbook_state(db, project_id=project_id)
    db.commit()

    state = operations.get_or_create_workbook_state(db, project_id=project_id, lock=True)
    transaction = db.get_transaction()
    if not first_in_savepoint:
        operations.bump_locked_workbook_revision(db, state=state)
    with db.begin_nested():
        assert db.get_transaction() is transaction
        operations.bump_workbook_revision(db, project_id=project_id)
    operations.bump_locked_workbook_revision(db, state=state)
    assert _stored(db, project_id).revision == 1
    assert db.get_transaction() is transaction
    db.commit()
    with SessionLocal() as reader:
        assert _stored(reader, project_id).revision == 1
