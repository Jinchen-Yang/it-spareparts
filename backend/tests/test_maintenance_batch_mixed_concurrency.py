"""Mixed sales/receipt batches preserve order and share the receipt lock order."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

from app import config
from app.db import SessionLocal, engine
from app.models.maintenance_ledger import MaintenanceLedgerImportBatch as LedgerBatch
from app.models.maintenance_manager import MaintenanceCollectionMilestone as Milestone
from app.models.maintenance_project import MaintenanceProjectContract as Contract
from app.models.maintenance_project_operations import (
    MaintenanceCollectionReceipt as Receipt,
    MaintenanceCollectionSnapshot as Collection,
    MaintenanceProjectWorkbookState as WorkbookState,
)
from app.models.sales import FSalesOrder
from app.models.system import SysAuditLog, SysImportBatch, SysRawFile
from app.services import maintenance_bulk_import as bulk
from app.services import maintenance_ledger as ledger
from app.services import maintenance_project_operations as operations
from tests.test_maintenance_bulk_contract_concurrency import (
    _apply_ledger_workbook,
    _ledger_workbook_with_rows,
    _occ_row,
    _session_budget,
)
from tests.test_maintenance_bulk_lock_order import (
    _apply_transfer,
    _business_snapshot,
    _sales_case,
)
from tests.test_maintenance_receipt_ledger_import import (
    ORDER_NO,
    _project_with_contract,
    _receipt_xlsx,
)


def _receipt(number, label):
    return label + ".xlsx", _receipt_xlsx([
        (number, label, date(2026, 1, 10), "10.00"),
    ])


def setup_files(db, tmp_path, same=False):
    """Shared synthetic fixture: two contracts in one project unless same=True."""
    project, _contract, _sales, data = _sales_case(db, tmp_path)
    other = ORDER_NO if same else "XSDD-20240101-0002"
    if not same:
        db.add(Contract(
            project_contract_id=str(uuid4()), project_id=project.project_id,
            contract_id="C-OTHER", contract_no=other,
            amount_inc_tax=Decimal("100000.00"), included_in_total=True,
            status_mapping_state="mapped", status_mapping_version="v1",
            effective_from=date(2026, 1, 1), source="ledger", version=1,
        ))
        db.commit()
    return (
        ("sales.xlsx", data),
        _receipt(other, "SK-REVIEW-01"),
        _receipt(other, "SK-REVIEW-02"),
    )


def _preview(db, files):
    preview = bulk.preview_transfer(db, files, operated_by="lock-order-test")
    assert len(preview["rows"]) == len(files)
    assert all(row["row_status"] == "ready" for row in preview["rows"])
    return preview


def _rows_in_file_order(preview, files):
    return [row for filename, _data in files
            for row in preview["rows"] if row["filename"] == filename]


def _facts(db):
    db.expire_all()
    return (
        _business_snapshot(db),
        list(db.execute(select(
            Receipt.receipt_no, Receipt.actual_amount, Receipt.import_batch_id,
        ).order_by(Receipt.receipt_no))),
        list(db.execute(select(
            Collection.project_contract_id, Collection.cumulative_amount,
            Collection.version, Collection.import_batch_id,
        ).order_by(Collection.project_contract_id))),
        db.scalar(select(func.count()).select_from(SysRawFile)),
        db.scalar(select(func.count()).select_from(SysAuditLog)),
    )


def _assert_success(db, preview, result, selected):
    assert result["status"] == "done" and result["applied"] == len(selected)
    assert all(row["status"] == "applied" and row["error_code"] is None for row in result["rows"])
    assert [row["row_key"] for row in result["rows"]] == [row["row_key"] for row in selected]
    assert [row["source_file"] for row in result["rows"]] == [row["filename"] for row in selected]
    batch = db.get(SysImportBatch, int(preview["preview_id"]))
    assert batch.status == "success" and batch.report_json["result"] == result
    assert batch.rows_inserted == len(selected) and batch.rows_error == 0
    assert batch.report_json["selected_row_keys"] == [row["row_key"] for row in selected]
    assert db.scalar(select(func.count()).select_from(SysRawFile).where(
        SysRawFile.batch_id == batch.id,
    )) == len(preview["files"])


def _assert_order_and_replay(db, files):
    preview = _preview(db, files)
    selected = _rows_in_file_order(preview, files)
    result = _apply_transfer(db, preview, selected)
    _assert_success(db, preview, result, selected)
    assert db.scalar(select(func.count()).select_from(Receipt)) == 1
    assert db.scalar(select(Collection.cumulative_amount)) == Decimal("10.00")
    sales_contract = db.scalars(select(Contract).where(Contract.contract_no == ORDER_NO)).one()
    assert sales_contract.amount_inc_tax == Decimal("113.00")
    assert db.get(WorkbookState, sales_contract.project_id).revision == 1
    before = _facts(db)
    db.commit()
    assert _apply_transfer(db, preview, selected) == result
    assert _facts(db) == before


@pytest.mark.parametrize("first", ["receipt", "sales"])
def test_same_contract_mixed_batch_succeeds_in_either_order_and_replays(db, tmp_path, first):
    sales, receipt, _receipt2 = setup_files(db, tmp_path, same=True)
    _assert_order_and_replay(db, [sales, receipt] if first == "sales" else [receipt, sales])


@pytest.mark.parametrize("changed", ["contract", "sales"])
def test_same_contract_mixed_batch_keeps_external_version_checks(db, tmp_path, changed):
    sales, receipt, _ = setup_files(db, tmp_path, same=True)
    preview = _preview(db, [sales, receipt])
    with SessionLocal() as writer:
        if changed == "contract":
            contract = writer.scalars(select(Contract)).one()
            operations.update_contract(
                writer, project_contract_id=contract.project_contract_id,
                version=contract.version, updates={"contract_amount": Decimal("120.00")},
                reason="独立合同变更", operated_by="other",
            )
        else:
            writer.scalars(select(FSalesOrder)).one().amount_ex_tax = Decimal("101.00")
        writer.commit()
    before = _facts(db)
    with pytest.raises(bulk.BulkImportConflict) as conflict:
        _apply_transfer(db, preview)
    assert conflict.value.code == ("stale_preview" if changed == "contract" else "apply_conflict")
    db.rollback()
    assert _facts(db) == before
    batch = db.get(SysImportBatch, int(preview["preview_id"]))
    assert batch.status == "processing" and not batch.report_json.get("result")
    assert db.scalar(select(func.count()).select_from(SysRawFile).where(
        SysRawFile.batch_id == batch.id,
    )) == 0


def test_different_contract_mixed_batch_preserves_selection_order_and_replay(db, tmp_path):
    sales, receipt, _receipt2 = setup_files(db, tmp_path)
    _assert_order_and_replay(db, [sales, receipt])


def _until(predicate, timeout=12):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return True
        sleep(0.01)
    return False


@pytest.mark.parametrize("first", ["sales", "receipt"])
def test_mixed_batch_and_receipt_batch_share_lock_order_without_deadlock(db, tmp_path, first):
    sales, receipt, receipt2 = setup_files(db, tmp_path)
    mixed_files = [sales, receipt] if first == "sales" else [receipt, sales]
    mixed = _preview(db, mixed_files)
    pure = _preview(db, [receipt2])
    mixed_rows = _rows_in_file_order(mixed, mixed_files)
    project_id = db.scalars(select(Contract.project_id).distinct()).one()
    db.commit()
    entered, release = Event(), Event()
    pids, executed = {}, {"mixed": [], "receipt": []}
    marker = "maintenance_mixed_concurrency_worker"

    def observe(conn, _cursor, statement, parameters, _context, _executemany):
        name = conn.info.get(marker)
        if name not in executed:
            return
        sql = statement.lower()
        values = list(parameters.values()) if isinstance(parameters, dict) else parameters
        if "pg_advisory_xact_lock(" in sql:
            if config.DATA_CHANGE_ADVISORY_LOCK_KEY in values:
                executed[name].append("global")
            if any(isinstance(value, str) and value.startswith("maintenance-receipt-ledger:")
                   for value in values):
                executed[name].append("ledger")
        if "f_sales_order" in sql and "for update" in sql:
            executed[name].append("sales")
        if "maintenance_project_workbook_state" in sql and "for update" in sql:
            executed[name].append("state")
            # Pause only after the database granted the shared project state.
            # Earlier receipt prelocking is allowed and changes where B queues.
            if name == "mixed" and not entered.is_set():
                entered.set()
                assert release.wait(30), "混合批项目状态屏障超时"

    def worker(name):
        with SessionLocal() as session:
            connection_info = session.connection().info
            connection_info[marker] = name
            try:
                session.execute(text("SET LOCAL statement_timeout = '20s'"))
                session.execute(text("SET LOCAL lock_timeout = '15s'"))
                pids[name] = session.scalar(text("SELECT pg_backend_pid()"))
                preview = mixed if name == "mixed" else pure
                selected = mixed_rows if name == "mixed" else pure["rows"]
                return {"result": _apply_transfer(session, preview, selected)}
            except bulk.BulkImportConflict as exc:
                session.rollback()
                return {"conflict": exc.code}
            except DBAPIError as exc:
                session.rollback()
                return {"sqlstate": getattr(exc.orig, "sqlstate", None)}
            finally:
                connection_info.pop(marker, None)

    event.listen(engine, "after_cursor_execute", observe)
    cycle_seen = False
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
            def blocked(waiter, holder):
                return waiter in pids and holder in pids and observer.scalar(text(
                    "SELECT :holder = ANY(pg_blocking_pids(:waiter))"
                ), {"holder": pids[holder], "waiter": pids[waiter]})

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {"mixed": pool.submit(worker, "mixed")}
                try:
                    assert _until(lambda: entered.is_set() or futures["mixed"].done())
                    if not entered.is_set():
                        pytest.fail(f"混合批未取得项目状态：{futures['mixed'].result()}")
                    futures["receipt"] = pool.submit(worker, "receipt")
                    assert _until(lambda: blocked("receipt", "mixed") or futures["receipt"].done())
                    assert not futures["receipt"].done(), futures["receipt"].result()
                    assert pids["mixed"] != pids["receipt"]
                    release.set()

                    def finished():
                        nonlocal cycle_seen
                        cycle_seen |= bool(blocked("mixed", "receipt") and blocked("receipt", "mixed"))
                        return all(future.done() for future in futures.values())

                    assert _until(finished, timeout=22), "两笔真实事务未按时完成"
                finally:
                    release.set()
    finally:
        event.remove(engine, "after_cursor_execute", observe)

    outcomes = {name: future.result() for name, future in futures.items()}
    assert not cycle_seen, (outcomes, executed)
    assert all("sqlstate" not in outcome for outcome in outcomes.values()), outcomes
    assert "result" in outcomes["mixed"], outcomes
    assert "global" not in executed["receipt"], executed
    assert executed["mixed"].index("global") < executed["mixed"].index("sales"), executed
    for name in executed:
        assert executed[name].index("ledger") < executed[name].index("state"), executed

    db.expire_all()
    _assert_success(db, mixed, outcomes["mixed"]["result"], mixed_rows)
    receipts = list(db.scalars(select(Receipt).order_by(Receipt.receipt_no)))
    # Both frozen plans create the same absent month. Mixed commits first, so
    # the queued request must reject its obsolete create rather than rebase it.
    assert outcomes["receipt"] == {"conflict": "stale_preview"}, outcomes
    failed_batch = db.get(SysImportBatch, int(pure["preview_id"]))
    assert failed_batch.status == "processing" and not failed_batch.report_json.get("result")
    assert [row.receipt_no for row in receipts] == ["SK-REVIEW-01"]
    assert db.scalar(select(Collection.cumulative_amount)) == Decimal("10.00")
    assert db.get(WorkbookState, project_id).revision == 1
    assert db.scalar(select(func.count()).select_from(SysRawFile).where(
        SysRawFile.batch_id == failed_batch.id,
    )) == 0
    assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.entity_type == "maintenance_bulk_import",
        SysAuditLog.entity_id == failed_batch.id,
    )) == 0
    assert all(row.actual_amount == Decimal("10.00") for row in receipts)
    amounts = dict(db.execute(select(Contract.contract_no, Contract.amount_inc_tax)).all())
    assert amounts == {ORDER_NO: Decimal("113.00"), "XSDD-20240101-0002": Decimal("100000.00")}
    before = _facts(db)
    db.commit()
    assert _apply_transfer(db, mixed, mixed_rows) == outcomes["mixed"]["result"]
    with pytest.raises(bulk.BulkImportConflict) as rejected:
        _apply_transfer(db, pure)
    assert rejected.value.code == "stale_preview"
    db.rollback()
    assert _facts(db) == before


def test_two_receipt_batches_reverse_projects_use_sorted_locks_without_global_lock(db):
    # Each request uses a different contract in each shared project: both can
    # succeed without a stale-preview exception obscuring the state lock order.
    projects = [
        _project_with_contract(db, contract_no=f"XSDD-20240101-{101 + index:04d}")
        for index in range(2)
    ]
    projects.sort(key=lambda pair: pair[0].project_id)
    project_ids = [project.project_id for project, _contract in projects]
    contracts = {"first": [], "second": []}
    files = {"first": [], "second": []}
    for index, (project, contract) in enumerate(projects):
        contract.contract_id = f"PURE-A-{index}"
        other = Contract(
            project_contract_id=str(uuid4()), project_id=project.project_id,
            contract_id=f"PURE-B-{index}", contract_no=f"XSDD-20240101-{201 + index:04d}",
            amount_inc_tax=Decimal("100000.00"), included_in_total=True,
            status_mapping_state="mapped", status_mapping_version="v1",
            effective_from=date(2026, 1, 1), source="ledger", version=1,
        )
        db.add(other)
        for name, relation in (("first", contract), ("second", other)):
            contracts[name].append(relation.project_contract_id)
            files[name].append(_receipt(relation.contract_no, f"SK-PURE-{name}-{index}"))
    db.commit()
    files["first"].reverse()
    previews = {name: _preview(db, source_files) for name, source_files in files.items()}
    selected = {name: _rows_in_file_order(previews[name], source_files)
                for name, source_files in files.items()}
    assert [row["matched_project_id"] for row in selected["first"]] == project_ids[::-1]
    assert [row["matched_project_id"] for row in selected["second"]] == project_ids
    db.commit()
    entered, release = Event(), Event()
    pids, grants = {}, {"first": [], "second": []}
    marker = "maintenance_pure_concurrency_worker"

    def observe(conn, _cursor, statement, parameters, _context, _executemany):
        name = conn.info.get(marker)
        if name not in grants:
            return
        sql = statement.lower()
        values = list(parameters.values()) if isinstance(parameters, dict) else parameters
        if "pg_advisory_xact_lock(" in sql:
            if config.DATA_CHANGE_ADVISORY_LOCK_KEY in values:
                grants[name].append(("global", None))
            for value in values:
                if isinstance(value, str) and value.startswith("maintenance-receipt-ledger:"):
                    grants[name].append(("ledger", value.split(":", 1)[1]))
        if "maintenance_project_workbook_state" in sql and "for update" in sql:
            target = next(value for value in values
                          if isinstance(value, str) and value in project_ids)
            grants[name].append(("state", target))
            if name == "first" and not entered.is_set():
                entered.set()
                assert release.wait(30), "纯收款首个项目状态屏障超时"

    def worker(name):
        with SessionLocal() as session:
            connection_info = session.connection().info
            connection_info[marker] = name
            try:
                session.execute(text("SET LOCAL statement_timeout = '20s'"))
                session.execute(text("SET LOCAL lock_timeout = '15s'"))
                pids[name] = session.scalar(text("SELECT pg_backend_pid()"))
                return {"result": _apply_transfer(session, previews[name], selected[name])}
            except bulk.BulkImportConflict as exc:
                session.rollback()
                return {"conflict": exc.code}
            except DBAPIError as exc:
                session.rollback()
                return {"sqlstate": getattr(exc.orig, "sqlstate", None)}
            finally:
                connection_info.pop(marker, None)

    event.listen(engine, "after_cursor_execute", observe)
    cycle_seen = False
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
            def blocked(waiter, holder):
                return waiter in pids and holder in pids and observer.scalar(text(
                    "SELECT :holder = ANY(pg_blocking_pids(:waiter))"
                ), {"holder": pids[holder], "waiter": pids[waiter]})

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {"first": pool.submit(worker, "first")}
                try:
                    assert _until(lambda: entered.is_set() or futures["first"].done())
                    if not entered.is_set():
                        pytest.fail(f"首笔纯收款未取得项目状态：{futures['first'].result()}")
                    futures["second"] = pool.submit(worker, "second")
                    assert _until(lambda: blocked("second", "first") or futures["second"].done())
                    assert not futures["second"].done(), futures["second"].result()
                    assert pids["first"] != pids["second"]
                    release.set()

                    def finished():
                        nonlocal cycle_seen
                        cycle_seen |= bool(blocked("first", "second") and blocked("second", "first"))
                        return all(future.done() for future in futures.values())

                    assert _until(finished, timeout=22), "两笔多项目纯收款未按时完成"
                finally:
                    release.set()
    finally:
        event.remove(engine, "after_cursor_execute", observe)

    outcomes = {name: future.result() for name, future in futures.items()}
    assert not cycle_seen, (outcomes, grants)
    assert all("result" in outcome for outcome in outcomes.values()), outcomes
    for name, acquired in grants.items():
        assert not any(kind == "global" for kind, _target in acquired), grants
        ledger_order = list(dict.fromkeys(target for kind, target in acquired if kind == "ledger"))
        state_order = list(dict.fromkeys(target for kind, target in acquired if kind == "state"))
        assert ledger_order == sorted(contracts[name]), grants
        assert state_order == project_ids, grants
        first_state = next(index for index, (kind, _target) in enumerate(acquired) if kind == "state")
        assert all(acquired.index(("ledger", target)) < first_state
                   for target in contracts[name]), grants
        _assert_success(db, previews[name], outcomes[name]["result"], selected[name])
    assert dict(db.execute(select(WorkbookState.project_id, WorkbookState.revision)).all()) == {
        project_id: 2 for project_id in project_ids
    }
    receipt_rows = list(db.scalars(select(Receipt)))
    assert len(receipt_rows) == 4 and all(row.actual_amount == Decimal("10.00") for row in receipt_rows)
    assert set(row.project_contract_id for row in receipt_rows) == set(sum(contracts.values(), []))
    collection_rows = list(db.scalars(select(Collection)))
    assert len(collection_rows) == 4 and all(row.cumulative_amount == Decimal("10.00")
                                             for row in collection_rows)
    before = _facts(db)
    db.commit()
    for name in previews:
        assert _apply_transfer(db, previews[name], selected[name]) == outcomes[name]["result"]
    assert _facts(db) == before


def test_contract_number_correction_and_ledger_do_not_deadlock_or_duplicate_relation(db, monkeypatch):
    project, contract = _project_with_contract(db)
    project_id, project_code = project.project_id, project.project_code
    relation_id, version = contract.project_contract_id, contract.version
    new_number = "XSDD-20260731-0927"
    data = _ledger_workbook_with_rows([
        _occ_row(new_number, project_code, 113, plan_amount=50),
    ])
    db.commit()
    entered, release = Event(), Event()
    pids = {}
    prepare = operations._prepare_contract_expense_resync

    def pause_after_real_prepare(*args, **kwargs):
        envelope = prepare(*args, **kwargs)
        if args[0].info.get("contract_number_race") == "patch":
            entered.set()
            assert release.wait(30), "更正合同号已取得真实锁后的屏障超时"
        return envelope

    monkeypatch.setattr(operations, "_prepare_contract_expense_resync", pause_after_real_prepare)

    def worker(name):
        with SessionLocal() as session:
            try:
                if name == "ledger":
                    return {"result": _apply_ledger_workbook(session, data, backend_pids=pids)}
                session.info["contract_number_race"] = "patch"
                pids[name] = _session_budget(session)
                result = operations.update_contract(
                    session, project_contract_id=relation_id, version=version,
                    updates={"contract_no": new_number}, reason="更正合同编号",
                    operated_by="race-patch",
                )
                session.commit()
                return {"result": result}
            except DBAPIError as exc:
                session.rollback()
                return {"sqlstate": getattr(exc.orig, "sqlstate", None)}
            except ledger.LedgerBatchError as exc:
                session.rollback()
                return {"ledger_error": str(exc)}

    cycle_seen = False
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        def blocked(waiter, holder):
            return waiter in pids and holder in pids and observer.scalar(text(
                "SELECT :holder = ANY(pg_blocking_pids(:waiter))"
            ), {"holder": pids[holder], "waiter": pids[waiter]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {"patch": pool.submit(worker, "patch")}
            try:
                assert _until(lambda: entered.is_set() or futures["patch"].done())
                if not entered.is_set():
                    pytest.fail(f"合同号更正未取得真实锁：{futures['patch'].result()}")
                futures["ledger"] = pool.submit(worker, "ledger")
                assert _until(lambda: blocked("ledger", "patch") or futures["ledger"].done())
                assert not futures["ledger"].done(), futures["ledger"].result()
                assert pids["patch"] != pids["ledger"]
                release.set()

                def finished():
                    nonlocal cycle_seen
                    cycle_seen |= bool(blocked("patch", "ledger") and blocked("ledger", "patch"))
                    return all(future.done() for future in futures.values())

                assert _until(finished, timeout=22), "更正合同号与台账导入未按时完成"
            finally:
                release.set()

    outcomes = {name: future.result() for name, future in futures.items()}
    assert not cycle_seen, outcomes
    assert all("result" in outcome for outcome in outcomes.values()), outcomes
    patched, summary = outcomes["patch"]["result"], outcomes["ledger"]["result"]
    assert patched["contract_no"] == new_number and patched["version"] == version + 1
    assert summary["contracts_created"] == 0 and summary["contracts_updated"] == 1
    assert summary["milestones_created"] == 1 and summary["milestones_updated"] == 0
    db.expire_all()
    current = db.scalars(select(Contract).where(Contract.project_id == project_id)).one()
    assert current.project_contract_id == relation_id and current.contract_no == new_number
    assert current.included_in_total and current.amount_inc_tax == Decimal("113.00")
    assert current.version == version + 2
    assert (current.effective_from, current.effective_to) == (date(2026, 6, 8), date(2029, 12, 5))
    milestone = db.scalars(select(Milestone).where(Milestone.project_id == project_id)).one()
    assert milestone.project_contract_id == relation_id and milestone.is_active
    assert (milestone.sequence, milestone.planned_date, milestone.date_precision,
            milestone.planned_amount, milestone.version) == (1, date(2026, 10, 1), "month", Decimal("50.00"), 1)
    batch = db.get(LedgerBatch, milestone.ledger_batch_id)
    assert batch.status == "applied" and batch.applied_by == "race-ledger" and batch.applied_at is not None
    assert batch.contract_rows == 1 and batch.plan_rows == 1
    assert db.get(WorkbookState, project_id).revision == 2
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert db.scalar(select(func.count()).select_from(Collection)) == 0
