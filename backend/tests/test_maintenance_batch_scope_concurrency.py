"""真实 HTTP 批传在数据库等待后必须以当前项目权限决定写入和回执。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app import config
from app.api.maintenance_project_scope import resolve_visible_project_ids
from app.db import SessionLocal, engine
from app.models.maintenance import FProjectExpense
from app.models.maintenance_project import (
    MaintenanceProjectContract as Contract,
    MaintenanceProjectUserAssignment as Assignment,
)
from app.models.maintenance_project_operations import (
    MaintenanceProjectExpenseAttribution,
    MaintenanceProjectWorkbookState as WorkbookState,
)
from app.models.system import SysAuditLog, SysImportBatch, SysRawFile, SysUser
from app.services import maintenance_bulk_import as bulk
from app.services import maintenance_project_assignments as assignments
from app.services import maintenance_project_operations as operations
from app.services.maintenance_repair_orders import account_context
from tests.boss_board_helpers import client_for
from tests.test_maintenance_analytics import _project
from tests.test_maintenance_batch_mixed_concurrency import setup_files
from tests.test_maintenance_bulk_import import _ordinary_sales_workbook
from tests.test_maintenance_bulk_lock_order import _business_snapshot
from tests.test_maintenance_receipt_ledger_import import ORDER_NO


BASE = "/api/maintenance/project-batch-transfer"


def _until(predicate, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return True
        sleep(0.01)
    return False


def _case(db, tmp_path):
    sales, payment, _ = setup_files(db, tmp_path, same=False)
    project_id = db.scalar(select(Contract.project_id).where(Contract.contract_no == ORDER_NO))
    overrides = dict.fromkeys((
        "page_maintenance", "page_maintenance_beta", "data_purchase_cost",
        "data_profit", "action_maintenance_ledger_import",
    ), True)
    client = client_for(db, username="batch-scope-owner", overrides=overrides)
    account = db.scalar(select(SysUser).where(SysUser.username == "batch-scope-owner"))
    ctx, account_id = account_context(account), account.id
    assignment_id = str(uuid4())
    db.add(Assignment(
        assignment_id=assignment_id, project_id=project_id, user_id=account_id,
        responsibility_type="primary_manager", assigned_by="test",
        assignment_reason="批传并发权限测试", version=1,
    ))
    db.commit()
    assert resolve_visible_project_ids(db, ctx) == {project_id}
    db.commit()
    return client, ctx, account_id, assignment_id, project_id, sales, payment


def _preview(client, files):
    response = client.post(BASE + "/preview", files=[("files", file) for file in files])
    assert response.status_code == 200, response.text
    preview = response.json()
    assert len(preview["rows"]) == len(files)
    assert all(row["row_status"] == "ready" for row in preview["rows"])
    data = {key: preview[key] for key in ("preview_token", "data_version", "payload_hash")}
    data["row_keys"] = [row["row_key"] for row in preview["rows"]]
    return int(preview["preview_id"]), data


def _wait_for_request(observer, future, holder_pid, *, table=None, global_lock=False):
    """确认 HTTP 的数据库连接正在等待指定持锁者，禁止用线程启动代替锁证据。"""
    found = {}

    def blocked():
        statement = (
            "SELECT pid FROM pg_stat_activity WHERE datname=current_database() "
            "AND :holder=ANY(pg_blocking_pids(pid))"
        )
        params = {"holder": holder_pid}
        if table is not None:
            statement += " AND query ILIKE :table"
            params["table"] = f"%{table}%"
        pid = observer.scalar(text(statement), params)
        if pid is None:
            return False
        if global_lock and not observer.scalar(text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid AND NOT granted "
            "AND locktype='advisory' AND objsubid=1 "
            "AND (classid::bigint << 32) + objid::bigint=:key)"
        ), {"pid": pid, "key": config.DATA_CHANGE_ADVISORY_LOCK_KEY}):
            return False
        found["pid"] = pid
        return True

    assert _until(lambda: blocked() or future.done()), "HTTP 未进入预期的真实数据库等待"
    if future.done():
        response = future.result()
        pytest.fail(f"HTTP 在预期锁等待前结束：{response.status_code} {response.text}")
    assert "pid" in found
    return found["pid"]


def _archive(session, assignment_id, *, commit=True):
    assert assignments.archive_primary_manager(
        session, assignment_id=assignment_id, version=1,
        reason="应用等待期间撤销项目权限", operated_by="scope-manager",
    )
    if commit:
        session.commit()


def _snapshot(session, batch_id):
    session.flush()
    session.expire_all()
    batch = session.get(SysImportBatch, batch_id)
    return {
        **_business_snapshot(session),
        "batch": (batch.status, batch.rows_inserted, dict(batch.report_json or {})),
        "raw_files": session.scalar(select(func.count()).select_from(SysRawFile).where(
            SysRawFile.batch_id == batch_id,
        )),
        "success_audits": session.scalar(select(func.count()).select_from(SysAuditLog).where(
            SysAuditLog.entity_type == "maintenance_bulk_import",
            SysAuditLog.entity_id == batch_id, SysAuditLog.action == "apply",
        )),
    }


def _assert_denied(response, batch_id, before):
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "permission_denied"
    with SessionLocal() as fresh:
        assert _snapshot(fresh, batch_id) == before
        batch = fresh.get(SysImportBatch, batch_id)
        assert batch.status == "processing" and batch.rows_inserted == 0
        assert not batch.report_json.get("result")
        assert not batch.report_json.get("selection_hash")
        assert before["receipts"] == before["collections"] == before["raw_files"] == 0
        assert before["success_audits"] == 0


@pytest.mark.parametrize("first", ["receipt", "sales"])
def test_mixed_apply_rechecks_committed_revocation_after_global_wait(db, tmp_path, first):
    client, ctx, _, assignment_id, project_id, sales, payment = _case(db, tmp_path)
    files = [payment, sales] if first == "receipt" else [sales, payment]
    batch_id, payload = _preview(client, files)

    def revoke():
        with SessionLocal() as changing:
            changing.execute(text("SET LOCAL lock_timeout='8s'"))
            _archive(changing, assignment_id)

    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=2) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        holder.execute(select(func.pg_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY)))
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            _wait_for_request(observer, request, holder_pid, global_lock=True)
            change = pool.submit(revoke)
            # 撤权必须在 G 放锁前提交；旧的反向等待不是可接受的另一种结果。
            assert _until(change.done), "撤权被等待 G 的应用阻塞，未能先行提交"
            change.result()
            with SessionLocal() as fresh:
                assert resolve_visible_project_ids(fresh, ctx) == set()
                before = _snapshot(fresh, batch_id)
                assert fresh.scalar(select(Contract.amount_inc_tax).where(
                    Contract.project_id == project_id, Contract.contract_no == ORDER_NO,
                )) == 100000
            assert not request.done(), "G 未释放前应用不得完成"
        finally:
            holder.rollback()
        response = request.result(timeout=20)
    _assert_denied(response, batch_id, before)
    fresh_preview = client.post(BASE + "/preview", files=[("files", file) for file in files])
    assert fresh_preview.status_code == 403, fresh_preview.text


def test_receipt_apply_rechecks_revocation_after_workbook_state_wait(db, tmp_path):
    client, ctx, _, assignment_id, project_id, _, payment = _case(db, tmp_path)
    batch_id, payload = _preview(client, [payment])
    with SessionLocal() as changing, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        holder_pid = changing.scalar(text("SELECT pg_backend_pid()"))
        operations.lock_workbook_states(changing, project_ids=[project_id])
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            _wait_for_request(
                observer, request, holder_pid, table="maintenance_project_workbook_state",
            )
            _archive(changing, assignment_id, commit=False)
            # 仍持状态锁时记录撤权后的事实/版本；应用尚不可能越过等待。
            before = _snapshot(changing, batch_id)
            changing.commit()
        finally:
            changing.rollback()
        response = request.result(timeout=20)
    with SessionLocal() as fresh:
        assert resolve_visible_project_ids(fresh, ctx) == set()
    _assert_denied(response, batch_id, before)


def test_success_replay_rechecks_restored_scope_after_batch_row_wait(db, tmp_path):
    client, ctx, account_id, assignment_id, project_id, _, payment = _case(db, tmp_path)
    batch_id, payload = _preview(client, [payment])
    original = client.post(BASE + "/apply", json=payload)
    assert original.status_code == 200, original.text
    assert original.json()["applied"] == 1
    with SessionLocal() as changing:
        _archive(changing, assignment_id)
        assert resolve_visible_project_ids(changing, ctx) == set()

    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        holder.execute(select(SysImportBatch.id).where(SysImportBatch.id == batch_id).with_for_update())
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            _wait_for_request(observer, request, holder_pid, table="sys_import_batch")
            with SessionLocal() as granting:
                assert assignments.assign_primary_manager(
                    granting, project_id=project_id, user_id=account_id,
                    expected_assignment_id=None, expected_assignment_version=None,
                    reason="重放等待期间恢复项目权限", operated_by="scope-manager",
                )
                granting.commit()
                assert resolve_visible_project_ids(granting, ctx) == {project_id}
                before = _snapshot(granting, batch_id)
            assert not request.done(), "批次行锁释放前重放不得完成"
        finally:
            holder.rollback()
        replay = request.result(timeout=20)
    assert replay.status_code == 200, replay.text
    assert replay.json() == original.json()
    with SessionLocal() as fresh:
        assert _snapshot(fresh, batch_id) == before


@pytest.mark.parametrize("first", ["receipt", "sales"])
def test_authorized_mixed_apply_holds_scope_through_commit_then_denies_replay(
    db, tmp_path, first,
):
    client, ctx, _, assignment_id, project_id, sales, payment = _case(db, tmp_path)
    files = [payment, sales] if first == "receipt" else [sales, payment]
    batch_id, payload = _preview(client, files)
    pids = {}

    def revoke():
        with SessionLocal() as changing:
            changing.execute(text("SET LOCAL lock_timeout='8s'"))
            pids["revoke"] = changing.scalar(text("SELECT pg_backend_pid()"))
            _archive(changing, assignment_id)

    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=2) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        # 原件登记与全部事实同事务提交。只阻塞末尾原件登记，不替换写入或鉴权函数。
        holder.execute(text("LOCK TABLE sys_raw_file IN SHARE MODE"))
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            request_pid = _wait_for_request(observer, request, holder_pid, table="sys_raw_file")
            change = pool.submit(revoke)

            def revocation_waits_for_apply():
                return "revoke" in pids and observer.scalar(text(
                    "SELECT :holder=ANY(pg_blocking_pids(:waiter))"
                ), {"holder": request_pid, "waiter": pids["revoke"]})

            assert _until(lambda: revocation_waits_for_apply() or change.done())
            if change.done():
                change.result()
                pytest.fail("已取得项目保护的应用提交前，撤权不得完成")
            assert revocation_waits_for_apply(), "撤权必须真实等待应用持有的项目保护"
            assert not request.done()
            with SessionLocal() as fresh:
                assert resolve_visible_project_ids(fresh, ctx) == {project_id}
        finally:
            holder.rollback()
        response = request.result(timeout=20)
        change.result(timeout=20)

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "done" and result["applied"] == 2
    assert len(result["rows"]) == 2
    assert {row["project_id"] for row in result["rows"]} == {project_id}
    with SessionLocal() as fresh:
        assert resolve_visible_project_ids(fresh, ctx) == set()
        before = _snapshot(fresh, batch_id)
        assert before["receipts"] == before["collections"] == before["success_audits"] == 1
        assert before["raw_files"] == 2
        assert before["batch"][0:2] == ("success", 2)
        assert before["batch"][2]["result"] == result
        assert str(fresh.scalar(select(Contract.amount_inc_tax).where(
            Contract.project_id == project_id, Contract.contract_no == ORDER_NO,
        ))) == "113.00"

    replay = client.post(BASE + "/apply", json=payload)
    assert replay.status_code == 403, replay.text
    assert replay.json()["detail"]["code"] == "permission_denied"
    with SessionLocal() as fresh:
        assert _snapshot(fresh, batch_id) == before


@pytest.mark.parametrize("account_change", ["disable", "token-version"])
def test_authorized_batch_blocks_account_revocation_until_commit(db, tmp_path, account_change):
    client, _, account_id, _, project_id, sales, payment = _case(db, tmp_path)
    # 先提交 state，让独立连接可用 NOWAIT 精确证明应用已持有其行锁。
    operations.lock_workbook_states(db, project_ids=[project_id])
    initial_token_version = db.get(SysUser, account_id).token_version
    db.commit()
    batch_id, payload = _preview(client, [payment, sales])
    pids = {}

    def revoke_account():
        with SessionLocal() as changing:
            changing.execute(text("SET LOCAL lock_timeout='8s'"))
            pids["account"] = changing.scalar(text("SELECT pg_backend_pid()"))
            statement = (
                "UPDATE sys_user SET is_active=false WHERE id=:account_id"
                if account_change == "disable" else
                "UPDATE sys_user SET token_version=token_version+1 WHERE id=:account_id"
            )
            assert changing.execute(text(statement), {"account_id": account_id}).rowcount == 1
            changing.commit()

    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=2) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        holder.execute(text("LOCK TABLE sys_raw_file IN SHARE MODE"))
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            request_pid = _wait_for_request(observer, request, holder_pid, table="sys_raw_file")
            with SessionLocal() as probe:
                with pytest.raises(DBAPIError) as locked:
                    probe.execute(select(WorkbookState.project_id).where(
                        WorkbookState.project_id == project_id,
                    ).with_for_update(nowait=True)).all()
                assert locked.value.orig.sqlstate == "55P03"

            change = pool.submit(revoke_account)

            def account_update_waits_for_apply():
                return "account" in pids and observer.scalar(text(
                    "SELECT :holder=ANY(pg_blocking_pids(:waiter))"
                ), {"holder": request_pid, "waiter": pids["account"]})

            assert _until(lambda: account_update_waits_for_apply() or change.done())
            if change.done():
                change.result()
                pytest.fail("批传已获授权但尚未提交，实名账号撤销不应先行提交")
            assert account_update_waits_for_apply(), "账号更新必须真实等待批传持有的账号保护"
            assert not request.done()
            with SessionLocal() as fresh:
                account = fresh.get(SysUser, account_id)
                assert account.is_active and account.token_version == initial_token_version
        finally:
            holder.rollback()
        response = request.result(timeout=20)
        change.result(timeout=20)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "done" and response.json()["applied"] == 2
    with SessionLocal() as fresh:
        account = fresh.get(SysUser, account_id)
        assert account.is_active == (account_change != "disable")
        assert account.token_version == initial_token_version + int(account_change == "token-version")
        before = _snapshot(fresh, batch_id)
        assert before["receipts"] == before["collections"] == before["success_audits"] == 1
        assert before["raw_files"] == 2
        assert before["batch"][2]["result"] == response.json()
    replay = client.post(BASE + "/apply", json=payload)
    assert replay.status_code == 401, replay.text
    with SessionLocal() as fresh:
        assert _snapshot(fresh, batch_id) == before


def _cross_batch_replay_case(db, tmp_path):
    client, ctx, account_id, assignment_id, project_id, _, payment = _case(db, tmp_path)
    first_id, first_payload = _preview(client, [payment])
    second_id, second_payload = _preview(client, [payment])
    assert first_id != second_id
    assert first_payload["payload_hash"] == second_payload["payload_hash"]
    assert first_payload["row_keys"] == second_payload["row_keys"]
    original = client.post(BASE + "/apply", json=first_payload)
    assert original.status_code == 200, original.text
    assert original.json()["applied"] == 1
    selection_hash = db.get(SysImportBatch, first_id).report_json["selection_hash"]
    db.commit()
    return (
        client, ctx, account_id, assignment_id, project_id,
        first_id, second_id, second_payload, original.json(), selection_hash,
    )


@pytest.mark.parametrize("change", ["manager", "token-version", "disable"])
def test_cross_batch_replay_rechecks_scope_and_account_after_selection_wait(db, tmp_path, change):
    (
        client, ctx, account_id, assignment_id, _,
        first_id, second_id, payload, original, selection_hash,
    ) = _cross_batch_replay_case(db, tmp_path)
    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        bulk._advisory_lock(holder, f"maintenance-transfer-apply:{selection_hash}")
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            _wait_for_request(observer, request, holder_pid, table="pg_advisory_xact_lock")
            with SessionLocal() as changing:
                changing.execute(text("SET LOCAL lock_timeout='5s'"))
                if change == "manager":
                    _archive(changing, assignment_id)
                    assert resolve_visible_project_ids(changing, ctx) == set()
                else:
                    account = changing.get(SysUser, account_id)
                    if change == "token-version":
                        account.token_version += 1
                    else:
                        account.is_active = False
                    changing.commit()
                before = {batch_id: _snapshot(changing, batch_id)
                          for batch_id in (first_id, second_id)}
            assert not request.done(), "选择锁释放前跨批重放不得完成"
        finally:
            holder.rollback()
        response = request.result(timeout=20)

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "permission_denied"
    with SessionLocal() as fresh:
        for batch_id, previous in before.items():
            assert _snapshot(fresh, batch_id) == previous
        assert before[first_id]["batch"][2]["result"] == original
        pending = before[second_id]
        assert pending["batch"][:2] == ("processing", 0)
        assert not pending["batch"][2].get("result")
        assert not pending["batch"][2].get("selection_hash")
        assert pending["receipts"] == pending["collections"] == 1
        assert pending["raw_files"] == pending["success_audits"] == 0


def test_cross_batch_replay_rechecks_restored_scope_after_batch_row_wait(db, tmp_path):
    (
        client, ctx, account_id, assignment_id, project_id,
        first_id, second_id, payload, original, _,
    ) = _cross_batch_replay_case(db, tmp_path)
    _archive(db, assignment_id)
    assert resolve_visible_project_ids(db, ctx) == set()
    db.commit()
    with SessionLocal() as holder, engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        holder.execute(select(SysImportBatch.id).where(SysImportBatch.id == second_id).with_for_update())
        try:
            request = pool.submit(client.post, BASE + "/apply", json=payload)
            _wait_for_request(observer, request, holder_pid, table="sys_import_batch")
            with SessionLocal() as granting:
                granting.execute(text("SET LOCAL lock_timeout='5s'"))
                assert assignments.assign_primary_manager(
                    granting, project_id=project_id, user_id=account_id,
                    expected_assignment_id=None, expected_assignment_version=None,
                    reason="跨批重放等待期间恢复权限", operated_by="scope-manager",
                )
                granting.commit()
                assert resolve_visible_project_ids(granting, ctx) == {project_id}
                before = {batch_id: _snapshot(granting, batch_id)
                          for batch_id in (first_id, second_id)}
            assert not request.done(), "批次行锁释放前跨批重放不得完成"
        finally:
            holder.rollback()
        response = request.result(timeout=20)

    assert response.status_code == 200, response.text
    assert response.json() == original
    with SessionLocal() as fresh:
        for batch_id, previous in before.items():
            assert _snapshot(fresh, batch_id) == previous
        pending = before[second_id]
        assert pending["batch"][:2] == ("processing", 0)
        assert not pending["batch"][2].get("result")
        assert pending["receipts"] == pending["collections"] == 1
        assert pending["raw_files"] == pending["success_audits"] == 0


def test_sales_update_without_expenses_ignores_unassigned_expired_legacy_relationship(db, tmp_path):
    client, ctx, _, _, project_id, _, _ = _case(db, tmp_path)
    number = "HT-2024-001"
    data = Path(_ordinary_sales_workbook(
        tmp_path, order_no=number, raw_order_id="CURRENT-1", project_name="当期合同",
    )).read_bytes()
    current = Contract(
        project_contract_id=str(uuid4()), project_id=project_id, contract_id="CURRENT-1",
        contract_no=number, amount_inc_tax=Decimal("100000.00"), included_in_total=True,
        status_mapping_state="mapped", status_mapping_version="v1",
        effective_from=date(2026, 1, 1), source="ledger", version=1,
    )
    other = _project(db, "HISTORY")
    history = Contract(
        project_contract_id=str(uuid4()), project_id=other.project_id, contract_id="OLD-1",
        contract_no=number, amount_inc_tax=Decimal("77.00"), included_in_total=True,
        status_mapping_state="mapped", status_mapping_version="history-v1",
        effective_from=date(2024, 1, 1), effective_to=date(2025, 1, 1),
        source="ledger", version=3,
    )
    db.add_all([current, history])
    db.commit()
    current_id, history_id = current.project_contract_id, history.project_contract_id
    history_before = {column.key: getattr(history, column.key) for column in Contract.__table__.columns}
    assert resolve_visible_project_ids(db, ctx) == {project_id}
    assert db.scalar(select(func.count()).select_from(FProjectExpense)) == 0
    assert db.scalar(select(func.count()).select_from(MaintenanceProjectExpenseAttribution)) == 0
    db.commit()

    batch_id, payload = _preview(client, [("legacy.xlsx", data)])
    response = client.post(BASE + "/apply", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["applied"] == 1
    row = response.json()["rows"][0]
    assert row["project_id"] == project_id
    assert row["project_contract_id"] == row["entity_id"] == current_id
    db.expire_all()
    current, history = db.get(Contract, current_id), db.get(Contract, history_id)
    assert (current.amount_inc_tax, current.version) == (Decimal("113.00"), 2)
    assert {column.key: getattr(history, column.key) for column in Contract.__table__.columns} == history_before
    assert db.scalar(select(func.count()).select_from(FProjectExpense)) == 0
    assert db.scalar(select(func.count()).select_from(MaintenanceProjectExpenseAttribution)) == 0
    assert db.get(SysImportBatch, batch_id).report_json["result"] == response.json()


def test_sales_receipt_points_to_updated_relationship_after_later_historical_backfill(db, tmp_path):
    client, _, _, _, project_id, sales, _ = _case(db, tmp_path)
    active = db.scalars(select(Contract).where(Contract.contract_no == ORDER_NO)).one()
    active_id, active_version, active_created_at = (
        active.project_contract_id, active.version, active.created_at,
    )
    assert operations.create_contract(
        db, project_id=project_id, contract_id=active.contract_id, contract_no=ORDER_NO,
        contract_amount=Decimal("77.00"), contract_status=None, status_mapping_state="mapped",
        status_mapping_version="history-v1", included_in_total=True, source="manual",
        effective_from=date(2024, 1, 1), effective_to=date(2025, 1, 1),
        reason="补录不重叠的历史合同", operated_by="scope-manager",
    )
    db.commit()
    history = db.scalars(select(Contract).where(
        Contract.contract_no == ORDER_NO, Contract.effective_to == date(2025, 1, 1),
    )).one()
    assert history.created_at > active_created_at
    history_id, history_version = history.project_contract_id, history.version
    batch_id, payload = _preview(client, [sales])
    response = client.post(BASE + "/apply", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["applied"] == 1
    row = response.json()["rows"][0]
    assert row["project_contract_id"] == row["entity_id"] == active_id
    db.expire_all()
    active, history = db.get(Contract, active_id), db.get(Contract, history_id)
    assert (active.amount_inc_tax, active.version) == (Decimal("113.00"), active_version + 1)
    assert (history.amount_inc_tax, history.version) == (Decimal("77.00"), history_version)
    before = _snapshot(db, batch_id)
    db.commit()
    replay = client.post(BASE + "/apply", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json() == response.json()
    with SessionLocal() as fresh:
        assert _snapshot(fresh, batch_id) == before


def test_mixed_contract_expense_scope_keeps_evidence_separate_by_contract_number(db, tmp_path):
    _, ctx, _, _, project_id, _, _ = _case(db, tmp_path)
    legacy_number = "HT-MIXED-SCOPE-A"
    unrelated_history = _project(db, "MIXED-SCOPE-A-HISTORY")
    explicit_target = _project(db, "MIXED-SCOPE-EXPLICIT-TARGET")
    previous_owner = _project(db, "MIXED-SCOPE-PREVIOUS-OWNER")
    for owner, source_id, start, end in (
        (project_id, "MIXED-A-CURRENT", date(2026, 1, 1), None),
        (unrelated_history.project_id, "MIXED-A-OLD", date(2024, 1, 1), date(2025, 1, 1)),
    ):
        db.add(Contract(
            project_contract_id=str(uuid4()), project_id=owner, contract_id=source_id,
            contract_no=legacy_number, amount_inc_tax=Decimal("77.00"),
            included_in_total=True, status_mapping_state="mapped", status_mapping_version="v1",
            effective_from=start, effective_to=end, source="ledger", version=1,
        ))
    batch = SysImportBatch(
        filename="mixed-scope-expense.xlsx", file_type="expense",
        file_hash=uuid4().hex, status="success",
    )
    db.add(batch)
    db.flush()
    raw_id = "MIXED-SCOPE-B-FEE"
    db.add(FProjectExpense(
        raw_line_id=raw_id, bxd_no="BXD-20260110-0001", line_no=1,
        data_status="已结束", expense_date=date(2026, 1, 10),
        linked_sales_order_no=ORDER_NO, amount=Decimal("10.00"),
        amount_ex_tax=Decimal("10.00"), amount_inc_tax=Decimal("11.30"),
        tax_basis="ex", import_batch_id=batch.id,
    ))
    b_contract = db.scalars(select(Contract).where(Contract.contract_no == ORDER_NO)).one()
    attribution = MaintenanceProjectExpenseAttribution(
        expense_id=f"bxd:{raw_id}", raw_expense_line_id=raw_id,
        project_id=project_id, project_contract_id=b_contract.project_contract_id,
        expense_ref="BXD-20260110-0001#1", expense_date=date(2026, 1, 10),
        amount_ex_tax=Decimal("10.00"), amount_inc_tax=Decimal("11.30"),
        raw_status="已结束", status_mapping_state="mapped", normalized_status="approved",
        status_mapping_version="scope-test-v1", ownership_mapping_state="mapped",
        ownership_mapping_version="scope-test-v1",
    )
    db.add(attribution)
    db.commit()
    assert resolve_visible_project_ids(db, ctx) == {project_id}
    assert db.scalar(select(func.count()).select_from(FProjectExpense)) == 1
    targets = {project_id, explicit_target.project_id}
    raw_ids, project_ids = operations.prepare_contract_expense_scope(
        db, contract_nos=[legacy_number, ORDER_NO], target_project_ids=targets,
    )
    assert raw_ids == [raw_id]
    assert project_ids == targets
    assert unrelated_history.project_id not in project_ids

    # 费用 B 已存在的旧投影归属仍需保护，不能随着排除无费用 A 而被一起丢掉。
    attribution.project_id = previous_owner.project_id
    attribution.project_contract_id = None
    attribution.ownership_mapping_state = "unmapped"
    db.commit()
    raw_ids, project_ids = operations.prepare_contract_expense_scope(
        db, contract_nos=[legacy_number, ORDER_NO], target_project_ids=targets,
    )
    assert raw_ids == [raw_id]
    assert project_ids == targets | {previous_owner.project_id}
    assert unrelated_history.project_id not in project_ids
