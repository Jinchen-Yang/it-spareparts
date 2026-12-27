"""批传和总表 02 真实补建同一合同的锁序、原子回执与重放契约。"""

import io
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select, text

from app import config
from app.db import SessionLocal, engine
from app.models.maintenance_ledger import MaintenanceLedgerImportBatch
from app.models.maintenance_manager import MaintenanceCollectionMilestone as Milestone
from app.models.maintenance_project import MaintenanceProjectContract as Contract
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectAuditLog
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit as OperationAudit,
    MaintenanceProjectWorkbookOperation as WorkbookOperation,
    MaintenanceProjectWorkbookState as WorkbookState,
)
from app.models.sales import FSalesOrder
from app.models.system import SysAuditLog, SysImportBatch
from app.services import maintenance_bulk_import as bulk
from app.services import maintenance_ledger as ledger
from app.services import maintenance_project_master_workbook as master
from app.services import maintenance_project_operations as operations
from app.services import maintenance_project_identity as identity
from tests.test_maintenance_bulk_import import _ordinary_sales_workbook
from tests.test_maintenance_ledger import _ledger_workbook_with_rows, _occ_row
from tests.test_maintenance_project_master_v2_editable import _make_project_with_line


def _wait_until(predicate, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _session_budget(session):
    session.execute(text("SET LOCAL statement_timeout = '20s'"))
    session.execute(text("SET LOCAL lock_timeout = '15s'"))
    return session.scalar(text("SELECT pg_backend_pid()"))


def _apply_ledger_workbook(session, data, *, backend_pids=None):
    _session_budget(session)
    batch_id = ledger.store_preview(
        session, ledger.parse_ledger_workbook(data, "race-ledger.xlsx"), "race-ledger",
        idempotency_key=str(uuid.uuid4()),
    )
    # store_preview commits by default: pooled connections and SET LOCAL
    # settings can change. Observe the transaction that actually applies.
    pid = _session_budget(session)
    if backend_pids is not None:
        backend_pids["ledger"] = pid
    return ledger.apply_batch(session, batch_id, "race-ledger")


def _contract_creation_case(db, tmp_path, *, ledger_period=False, bare_sales=False):
    project, _part, order, _line = _make_project_with_line(db)
    project_id = project.project_id
    # The real ledger parser recognizes exactly four sequence digits.
    number = (f"XSDD-20260731-{uuid.uuid4().int % 10000:04d}" if ledger_period
              else f"XSDD-RACE-{uuid.uuid4().hex[:12].upper()}")
    sales_number = bulk.normalize_order_no(number) if bare_sales else number
    raw_id = f"race-sale-{uuid.uuid4().hex}"
    # Remove only the helper's own contract; unrelated data is never inspected
    # or cleared. Both real previews must see an assigned XSDD with no contract.
    db.delete(db.scalars(select(Contract).where(Contract.project_id == project_id)).one())
    project.period_from = date(2026, 6, 8) if ledger_period else date(2026, 1, 1)
    if ledger_period:
        project.period_to = date(2029, 12, 5)
    order.linked_sales_order_no = number
    source_batch = SysImportBatch(
        filename="race-source.xlsx", file_type="sales", file_hash=uuid.uuid4().hex,
        status="success",
    )
    db.add(source_batch)
    db.flush()
    db.add(FSalesOrder(
        raw_order_id=raw_id, order_no=sales_number, import_batch_id=source_batch.id,
        amount_ex_tax=Decimal("100"), tax_rate=Decimal("0.13"), data_status="已生效",
    ))
    db.commit()
    filename = _ordinary_sales_workbook(
        tmp_path, order_no=sales_number, raw_order_id=raw_id, project_name=project.display_name,
        period_from=project.period_from,
        period_to=project.period_to if ledger_period else date(2026, 12, 31),
    )
    preview = bulk.preview_transfer(
        db, [("race-sales.xlsx", Path(filename).read_bytes())],
        operated_by="race-bulk", allowed_project_ids={project_id},
    )
    assert [(row["action"], row["row_status"]) for row in preview["rows"]] == [
        ("create_contract", "ready"),
    ]
    arguments = {key: preview[key] for key in ("preview_token", "payload_hash", "data_version")}
    arguments.update(
        row_keys=[preview["rows"][0]["row_key"]], operated_by="race-bulk",
        allowed_project_ids={project_id}, real_operator=True,
    )
    book = load_workbook(io.BytesIO(master.build_project_master_v2(
        db, project_id=project_id, sheets=(master.V2_SHEET_PLAN,),
    )))
    book[master.V2_SHEET_PLAN].append(["CREATE", number, 1, "2026-09-30", "day", 50])
    buffer = io.BytesIO()
    book.save(buffer)
    data = buffer.getvalue()
    initial_revision = db.get(WorkbookState, project_id).revision
    project_code = project.project_code
    db.commit()  # Workers use independent real connections, never this Session.
    return project_id, number, project_code, arguments, data, initial_revision


def test_bulk_and_master_plan_create_one_contract_without_deadlock(db, tmp_path, monkeypatch):
    project_id, number, _code, arguments, data, initial_revision = _contract_creation_case(db, tmp_path)

    entered, release = Event(), Event()
    backend_pids, validated = {}, {}
    create_contract = operations.create_contract

    def pause_before_contract(*args, **kwargs):
        if kwargs.get("operated_by") == "race-bulk":
            entered.set()
            assert release.wait(30), "批传协调屏障超时"
        return create_contract(*args, **kwargs)

    monkeypatch.setattr(operations, "create_contract", pause_before_contract)

    def worker(name):
        with SessionLocal() as session:
            session.execute(text("SET LOCAL statement_timeout = '20s'"))
            session.execute(text("SET LOCAL lock_timeout = '15s'"))
            backend_pids[name] = session.scalar(text("SELECT pg_backend_pid()"))
            if name == "bulk":
                return bulk.apply_transfer(session, **arguments)
            plan = master.validate_project_master_v2(session, project_id=project_id, data=data)
            assert plan.summary["plan_creates"] == 1
            assert not plan.conflicts
            validated["master"] = plan
            return master.apply_project_master_v2(
                session, plan, operated_by="race-master", import_batch_id=str(uuid.uuid4()),
            )

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        def blocked(victim, holder):
            return victim in backend_pids and holder in backend_pids and observer.scalar(
                text("SELECT :holder = ANY(pg_blocking_pids(:victim))"),
                {"holder": backend_pids[holder], "victim": backend_pids[victim]},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {"bulk": pool.submit(worker, "bulk")}
            try:
                assert _wait_until(lambda: entered.is_set() or futures["bulk"].done())
                if not entered.is_set():
                    futures["bulk"].result()  # Preserve an unexpected service failure.
                    pytest.fail("批传未进入真实 create_contract")
                futures["master"] = pool.submit(worker, "master")
                assert _wait_until(lambda: blocked("master", "bulk") or futures["master"].done())
                if futures["master"].done():
                    futures["master"].result()
                    pytest.fail("总表在预期锁等待前结束")
                # The master must queue for the same global key before it can
                # hold project or sales rows needed by the bulk transaction.
                assert observer.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = :pid "
                    "AND locktype = 'advisory' AND NOT granted AND objsubid = 1 "
                    "AND (classid::bigint << 32) + objid::bigint = :key)"
                ), {"pid": backend_pids["master"], "key": config.DATA_CHANGE_ADVISORY_LOCK_KEY})
            finally:
                release.set()
                # Exiting the pool joins both workers even on an assertion failure.

    first_bulk, first_master = futures["bulk"].result(), futures["master"].result()
    assert first_bulk["status"] == "done" and first_bulk["applied"] == 1
    assert first_master["replayed"] is False and first_master["plan_creates"] == 1
    db.expire_all()
    contract = db.scalars(select(Contract).where(
        Contract.project_id == project_id, Contract.contract_no == number,
    )).one()
    assert contract.included_in_total and contract.effective_to is None
    assert contract.amount_inc_tax == Decimal("113.00") and contract.version == 1
    milestone = db.scalars(select(Milestone).where(Milestone.project_id == project_id)).one()
    assert milestone.project_contract_id == contract.project_contract_id and milestone.is_active
    assert (milestone.sequence, milestone.planned_date, milestone.planned_amount, milestone.version) == (
        1, date(2026, 9, 30), Decimal("50.00"), 1,
    )
    batch_id = int(first_bulk["batch_id"])
    batch = db.get(SysImportBatch, batch_id)
    assert batch.status == "success" and batch.report_json["result"] == first_bulk
    receipt = db.scalars(select(WorkbookOperation).where(
        WorkbookOperation.project_id == project_id, WorkbookOperation.operation_type == "file_apply",
    )).one()
    completion = db.scalars(select(OperationAudit).where(
        OperationAudit.project_id == project_id, OperationAudit.entity_type == "master_workbook_operation",
        OperationAudit.action == "apply_completed",
    )).one()
    assert completion.entity_id == str(receipt.id)
    assert completion.after_json["response"] == first_master
    assert db.get(WorkbookState, project_id).revision == initial_revision + 2

    def snapshot():
        db.expire_all()
        state = db.get(WorkbookState, project_id)
        return (
            db.get(Contract, contract.project_contract_id).version,
            db.get(Milestone, milestone.milestone_id).version,
            state.revision, state.data_version,
            *(db.scalar(select(func.count()).select_from(model).where(model.project_id == project_id))
              for model in (Contract, Milestone, WorkbookOperation, OperationAudit, MaintenanceProjectAuditLog)),
            db.scalar(select(func.count()).select_from(SysAuditLog).where(
                SysAuditLog.entity_type == "maintenance_bulk_import", SysAuditLog.entity_id == batch_id,
            )),
        )

    before_replay = snapshot()
    assert bulk.apply_transfer(db, **arguments) == first_bulk
    assert master.apply_project_master_v2(
        db, validated["master"], operated_by="race-master", import_batch_id=str(uuid.uuid4()),
    ) == {**first_master, "replayed": True}
    assert snapshot() == before_replay


