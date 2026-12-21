"""D-0079 返还类型由业务人员确认，件况、来源类别均不能代替。"""

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import engine
from app.models.maintenance_doc_import import MaintenanceRkdReturnLine as Receipt
from app.services import maintenance_return_receipts as ledger
from tests.conftest import _alembic_cfg
from tests.test_maintenance_return_receipts_api import _audit_rows, _client, _wbdd
from tests.test_return_receipt_import import apply, preview, project, workbook


def test_receipt_type_is_audited_versioned_and_included_in_replay(db, project):
    order = _wbdd(db, project=project, demand_qty=2)
    client = _client(db, username="type-test")
    base = f"/api/maintenance/projects/stable/{project.project_id}/return-receipts"
    body = {
        "pn": "TEST-PN", "qty": 2, "wbdd_no": order.order_no, "condition": "成品",
        "return_type": "unused", "idempotency_key": "return-type",
    }
    result = client.post(base, json=body)
    assert result.status_code == 201, result.text
    assert result.json()["return_type"] == "unused"
    receipt_id = result.json()["receipt_id"]
    url = f"/api/maintenance/return-receipts/{receipt_id}"
    assert client.post(base, json={**body, "return_type": "replaced"}).status_code == 409

    change = {"version": 1, "reason": "核实为旧件", "return_type": "replaced"}
    updated = client.patch(url, json=change)
    assert updated.status_code == 200, updated.text
    assert updated.json()["return_type"] == "replaced"
    assert updated.json()["version"] == 2
    assert client.patch(url, json=change).status_code == 409
    replay = client.post(base, json=body).json()
    assert replay["replayed"] and replay["return_type"] == "replaced"
    item = client.get(base).json()["items"][0]
    assert item["return_type"] == "replaced" and item["condition"] == "成品"
    assert item["qty"] == "2.000" and item["source_order_id"] == order.raw_order_id
    created, corrected = _audit_rows(db, receipt_id)
    assert created.after_json["request"]["return_type"] == "unused"
    assert corrected.before_json["return_type"] == "unused"
    assert corrected.after_json["return_type"] == "replaced"
    other = client.patch(url, json={"version": 2, "reason": "补件况", "condition": "坏品"})
    assert other.json()["return_type"] == "replaced"
    void = client.post(f"{url}/void", json={"version": 3, "reason": "退回录错"})
    assert void.json()["return_type"] == "replaced"


def test_old_client_and_pre_migration_requests_remain_replayable(db, project, monkeypatch):
    client = _client(db, username="old-client")
    base = f"/api/maintenance/projects/stable/{project.project_id}/return-receipts"
    body = {"pn": "TEST-PN", "qty": 1, "condition": "坏品", "idempotency_key": "old"}
    # Reproduce the legacy snapshot on insert. Audit rows are append-only.
    audit = ledger._audit

    def old_audit(db, *, after, **kwargs):
        old = {k: v for k, v in after.items() if k != "return_type"}
        old["request"] = {k: v for k, v in after["request"].items() if k != "return_type"}
        audit(db, after=old, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(ledger, "_audit", old_audit)
        row = client.post(base, json=body).json()
    assert row["return_type"] is None
    assert client.post(base, json=body).json()["replayed"]
    assert client.post(base, json={**body, "return_type": "unused"}).status_code == 409


def test_reject_invalid_return_types_on_create_and_update(db, project):
    client = _client(db, username="invalid-type")
    base = f"/api/maintenance/projects/stable/{project.project_id}/return-receipts"
    body = {"pn": "TEST-PN", "qty": 1}
    row = client.post(base, json=body).json()
    url = f"/api/maintenance/return-receipts/{row['receipt_id']}"
    for invalid in ("坏品", "", "unknown", ["unused"]):
        assert client.post(base, json={**body, "return_type": invalid}).status_code == 422
        assert client.patch(url, json={
            "version": 1, "reason": "无效类型", "return_type": invalid,
        }).status_code == 422
    with pytest.raises(ledger.ReturnReceiptValidation, match="返还类型"):
        ledger.register_receipt(
            db, project_id=project.project_id, **body, return_type="bad", operated_by="test"
        )
    with pytest.raises(ledger.ReturnReceiptValidation, match="返还类型"):
        ledger.update_receipt(
            db, receipt_id=row["receipt_id"], expected_version=1,
            updates={"return_type": "bad"}, reason="无效", operated_by="test",
        )
    assert len(_audit_rows(db, row["receipt_id"])) == 1


def test_import_does_not_infer_type_or_overwrite_manual_correction(db, project):
    apply(db, preview(db, workbook(condition="坏品")))
    client = _client(db, username="import-type")
    base = f"/api/maintenance/projects/stable/{project.project_id}/return-receipts"
    row = client.get(base).json()["items"][0]
    assert row["return_type"] is None
    url = f"/api/maintenance/return-receipts/{row['receipt_id']}"
    corrected = client.patch(url, json={
        "version": 1, "reason": "核对退回", "return_type": "unused",
    })
    assert corrected.status_code == 200, corrected.text
    apply(db, preview(db, workbook(condition="成品")), confirm_changes=True, reason="复测")
    row = client.get(base).json()["items"][0]
    assert row["return_type"] == "unused" and row["condition"] == "成品"
    assert row["version"] == 3
    assert _audit_rows(db, row["receipt_id"])[-1].after_json["return_type"] == "unused"
    cleared = client.patch(url, json={
        "version": 3, "reason": "待核对", "return_type": None,
    })
    assert cleared.status_code == 200 and cleared.json()["return_type"] is None


def test_migration_preserves_legacy_rows_and_protects_classified_receipts(db, project):
    apply(db, preview(db, workbook(condition="坏品")))
    db.close()
    cfg = _alembic_cfg()
    try:
        command.downgrade(cfg, "cf821e96dba4")
    finally:
        command.upgrade(cfg, "head")
    row = db.scalar(select(Receipt))
    assert row.test_result == "坏品" and row.return_type is None
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE maintenance_rkd_return_line SET return_type='invalid'"))
    db.rollback()
    row.return_type = "replaced"
    db.commit()
    db.close()
    with pytest.raises(DBAPIError, match="downgrade refused"):
        command.downgrade(cfg, "cf821e96dba4")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT return_type FROM maintenance_rkd_return_line")) == "replaced"
