"""工作簿状态的 PostgreSQL 契约，覆盖锁序、根事务去重与调用方提交。"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from sqlalchemy import event, select, text

from app.db import SessionLocal
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectAuditLog
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.services import maintenance_project_catalog as catalog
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


@pytest.mark.parametrize("lock_entry", ["get_or_create", "lock_states"])
def test_locking_refreshes_cached_state_after_another_session_bumps(db, lock_entry):
    project_id = "state-stale-reader"
    _projects(db, project_id)
    operations.get_or_create_workbook_state(db, project_id=project_id)
    db.commit()

    cached = db.get(MaintenanceProjectWorkbookState, project_id)
    assert cached.revision == 0
    transaction = db.get_transaction()
    with SessionLocal() as writer:
        assert operations.bump_workbook_revision(writer, project_id=project_id).revision == 1
        writer.commit()
    assert cached.revision == 0

    if lock_entry == "get_or_create":
        locked = operations.get_or_create_workbook_state(db, project_id=project_id, lock=True)
    else:
        locked = operations.lock_workbook_states(db, project_ids=[project_id])[project_id]
    assert db.get_transaction() is transaction
    assert locked.revision == 1
    operations.bump_locked_workbook_revision(db, state=locked)
    db.commit()

    with SessionLocal() as reader:
        assert _stored(reader, project_id) == (
            2, operations._workbook_data_version(project_id, 2),
        )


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
    point = db.begin_nested()
    assert db.get_transaction() is transaction
    operations.bump_workbook_revision(db, project_id=project_id)
    point.commit()
    assert db.get_nested_transaction() is None
    operations.bump_locked_workbook_revision(db, state=state)
    assert _stored(db, project_id).revision == 1
    assert db.get_transaction() is transaction
    db.commit()
    with SessionLocal() as reader:
        assert _stored(reader, project_id).revision == 1


def _edit_project_note(db, project_id, version, note):
    result = catalog.update_project(
        db, project_id=project_id, version=version,
        updates={"project_note": note}, reason="保存点回归", operated_by="state-test",
    )
    assert result["version"] == version + 1


@pytest.mark.parametrize("scope", [
    "root", "savepoint", "nested_savepoint", "savepoint_close", "connection_savepoint",
])
def test_catalog_edit_after_rollback_advances_workbook_revision(db, scope):
    project_id = "state-catalog-retry"
    _projects(db, project_id)
    initial = operations.get_or_create_workbook_state(db, project_id=project_id)
    initial_token = initial.data_version
    db.commit()

    operations.lock_workbook_states(db, project_ids=[project_id])
    root = db.get_transaction()
    if scope == "root":
        point = root
    elif scope == "connection_savepoint":
        point = db.connection().begin_nested()
    else:
        point = db.begin_nested()
    inner = db.begin_nested() if scope == "nested_savepoint" else None
    _edit_project_note(db, project_id, 1, "discarded")
    assert _stored(db, project_id).revision == 1
    if inner is not None:
        inner.commit()
    if scope == "savepoint_close":
        point.close()
    else:
        point.rollback()

    assert db.get_transaction() is (None if scope == "root" else root)
    assert _stored(db, project_id) == (0, initial_token)
    # Connection 保存点回滚不管理 ORM 缓存；清理后重试仍须正确推进版本。
    db.expire_all()
    project = db.get(MaintenanceProject, project_id)
    assert (project.project_note, project.version) == (None, 1)
    _edit_project_note(db, project_id, 1, "committed")
    db.commit()

    with SessionLocal() as reader:
        project = reader.get(MaintenanceProject, project_id)
        assert (project.project_note, project.version) == ("committed", 2)
        audits = reader.scalars(select(MaintenanceProjectAuditLog).where(
            MaintenanceProjectAuditLog.project_id == project_id,
        )).all()
        assert [audit.after_json["project_note"] for audit in audits] == ["committed"]
        current = _stored(reader, project_id)
        assert current.revision == 1
        assert current.data_version != initial_token


@pytest.mark.parametrize("readiness_first", [True, False])
def test_expense_readiness_and_catalog_edit_share_one_root_bump(db, readiness_first):
    project_id = "state-readiness-catalog"
    ready_through = date(2025, 1, 1)
    _projects(db, project_id)
    operations.get_or_create_workbook_state(db, project_id=project_id)
    db.commit()

    def mark_ready():
        assert operations.mark_expense_readiness(
            db, project_id=project_id, ready_through=ready_through,
            reason="费用水位与备注组合回归", operated_by="state-test",
        )

    operations.lock_workbook_states(db, project_ids=[project_id])
    root = db.get_transaction()
    if readiness_first:
        mark_ready()
    _edit_project_note(db, project_id, 1, "committed")
    if not readiness_first:
        mark_ready()
    assert db.get_transaction() is root
    db.commit()

    with SessionLocal() as reader:
        project = reader.get(MaintenanceProject, project_id)
        assert (project.project_note, project.version) == ("committed", 2)
        state = reader.get(MaintenanceProjectWorkbookState, project_id)
        assert state.expense_ready_through == ready_through
        assert (state.revision, state.data_version) == (
            1, operations._workbook_data_version(project_id, 1),
        )


@pytest.mark.parametrize("release_inner", [False, True])
def test_savepoint_rollback_preserves_root_bump_and_allows_other_project_retry(db, release_inner):
    root_project, retry_project = "state-root-bump", "state-other-retry"
    project_ids = [root_project, retry_project]
    _projects(db, *project_ids)
    states = operations.lock_workbook_states(db, project_ids=project_ids)
    initial_tokens = {project_id: state.data_version for project_id, state in states.items()}
    db.commit()

    operations.lock_workbook_states(db, project_ids=project_ids)
    root = db.get_transaction()
    _edit_project_note(db, root_project, 1, "root-kept")
    point = db.begin_nested()
    inner = db.begin_nested() if release_inner else None
    _edit_project_note(db, root_project, 2, "discarded-root-edit")
    _edit_project_note(db, retry_project, 1, "discarded-other-edit")
    assert [_stored(db, project_id).revision for project_id in project_ids] == [1, 1]
    if inner is not None:
        inner.commit()
    point.rollback()

    assert db.get_transaction() is root
    assert [_stored(db, project_id).revision for project_id in project_ids] == [1, 0]
    kept = db.get(MaintenanceProject, root_project)
    reverted = db.get(MaintenanceProject, retry_project)
    assert (kept.project_note, kept.version) == ("root-kept", 2)
    assert (reverted.project_note, reverted.version) == (None, 1)
    _edit_project_note(db, root_project, 2, "root-final")
    _edit_project_note(db, retry_project, 1, "retry-final")
    db.commit()

    with SessionLocal() as reader:
        for project_id, note, version, expected_notes in (
            (root_project, "root-final", 3, ["root-kept", "root-final"]),
            (retry_project, "retry-final", 2, ["retry-final"]),
        ):
            project = reader.get(MaintenanceProject, project_id)
            assert (project.project_note, project.version) == (note, version)
            audits = reader.scalars(select(MaintenanceProjectAuditLog).where(
                MaintenanceProjectAuditLog.project_id == project_id,
            )).all()
            notes = [audit.after_json["project_note"] for audit in audits]
            assert sorted(notes) == sorted(expected_notes)
            current = _stored(reader, project_id)
            assert current.revision == 1
            assert current.data_version != initial_tokens[project_id]