@pytest.mark.parametrize("mode", ["master_first", "ledger_between"])
def test_bulk_contract_creation_rechecks_other_creators(db, tmp_path, monkeypatch, mode):
    """Frozen bulk plans cannot create a second relation after another writer wins.

    The ledger may queue before the shared identity or commit while bulk is
    paused. Both schedules are valid; no synthetic lock prefetch chooses one.
    """
    project_id, number, code, arguments, data, initial_revision = _contract_creation_case(
        db, tmp_path, ledger_period=True,
    )
    ledger_file = _ledger_workbook_with_rows([_occ_row(number, code, 113, plan_amount=50)])
    entered, release = Event(), Event()
    backend_pids = {}
    target, hook = ((master, "_ensure_contract_for_xsdd_apply") if mode == "master_first"
                    else (operations, "create_contract"))
    original = getattr(target, hook)

    def pause_creator(*args, **kwargs):
        if mode == "master_first" or kwargs.get("operated_by") == "race-bulk":
            entered.set()
            assert release.wait(30), "合同创建协调屏障超时"
        return original(*args, **kwargs)

    monkeypatch.setattr(target, hook, pause_creator)

    def worker(name):
        with SessionLocal() as session:
            if name == "ledger":
                return _apply_ledger_workbook(session, ledger_file, backend_pids=backend_pids)
            session.execute(text("SET LOCAL statement_timeout = '20s'"))
            session.execute(text("SET LOCAL lock_timeout = '15s'"))
            backend_pids[name] = session.scalar(text("SELECT pg_backend_pid()"))
            if name == "bulk":
                try:
                    return bulk.apply_transfer(session, **arguments)
                except bulk.BulkImportConflict as error:
                    session.rollback()
                    return error  # Only this controlled stale-plan result is accepted.
            plan = master.validate_project_master_v2(session, project_id=project_id, data=data)
            assert not plan.conflicts and plan.summary["plan_creates"] == 1
            return master.apply_project_master_v2(
                session, plan, operated_by="race-master", import_batch_id=str(uuid.uuid4()),
            )

    first, second = ("master", "bulk") if mode == "master_first" else ("bulk", "ledger")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        def blocked():
            return second in backend_pids and observer.scalar(text(
                "SELECT :holder = ANY(pg_blocking_pids(:victim))"
            ), {"holder": backend_pids[first], "victim": backend_pids[second]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {first: pool.submit(worker, first)}
            try:
                assert _wait_until(lambda: entered.is_set() or futures[first].done())
                if not entered.is_set():
                    futures[first].result()
                    pytest.fail("首个真实创建请求未到达协调屏障")
                futures[second] = pool.submit(worker, second)
                assert _wait_until(lambda: futures[second].done() or blocked())
                queued = not futures[second].done()
                if mode == "master_first":
                    if not queued:
                        futures[second].result()
                        pytest.fail("批传应等待仍未完成的总表事务")
                elif not queued:
                    assert futures[second].result()["contracts_created"] == 1
                    # A fresh connection proves this is a committed winner,
                    # rather than a result backed only by uncommitted objects.
                    with SessionLocal() as fresh:
                        assert len(master._current_contracts(fresh, project_id)) == 1
            finally:
                release.set()  # The pool joins both bounded transactions on every exit.

    results = {name: future.result() for name, future in futures.items()}
    bulk_result = results["bulk"]
    bulk_succeeded = isinstance(bulk_result, dict)
    if mode == "master_first" or not queued:
        assert isinstance(bulk_result, bulk.BulkImportConflict)
    if not bulk_succeeded:
        assert isinstance(bulk_result, bulk.BulkImportConflict)
        assert bulk_result.code == "apply_conflict"
    else:
        assert bulk_result["status"] == "done" and bulk_result["applied"] == 1
    if mode == "master_first":
        assert results["master"]["plan_creates"] == 1
        assert results["master"]["replayed"] is False
    else:
        assert results["ledger"]["milestones_created"] == 1

    db.expire_all()
    contracts = master._current_contracts(db, project_id)
    assert len(contracts) == 1
    contract = contracts[0]
    assert contract.contract_no == number and contract.included_in_total
    assert contract.amount_inc_tax == Decimal("113.00")
    assert master._current_contract_by_no(db, project_id, number).project_contract_id == contract.project_contract_id
    card = master._canonical_contract_read_model(db, project_id)
    assert not card["contract_shared"] and not card["contract_incomplete"]
    assert card["amount_inc_tax"] == Decimal("113.00")
    milestone = db.scalars(select(Milestone).where(Milestone.project_id == project_id)).one()
    assert milestone.project_contract_id == contract.project_contract_id and milestone.is_active
    assert (milestone.sequence, milestone.planned_amount, milestone.version) == (1, Decimal("50.00"), 1)
    assert (milestone.planned_date, milestone.date_precision) == (
        (date(2026, 9, 30), "day") if mode == "master_first" else (date(2026, 10, 1), "month")
    )
    if mode == "master_first":
        assert contract.version == 1
    else:
        assert contract.contract_amount == Decimal("100.00")
        assert contract.effective_to == date(2029, 12, 5)
    assert db.get(WorkbookState, project_id).revision == initial_revision + 1 + int(bulk_succeeded)

    batch_id = bulk._batch_id_from_transfer_token(arguments["preview_token"])
    batch = db.get(SysImportBatch, batch_id)
    assert batch.status == ("success" if bulk_succeeded else "processing")
    assert batch.report_json.get("result") == (bulk_result if bulk_succeeded else None)
    assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.entity_type == "maintenance_bulk_import", SysAuditLog.entity_id == batch_id,
        SysAuditLog.action == "apply",
    )) == int(bulk_succeeded)
    receipts = list(db.scalars(select(WorkbookOperation).where(
        WorkbookOperation.project_id == project_id, WorkbookOperation.operation_type == "file_apply",
    )))
    completions = list(db.scalars(select(OperationAudit).where(
        OperationAudit.project_id == project_id, OperationAudit.entity_type == "master_workbook_operation",
        OperationAudit.action == "apply_completed",
    )))
    assert len(receipts) == len(completions) == int(mode == "master_first")
    if receipts:
        assert completions[0].entity_id == str(receipts[0].id)
        assert completions[0].after_json["response"] == results["master"]


