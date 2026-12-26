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
from sqlalchemy.exc import DBAPIError

from app.db import SessionLocal, engine
from app.models.maintenance_manager import MaintenanceCollectionMilestone as Milestone
from app.models.maintenance_project import MaintenanceProjectContract as Contract
from app.models.maintenance_project import MaintenanceProjectAuditLog
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit as OperationAudit,
    MaintenanceProjectWorkbookOperation as WorkbookOperation,
    MaintenanceProjectWorkbookState as WorkbookState,
)
from app.models.sales import FSalesOrder
from app.models.system import SysAuditLog, SysImportBatch
from app.services import maintenance_bulk_import as bulk
from app.services import maintenance_project_master_workbook as master
from app.services import maintenance_project_operations as operations
from tests.test_maintenance_bulk_import import _ordinary_sales_workbook
from tests.test_maintenance_project_master_v2_editable import _make_project_with_line


class _ObservedContractDeadlock(Exception):
    """Only an observed wait cycle ending in PostgreSQL 40P01 is expected."""


def _wait_until(predicate, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.mark.xfail(
    strict=True, raises=_ObservedContractDeadlock,
    reason="Batch 0: 批传持销售行、总表持全局锁时发生 40P01；Batch 1 修复后移除此标记",
)
def test_bulk_and_master_plan_create_one_contract_without_deadlock(db, tmp_path, monkeypatch):
    project, _part, order, _line = _make_project_with_line(db)
    project_id = project.project_id
    number = f"XSDD-RACE-{uuid.uuid4().hex[:12].upper()}"
    raw_id = f"race-sale-{uuid.uuid4().hex}"
    # Remove only the helper's own contract; unrelated data is never inspected
    # or cleared. Both real previews must see an assigned XSDD with no contract.
    db.delete(db.scalars(select(Contract).where(Contract.project_id == project_id)).one())
    project.period_from = date(2026, 1, 1)
    order.linked_sales_order_no = number
    source_batch = SysImportBatch(
        filename="race-source.xlsx", file_type="sales", file_hash=uuid.uuid4().hex,
        status="success",
    )
    db.add(source_batch)
    db.flush()
    db.add(FSalesOrder(
        raw_order_id=raw_id, order_no=number, import_batch_id=source_batch.id,
        amount_ex_tax=Decimal("100"), tax_rate=Decimal("0.13"), data_status="已生效",
    ))
    db.commit()
    filename = _ordinary_sales_workbook(
        tmp_path, order_no=number, raw_order_id=raw_id, project_name=project.display_name,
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
    db.commit()  # Workers use independent real connections, never this Session.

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
                wait = observer.execute(text(
                    "SELECT wait_event = 'advisory' AS advisory, "
                    "query ILIKE '%f_sales_order%' AND query ILIKE '%FOR UPDATE%' AS sales_row "
                    "FROM pg_stat_activity WHERE pid = :pid"
                ), {"pid": backend_pids["master"]}).one()
                assert wait.advisory or wait.sales_row, "总表必须等待全局锁或真实销售行锁"
                release.set()
                cycle = False
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not any(f.done() for f in futures.values()):
                    if blocked("bulk", "master") and blocked("master", "bulk"):
                        cycle = True
                        break
                    time.sleep(0.01)
                # Drain both requests before looking at failures: no worker or
                # transaction can outlive fixture cleanup, even when one fails.
                errors = {name: future.exception(timeout=25) for name, future in futures.items()}
            finally:
                release.set()
                # Statement/lock timeouts also bound cleanup after a failed
                # coordination assertion; exiting the pool joins both workers.

    for error in errors.values():
        if error is not None and not (
            isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) == "40P01"
        ):
            raise error
    deadlocks = [error for error in errors.values() if error is not None]
    if deadlocks:
        assert len(deadlocks) == 1 and cycle and wait.sales_row
        assert db.scalar(select(func.count()).select_from(Contract).where(
            Contract.project_id == project_id, Contract.contract_no == number,
        )) == 1
        # The deadlock victim must leave no partial completion evidence.
        master_succeeded = errors["master"] is None
        assert db.scalar(select(func.count()).select_from(Milestone).where(
            Milestone.project_id == project_id,
        )) == int(master_succeeded)
        assert db.scalar(select(func.count()).select_from(WorkbookOperation).where(
            WorkbookOperation.project_id == project_id, WorkbookOperation.operation_type == "file_apply",
        )) == int(master_succeeded)
        assert db.scalar(select(func.count()).select_from(OperationAudit).where(
            OperationAudit.project_id == project_id, OperationAudit.entity_type == "master_workbook_operation",
            OperationAudit.action == "apply_completed",
        )) == int(master_succeeded)
        failed_or_completed_batch = db.get(
            SysImportBatch, bulk._batch_id_from_transfer_token(arguments["preview_token"]),
        )
        assert failed_or_completed_batch.status == ("processing" if errors["bulk"] else "success")
        assert bool(failed_or_completed_batch.report_json.get("result")) == (errors["bulk"] is None)
        raise _ObservedContractDeadlock("已观察双向锁等待，PostgreSQL 返回 SQLSTATE 40P01") from deadlocks[0]

    assert wait.advisory and not cycle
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
