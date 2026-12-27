"""Sales entry points acquire the data-change lock before shared business rows.

The two-session create-contract regression lives separately.  These cases use
real plans and executed PostgreSQL statements to cover orchestration boundaries,
especially a receipt plan that runs before the selected sales plan.
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import event, func, select

from app import config
from app.models.maintenance_project import (
    MaintenanceProjectAlias,
    MaintenanceProjectContract,
)
from app.models.maintenance_project_operations import (
    MaintenanceCollectionReceipt,
    MaintenanceCollectionSnapshot,
    MaintenanceProjectWorkbookState,
)
from app.models.sales import FSalesOrder
from app.models.system import SysAuditLog, SysImportBatch
from app.services import maintenance_bulk_import as bulk
from tests.test_maintenance_bulk_import import _ordinary_sales_workbook
from tests.test_maintenance_receipt_ledger_import import (
    ORDER_NO,
    _project_with_contract,
    _receipt_xlsx,
)


@contextmanager
def _executed_locks(db):
    """Observe successful SQL, distinguishing G from all other advisory keys."""
    observed = []
    engine = db.get_bind()

    def record(_conn, _cursor, statement, parameters, _context, _executemany):
        sql = statement.lower()
        values = parameters.values() if isinstance(parameters, dict) else parameters
        if (
            "pg_advisory_xact_lock(" in sql
            and config.DATA_CHANGE_ADVISORY_LOCK_KEY in values
        ):
            observed.append("global")
        if "maintenance_project_workbook_state" in sql and (
            "for update" in sql or sql.lstrip().startswith(("insert ", "update "))
        ):
            # Creating the concurrency row can also acquire a row/index lock.
            observed.append("state")
        if "f_sales_order" in sql and "for update" in sql:
            observed.append("sales")

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield observed
    finally:
        event.remove(engine, "after_cursor_execute", record)


def _assert_global_first(observed, *business_locks):
    assert "global" in observed, observed
    for business_lock in business_locks:
        assert business_lock in observed, observed
        assert observed.index("global") < observed.index(business_lock), observed


def _sales_case(
    db, tmp_path, *, amount=Decimal("100000.00"), order_no=ORDER_NO, raw_order_id="C-1",
):
    project, contract = _project_with_contract(db, contract_no=order_no)
    project.period_from = date(2026, 1, 1)
    project.period_to = date(2026, 12, 31)
    contract.contract_id = raw_order_id
    contract.amount_inc_tax = amount
    batch = SysImportBatch(
        filename="sales-source.xlsx", file_type="sales", file_hash=uuid4().hex,
        status="success",
    )
    db.add(batch)
    db.flush()
    sales = FSalesOrder(
        raw_order_id=contract.contract_id, order_no=order_no,
        order_date=date(2026, 1, 1), data_status=config.ACTIVE_STATUS,
        amount_ex_tax=Decimal("100.00"), tax_rate=Decimal("0.13"),
        import_batch_id=batch.id,
    )
    db.add(sales)
    db.commit()
    path = _ordinary_sales_workbook(
        tmp_path, order_no=order_no, raw_order_id=sales.raw_order_id,
        project_name="锁序销售来源项目",
    )
    return project, contract, sales, Path(path).read_bytes()


def _receipt_file():
    return "receipts.xlsx", _receipt_xlsx([
        (ORDER_NO, "SK-LOCK-1", date(2026, 1, 10), "10.00"),
    ])


def _apply_transfer(db, preview, rows=None):
    selected = preview["rows"] if rows is None else rows
    return bulk.apply_transfer(
        db, preview_token=preview["preview_token"],
        payload_hash=preview["payload_hash"], data_version=preview["data_version"],
        row_keys=[row["row_key"] for row in selected],
        operated_by="lock-order-test", real_operator=True,
    )


def _business_snapshot(db):
    return {
        "contracts": list(db.execute(select(
            MaintenanceProjectContract.project_contract_id,
            MaintenanceProjectContract.amount_inc_tax,
            MaintenanceProjectContract.version,
        ).order_by(MaintenanceProjectContract.project_contract_id))),
        "states": list(db.execute(select(
            MaintenanceProjectWorkbookState.project_id,
            MaintenanceProjectWorkbookState.revision,
            MaintenanceProjectWorkbookState.data_version,
        ).order_by(MaintenanceProjectWorkbookState.project_id))),
        "receipts": db.scalar(select(func.count()).select_from(MaintenanceCollectionReceipt)),
        "collections": db.scalar(select(func.count()).select_from(MaintenanceCollectionSnapshot)),
        "aliases": db.scalar(select(func.count()).select_from(MaintenanceProjectAlias)),
    }


def test_receipt_first_mixed_transfer_locks_global_before_receipt_state(db, tmp_path):
    project, contract, _sales, data = _sales_case(db, tmp_path)
    preview = bulk.preview_transfer(
        db, [_receipt_file(), ("sales.xlsx", data)], operated_by="lock-order-test",
    )
    # File order matters: the receipt adapter must really execute first.
    assert [row["filename"] for row in preview["rows"]] == ["receipts.xlsx", "sales.xlsx"]
    assert [row["action"] for row in preview["rows"]] == [
        "upsert_collection_snapshot", "update_contract",
    ]
    assert all(row["row_status"] == "ready" for row in preview["rows"])

    with _executed_locks(db) as observed:
        result = _apply_transfer(db, preview)

    _assert_global_first(observed, "state", "sales")
    assert observed.index("state") < observed.index("sales"), observed
    assert result["applied"] == 2
    db.expire_all()
    assert db.get(MaintenanceProjectContract, contract.project_contract_id).amount_inc_tax == Decimal("113.00")
    snapshot = db.scalar(select(MaintenanceCollectionSnapshot).where(
        MaintenanceCollectionSnapshot.project_id == project.project_id,
    ))
    assert snapshot is not None and snapshot.cumulative_amount == Decimal("10.00")
    assert db.scalar(select(func.count()).select_from(MaintenanceCollectionReceipt)) == 1


@pytest.mark.parametrize("include_unselected_sales", [False, True])
def test_receipt_only_selection_does_not_take_global_lock(
    db, tmp_path, include_unselected_sales,
):
    _project, contract, _sales, data = _sales_case(db, tmp_path)
    files = [_receipt_file()]
    if include_unselected_sales:
        files.append(("sales.xlsx", data))
    preview = bulk.preview_transfer(db, files, operated_by="lock-order-test")
    selected = [row for row in preview["rows"] if row["filename"] == "receipts.xlsx"]
    assert len(selected) == 1 and selected[0]["row_status"] == "ready"
    if include_unselected_sales:
        assert any(row["action"] == "update_contract" and row["row_status"] == "ready"
                   for row in preview["rows"])

    with _executed_locks(db) as observed:
        result = _apply_transfer(db, preview, selected)

    assert "state" in observed, observed
    assert "global" not in observed, observed
    assert "sales" not in observed, observed
    assert result["applied"] == 1
    db.expire_all()
    assert db.get(MaintenanceProjectContract, contract.project_contract_id).amount_inc_tax == Decimal("100000.00")
    assert db.scalar(select(func.count()).select_from(MaintenanceCollectionReceipt)) == 1


def test_failed_mixed_commit_rolls_back_before_retry(db, tmp_path, monkeypatch):
    _project, _contract, _sales, data = _sales_case(db, tmp_path)
    preview = bulk.preview_transfer(
        db, [_receipt_file(), ("sales.xlsx", data)], operated_by="lock-order-test",
    )
    batch_id = bulk._batch_id_from_transfer_token(preview["preview_token"])
    audits = select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.entity_type == "maintenance_bulk_import",
        SysAuditLog.entity_id == batch_id, SysAuditLog.action == "apply",
    )
    before = _business_snapshot(db)

    def fail_commit():
        db.flush()
        assert db.scalar(audits) == 1
        raise RuntimeError("模拟混合批提交失败")

    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="模拟混合批提交失败"):
            _apply_transfer(db, preview)
    assert not db.in_transaction()
    assert _business_snapshot(db) == before and db.scalar(audits) == 0
    batch = db.get(SysImportBatch, batch_id)
    assert batch.status == "processing" and not batch.report_json.get("result")
    assert _apply_transfer(db, preview)["applied"] == 2
    assert db.scalar(audits) == 1
    assert _business_snapshot(db)["receipts"] == 1


def test_successful_mixed_transfer_replay_does_not_relock_or_change_facts(db, tmp_path):
    _project, _contract, _sales, data = _sales_case(db, tmp_path)
    preview = bulk.preview_transfer(
        db, [_receipt_file(), ("sales.xlsx", data)], operated_by="lock-order-test",
    )
    assert len(preview["rows"]) == 2
    assert all(row["row_status"] == "ready" for row in preview["rows"])
    original = _apply_transfer(db, preview)
    before = _business_snapshot(db)
    db.commit()  # Replay must start in a fresh transaction with no prior G lock.

    with _executed_locks(db) as observed:
        replay = _apply_transfer(db, preview)

    assert replay == original
    assert observed == [], observed
    assert _business_snapshot(db) == before


def test_multirow_sales_transfer_bumps_each_project_once_and_replays(db, tmp_path):
    first_project, _first_contract, _first_sales, first_data = _sales_case(db, tmp_path)
    second_project, _second_contract, _second_sales, second_data = _sales_case(
        db, tmp_path, order_no="XSDD-20240101-0002", raw_order_id="C-2",
    )
    project_ids = {first_project.project_id, second_project.project_id}
    # Reverse source order so the adapter handles a real multirow plan.
    workbook = load_workbook(BytesIO(second_data))
    first_workbook = load_workbook(BytesIO(first_data))
    workbook.active.append(next(first_workbook.active.iter_rows(min_row=3, values_only=True)))
    stream = BytesIO()
    workbook.save(stream)
    preview = bulk.preview_transfer(
        db, [("multi-sales.xlsx", stream.getvalue())], operated_by="lock-order-test",
    )
    assert len(preview["rows"]) == 2
    assert all(row["row_status"] == "ready" and row["action"] == "update_contract"
               for row in preview["rows"])
    assert list(db.scalars(select(MaintenanceProjectWorkbookState))) == []
    db.commit()

    with _executed_locks(db) as observed:
        original = _apply_transfer(db, preview)

    _assert_global_first(observed, "sales", "state")
    assert original["applied"] == 2 and set(original["project_ids"]) == project_ids
    assert dict(db.execute(select(
        MaintenanceProjectWorkbookState.project_id,
        MaintenanceProjectWorkbookState.revision,
    )).all()) == {project_id: 1 for project_id in project_ids}
    assert list(db.scalars(select(MaintenanceProjectContract.amount_inc_tax))) == [
        Decimal("113.00"), Decimal("113.00"),
    ]
    before = _business_snapshot(db)
    db.commit()

    with _executed_locks(db) as replay_locks:
        replay = _apply_transfer(db, preview)

    assert replay == original and replay_locks == []
    assert _business_snapshot(db) == before


def test_legacy_single_sales_preview_locks_global_before_sales_row(db, tmp_path):
    _project, contract, sales, data = _sales_case(db, tmp_path)
    preview = bulk.preview(
        db, data, "sales.xlsx", operated_by="lock-order-test", operation_key="single-sales",
    )
    assert [operation["action"] for operation in preview["operations"]] == ["update_contract"]
    assert preview["operations"][0]["sales_order_id"] == sales.id

    with _executed_locks(db) as observed:
        result = bulk.apply_preview(
            db, preview["batch_id"], commit_token=preview["commit_token"],
            plan_hash=preview["plan_hash"], operated_by="lock-order-test",
        )

    _assert_global_first(observed, "sales", "state")
    assert result["status"] == "success" and result["written"] == 1
    db.expire_all()
    assert db.get(MaintenanceProjectContract, contract.project_contract_id).amount_inc_tax == Decimal("113.00")


def test_amount_noop_sales_adapter_still_locks_global_before_alias_write(db, tmp_path):
    project, contract, sales, data = _sales_case(db, tmp_path, amount=Decimal("113.00"))
    artifact = bulk.build_preview(db, data, "sales.xlsx")
    assert [operation["action"] for operation in artifact.plan["operations"]] == ["noop"]
    assert artifact.plan["operations"][0]["sales_order_id"] == sales.id
    assert db.scalar(select(func.count()).select_from(MaintenanceProjectAlias)) == 0
    db.commit()

    with _executed_locks(db) as observed:
        result = bulk.SalesContractAmountAdapter().apply_plan(
            db, artifact.plan, operated_by="lock-order-test", audit_reason="noop alias lock order",
        )
        db.commit()

    _assert_global_first(observed, "sales", "state")
    assert result["noop"] == 1 and result["written"] == 0
    db.expire_all()
    alias = db.scalar(select(MaintenanceProjectAlias).where(
        MaintenanceProjectAlias.project_id == project.project_id,
        MaintenanceProjectAlias.alias_name == "锁序销售来源项目",
    ))
    assert alias is not None
    assert db.get(MaintenanceProjectContract, contract.project_contract_id).amount_inc_tax == Decimal("113.00")