def _assert_one_normalized_current_contract(db, project_id, number):
    db.expire_all()
    current = master._current_contracts(db, project_id)
    assert len(current) == 1
    contract = current[0]
    normalized = bulk.normalize_order_no(number)
    assert bulk.normalize_order_no(contract.contract_no) == normalized
    assert contract.included_in_total and contract.amount_inc_tax == Decimal("113.00")
    assert bulk._contract_maps(db)[1][normalized].project_contract_id == contract.project_contract_id
    assert master._current_contract_by_no(
        db, project_id, contract.contract_no,
    ).project_contract_id == contract.project_contract_id
    card = master._canonical_contract_read_model(db, project_id)
    assert not card["contract_shared"] and not card["contract_incomplete"]
    assert card["amount_inc_tax"] == Decimal("113.00")
    return contract


@pytest.mark.parametrize("first", ["ledger", "bulk"])
def test_bare_sales_and_prefixed_ledger_share_one_current_contract(db, tmp_path, first):
    """Bare sales facts are supported; ledger input requires the XSDD prefix."""
    project_id, number, code, arguments, _data, _revision = _contract_creation_case(
        db, tmp_path, ledger_period=True, bare_sales=True,
    )
    ledger_file = _ledger_workbook_with_rows([_occ_row(number, code, 113, plan_amount=50)])
    if first == "ledger":
        with SessionLocal() as writer:
            assert _apply_ledger_workbook(writer, ledger_file)["contracts_created"] == 1
        before = _assert_one_normalized_current_contract(db, project_id, number)
        before_identity, before_version = before.project_contract_id, before.version
        before_revision = db.get(WorkbookState, project_id).revision
        db.commit()
        with SessionLocal() as writer:
            _session_budget(writer)
            with pytest.raises(bulk.BulkImportConflict) as rejected:
                bulk.apply_transfer(writer, **arguments)
            assert rejected.value.code == "apply_conflict"
        current = _assert_one_normalized_current_contract(db, project_id, number)
        assert (current.project_contract_id, current.version) == (before_identity, before_version)
        assert db.get(WorkbookState, project_id).revision == before_revision
        batch = db.get(SysImportBatch, bulk._batch_id_from_transfer_token(arguments["preview_token"]))
        assert batch.status == "processing" and "result" not in batch.report_json
    else:
        with SessionLocal() as writer:
            _session_budget(writer)
            result = bulk.apply_transfer(writer, **arguments)
            assert result["status"] == "done" and result["applied"] == 1
        before = _assert_one_normalized_current_contract(db, project_id, number)
        assert before.contract_no == bulk.normalize_order_no(number)
        before_identity = before.project_contract_id
        db.commit()
        with SessionLocal() as writer:
            summary = _apply_ledger_workbook(writer, ledger_file)
            assert summary["contracts_created"] == 0
        current = _assert_one_normalized_current_contract(db, project_id, number)
        assert current.project_contract_id == before_identity
    # No hidden second variant may overlap the one canonical relation.
    variants = bulk._all_contracts_by_order(db, {number, bulk.normalize_order_no(number)})
    assert len(variants[bulk.normalize_order_no(number)]) == 1


@pytest.mark.parametrize("writer", ["bulk", "ledger"])
def test_same_number_history_window_survives_other_form_writer(db, tmp_path, writer):
    project_id, number, code, arguments, _data, _revision = _contract_creation_case(
        db, tmp_path, ledger_period=True,
    )
    # Insert after the real frozen bulk preview, so apply must independently
    # recheck history. The ledger uses the other, prefixed spelling.
    bare_number = bulk.normalize_order_no(number)
    historical_id = str(uuid.uuid4())
    db.add(Contract(
        project_contract_id=historical_id, project_id=project_id,
        contract_id=bare_number, contract_no=bare_number,
        contract_amount=Decimal("70.00"), amount_inc_tax=Decimal("77.00"),
        included_in_total=True, status_mapping_state="mapped", status_mapping_version="history-v1",
        effective_from=date(2024, 1, 1), effective_to=date(2025, 1, 1),
        source="ledger", version=3,
    ))
    db.commit()
    historical = tuple(db.execute(select(Contract.__table__).where(
        Contract.project_contract_id == historical_id,
    )).one())
    db.commit()
    if writer == "bulk":
        with SessionLocal() as session:
            _session_budget(session)
            with pytest.raises(bulk.BulkImportConflict) as rejected:
                bulk.apply_transfer(session, **arguments)
            assert rejected.value.code == "apply_conflict"
    else:
        ledger_file = _ledger_workbook_with_rows([_occ_row(number, code, 113, plan_amount=50)])
        with SessionLocal() as session:
            try:
                result = _apply_ledger_workbook(session, ledger_file)
            except ledger.LedgerBatchError as rejected:
                # A controlled historical-identity refusal is also safe.
                assert any(word in str(rejected) for word in ("合同", "历史", "归属"))
            else:
                assert result["contracts_created"] == 1
                _assert_one_normalized_current_contract(db, project_id, number)
    db.expire_all()
    assert tuple(db.execute(select(Contract.__table__).where(
        Contract.project_contract_id == historical_id,
    )).one()) == historical
    versions = bulk._all_contracts_by_order(db, {number, bare_number})[bare_number]
    versions.sort(key=lambda row: row.effective_from)
    for older, newer in zip(versions, versions[1:]):
        assert older.effective_to is not None and older.effective_to <= newer.effective_from


def _creator_business_snapshot(db, project_id, number):
    """Exclude upload diagnostics; retain every canonical row and business version."""
    db.expire_all()
    snapshot = {}
    for model in (MaintenanceProject, Contract, Milestone, WorkbookState, WorkbookOperation,
                  MaintenanceProjectAuditLog, OperationAudit):
        snapshot[model.__tablename__] = [tuple(row) for row in db.execute(
            select(model.__table__).where(model.project_id == project_id)
            .order_by(*model.__table__.primary_key.columns)
        )]
    snapshot[FSalesOrder.__tablename__] = [tuple(row) for row in db.execute(
        select(FSalesOrder.__table__).where(
            FSalesOrder.order_no.in_({number, bulk.normalize_order_no(number)}),
        ).order_by(FSalesOrder.id)
    )]
    return snapshot


@pytest.mark.parametrize("fresh_export", [False, True])
def test_prefixed_master_plan_reuses_bulk_bare_contract(db, tmp_path, fresh_export):
    project_id, number, _code, arguments, data, initial_revision = _contract_creation_case(
        db, tmp_path, ledger_period=True, bare_sales=True,
    )
    with SessionLocal() as sales:
        _session_budget(sales)
        assert bulk.apply_transfer(sales, **arguments)["applied"] == 1
    prior = _assert_one_normalized_current_contract(db, project_id, number)
    assert prior.contract_no == bulk.normalize_order_no(number)
    original_id, original_version = prior.project_contract_id, prior.version
    db.commit()
    with SessionLocal() as writer:
        _session_budget(writer)
        if fresh_export:
            book = load_workbook(io.BytesIO(master.build_project_master_v2(
                writer, project_id=project_id, sheets=(master.V2_SHEET_PLAN,),
            )))
            book[master.V2_SHEET_PLAN].append(["CREATE", number, 1, "2026-09-30", "day", 50])
            buffer = io.BytesIO()
            book.save(buffer)
            data = buffer.getvalue()
            _session_budget(writer)  # Export may commit and release the connection.
        plan = master.validate_project_master_v2(writer, project_id=project_id, data=data)
        assert not plan.conflicts and plan.summary["plan_creates"] == 1
        result = master.apply_project_master_v2(
            writer, plan, operated_by="race-master", import_batch_id=str(uuid.uuid4()),
        )
        assert result["plan_creates"] == 1 and result["replayed"] is False
    current = _assert_one_normalized_current_contract(db, project_id, number)
    assert (current.project_contract_id, current.version) == (original_id, original_version)
    assert current.amount_inc_tax == Decimal("113.00")
    assert db.scalar(select(func.count()).select_from(Contract).where(
        Contract.project_id == project_id,
    )) == 1
    milestone = db.scalars(select(Milestone).where(Milestone.project_id == project_id)).one()
    assert (milestone.project_contract_id, milestone.sequence, milestone.planned_amount,
            milestone.planned_date, milestone.date_precision, milestone.version) == (
        original_id, 1, Decimal("50.00"), date(2026, 9, 30), "day", 1,
    )
    assert db.get(WorkbookState, project_id).revision == initial_revision + 2


@pytest.mark.parametrize("evidence", ["bare_mismatch", "mixed_conflict", "mixed_equal"])
def test_prefixed_ledger_reconciles_both_sales_spellings(db, tmp_path, evidence):
    project_id, number, code, arguments, _data, _revision = _contract_creation_case(
        db, tmp_path, ledger_period=True, bare_sales=True,
    )
    with SessionLocal() as sales:
        _session_budget(sales)
        assert bulk.apply_transfer(sales, **arguments)["applied"] == 1
    original = _assert_one_normalized_current_contract(db, project_id, number)
    original_id = original.project_contract_id
    if evidence != "bare_mismatch":
        source = SysImportBatch(
            filename="race-prefixed-source.xlsx", file_type="sales", file_hash=uuid.uuid4().hex,
            status="success",
        )
        db.add(source)
        db.flush()
        db.add(FSalesOrder(
            raw_order_id=f"race-prefixed-sale-{uuid.uuid4().hex}", order_no=number,
            import_batch_id=source.id, data_status=config.ACTIVE_STATUS,
            amount_ex_tax=Decimal("200" if evidence == "mixed_conflict" else "100"),
            tax_rate=Decimal("0.13"),
        ))
    db.commit()
    # 226 matches the prefixed fact alone: only combining BOTH spellings can
    # detect its conflict with the already committed bare-number 113 fact.
    amount = {"bare_mismatch": 999, "mixed_conflict": 226, "mixed_equal": 113}[evidence]
    data = _ledger_workbook_with_rows([_occ_row(number, code, amount, plan_amount=50)])
    before = _creator_business_snapshot(db, project_id, number)
    db.commit()
    with SessionLocal() as writer:
        if evidence == "mixed_equal":
            summary = _apply_ledger_workbook(writer, data)
            assert summary["contracts_created"] == 0 and summary["milestones_created"] == 1
        else:
            with pytest.raises(ledger.LedgerBatchError, match="金额对账"):
                _apply_ledger_workbook(writer, data)
    if evidence != "mixed_equal":
        assert _creator_business_snapshot(db, project_id, number) == before
    else:
        current = _assert_one_normalized_current_contract(db, project_id, number)
        assert current.project_contract_id == original_id
        assert db.scalar(select(func.count()).select_from(Contract).where(
            Contract.project_id == project_id,
        )) == 1
        milestone = db.scalars(select(Milestone).where(Milestone.project_id == project_id)).one()
        assert milestone.project_contract_id == original_id and milestone.planned_amount == Decimal("50.00")


def test_master_rejects_open_contract_window_overlapping_future_ledger(db, tmp_path):
    project_id, number, code, _arguments, _data, _revision = _contract_creation_case(
        db, tmp_path, ledger_period=True,
    )
    future_year = master.business_today().year + 2
    row = _occ_row(number, code, 113, plan_amount=50)
    row[5:7] = [f"{future_year}-01-01", f"{future_year + 1}-12-05"]
    row[16] = f"{future_year}年10月"
    with SessionLocal() as ledger_writer:
        summary = _apply_ledger_workbook(ledger_writer, _ledger_workbook_with_rows([row]))
        assert summary["contracts_created"] == 1 and summary["milestones_created"] == 1
    assert not master._current_contracts(db, project_id)
    db.commit()
    with SessionLocal() as writer:
        _session_budget(writer)
        existing = writer.scalars(select(Contract).where(Contract.project_id == project_id)).one()
        assert existing.effective_from == date(future_year, 1, 1)
        book = load_workbook(io.BytesIO(master.build_project_master_v2(
            writer, project_id=project_id, sheets=(master.V2_SHEET_PLAN,),
        )))
        book[master.V2_SHEET_PLAN].append([
            "CREATE", number, 2, f"{future_year}-11-30", "day", 50,
        ])
        buffer = io.BytesIO()
        book.save(buffer)
        _session_budget(writer)
        plan = master.validate_project_master_v2(writer, project_id=project_id, data=buffer.getvalue())
        assert not plan.conflicts and plan.summary["plan_creates"] == 1
        before = _creator_business_snapshot(db, project_id, number)
        db.commit()
        with pytest.raises(master.WorkbookError) as rejected:
            master.apply_project_master_v2(
                writer, plan, operated_by="race-master", import_batch_id=str(uuid.uuid4()),
            )
        assert "合同" in str(rejected.value)
    assert _creator_business_snapshot(db, project_id, number) == before


def test_waiting_ledger_reconciles_sales_after_identity_lock_owner_commits(db, tmp_path):
    project_id, number, code, arguments, _data, _revision = _contract_creation_case(
        db, tmp_path, ledger_period=True,
    )
    with SessionLocal() as sales:
        _session_budget(sales)
        assert bulk.apply_transfer(sales, **arguments)["applied"] == 1
    original = _assert_one_normalized_current_contract(db, project_id, number)
    assert original.version == 1 and original.amount_inc_tax == Decimal("113.00")
    before = _creator_business_snapshot(db, project_id, number)
    before.pop(FSalesOrder.__tablename__)  # The authorized sales correction is expected.
    db.commit()
    data = _ledger_workbook_with_rows([_occ_row(number, code, 113, plan_amount=50)])
    file_hash = ledger.parse_ledger_workbook(data, "race-ledger.xlsx")["file_hash"]
    changed, release = Event(), Event()
    backend_pids = {}

    def correct_sales():
        with SessionLocal() as session:
            backend_pids["sales"] = _session_budget(session)
            identity.lock_xsdd_identities(session, {number})
            sale = session.scalars(select(FSalesOrder).where(
                FSalesOrder.order_no == number,
            ).with_for_update()).one()
            sale.amount_ex_tax, sale.tax_rate = Decimal("200.00"), Decimal("0.13")
            session.flush()
            changed.set()
            assert release.wait(30), "销售更正提交屏障超时"
            session.commit()

    def import_ledger():
        with SessionLocal() as session:
            try:
                return _apply_ledger_workbook(session, data, backend_pids=backend_pids)
            except ledger.LedgerBatchError as error:
                return error  # Database failures and other exceptions still propagate.

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        def blocked_by_correction():
            return "ledger" in backend_pids and observer.scalar(text(
                "SELECT :holder = ANY(pg_blocking_pids(:waiter))"
            ), {"holder": backend_pids["sales"], "waiter": backend_pids["ledger"]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            correction = pool.submit(correct_sales)
            try:
                assert _wait_until(lambda: changed.is_set() or correction.done())
                if not changed.is_set():
                    correction.result()
                    pytest.fail("销售更正未到达真实提交屏障")
                request = pool.submit(import_ledger)
                assert _wait_until(lambda: blocked_by_correction() or request.done())
                if request.done():
                    request.result()
                    pytest.fail("台账在销售更正提交前提前结束")
                assert blocked_by_correction()
            finally:
                release.set()  # Join both bounded transactions even on failed coordination.
    correction.result()
    rejected = request.result()
    assert isinstance(rejected, ledger.LedgerBatchError)
    assert "金额对账失败" in str(rejected)
    after = _creator_business_snapshot(db, project_id, number)
    after.pop(FSalesOrder.__tablename__)
    assert after == before
    sale = db.scalars(select(FSalesOrder).where(FSalesOrder.order_no == number)).one()
    assert (sale.amount_ex_tax, sale.tax_rate) == (Decimal("200.00"), Decimal("0.13"))
    batch = db.scalars(select(MaintenanceLedgerImportBatch).where(
        MaintenanceLedgerImportBatch.file_hash == file_hash,
        MaintenanceLedgerImportBatch.uploaded_by == "race-ledger",
    )).one()
    assert batch.status == "failed"
    assert batch.report_json["rejection_reason"] == "合同金额对账失败"
    assert any("113" in failure and "226" in failure
               for failure in batch.report_json["reconcile_failures"])
