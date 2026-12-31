"""D-0085. Run the real handoff DDL inside the disposable pytest transaction.

The normal backend suite owns its test schema, without cluster-wide CREATEROLE.
Role grants themselves are exercised by the unified stack isolation tests.
"""
import re
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.api.return_handoffs import HandoffCreate
from app.models.maintenance_repair import MaintenanceRepairRecord, MaintenanceRepairRecordSource
from app.services import return_handoffs
from app.services.maintenance_repair import active_deducted
from tests.test_maintenance_analytics import _part, _project
from tests.test_maintenance_return_metrics import _receipt


def _install_return_views(db):
    script = (Path(__file__).resolve().parents[2] / "ops/unified/sql/20_returns.sql").read_text("utf8")
    ddl = re.sub(r"(?m)^(BEGIN;|COMMIT;|SET LOCAL ROLE \w+;|RESET ROLE;|\\.*)$", "", script)
    ddl = re.sub(r"(?m)^(?:GRANT|REVOKE)\b[^;]+;", "", ddl)
    with db.connection().connection.driver_connection.cursor() as cursor:
        cursor.execute(ddl)
    db.execute(text("SET LOCAL search_path TO public"))


@pytest.fixture
def receipt(db):
    db.execute(text("CREATE SCHEMA unified"))
    _install_return_views(db)
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    row = _receipt(db, _project(db, "HANDOFF"), _part(db, "SAFE-PN"), "6")
    row.return_type = "replaced"
    row.note = "private"
    db.flush()
    return row


@pytest.mark.parametrize("value", [None, False, True, 0, -1, 1.5, "1"])
def test_positive_integer_only(value):
    with pytest.raises(ValidationError):
        HandoffCreate(version=1, qty=value, idempotency_key="key")


def _send(db, row, qty, key="send", version=1):
    return return_handoffs.create(
        db, receipt_id=row.rkd_line_id, version=version, qty=qty,
        operator="real", idempotency_key=key,
    )


def _list(db, row):
    return return_handoffs.list_for_receipt(db, row)


def _withdraw(db, row, sent, version=1):
    return return_handoffs.withdraw(
        db, receipt_id=row.rkd_line_id, handoff_id=sent["handoff_id"],
        version=version, operator="real", idempotency_key="withdraw",
    )


def test_eligibility_and_reimport_guards(db, receipt):
    for field, value in [
        ("return_type", None), ("return_type", "unused"), ("part_id", None),
        ("receipt_kind", "machine"), ("review_required", True), ("qty", 1.5),
        ("pn", "UNRESOLVED"),
    ]:
        original = getattr(receipt, field)
        setattr(receipt, field, value)
        db.flush()
        assert _list(db, receipt)["available_qty"] == 0
        with pytest.raises(DBAPIError), db.begin_nested():
            _send(db, receipt, 1)
        setattr(receipt, field, original)
        db.flush()
    with pytest.raises(DBAPIError), db.begin_nested():
        _send(db, receipt, 1, version=2)
    sent = _send(db, receipt, 4)
    assert sent["status"] == "pending"
    assert _send(db, receipt, 4) == sent
    with pytest.raises(DBAPIError), db.begin_nested():
        _send(db, receipt, 3)
    for change in ("qty=1", "return_type=NULL", "review_required=true", "test_result='废品'"):
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(text(f"UPDATE maintenance_rkd_return_line SET {change}"))
    assert _withdraw(db, receipt, sent)["status"] == "withdrawn"
    assert _list(db, receipt)["available_qty"] == 6
    assert active_deducted(db, receipt.rkd_line_id) == 0


def test_shared_capacity_and_partial_rejection(db, receipt):
    record = MaintenanceRepairRecord(
        record_no="WX00000001", wire_unit_id=1, part_id=receipt.part_id,
        pn=receipt.pn, fixed_qty=0, scrap_qty=2, operator="repairer",
    )
    db.add(record)
    db.flush()
    source = MaintenanceRepairRecordSource(record_id=record.record_id, receipt_id=receipt.rkd_line_id, qty=2)
    db.add(source)
    db.flush()
    assert _list(db, receipt)["available_qty"] == 4
    with pytest.raises(DBAPIError), db.begin_nested():
        _send(db, receipt, 5)
    sent = _send(db, receipt, 4)
    assert active_deducted(db, receipt.rkd_line_id) == 6
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE maintenance_repair_record_source SET qty=3"))
    params = {"id": sent["handoff_id"], "actor": uuid4()}
    receive = text("SELECT * FROM unified.receive_return(:id,1,1,:actor,'receive')")
    first = db.execute(receive, params).mappings().one()
    assert not first["replayed"] and first["remaining_qty"] == 3
    assert first["status"] == "partial"
    assert set(first) == set(sent) | {"event_id", "replayed"}
    assert set(sent) == {
        "handoff_id", "part_id", "pn", "condition", "qty", "received_qty",
        "remaining_qty", "status", "version", "created_at", "updated_at",
    }
    with pytest.raises(DBAPIError), db.begin_nested():
        _withdraw(db, receipt, sent, version=2)
    rejected = db.execute(text(
        "SELECT * FROM unified.reject_return(:id,2,:actor,'reject')"
    ), params).mappings().one()
    assert rejected["status"] == "rejected"
    assert rejected["received_qty"] == 1 and rejected["remaining_qty"] == 0
    assert dict(db.execute(receive, params).mappings().one()) == {**first, "replayed": True}
    assert _list(db, receipt)["available_qty"] == 3
    assert active_deducted(db, receipt.rkd_line_id) == 3
    assert db.scalar(text("SELECT count(*) FROM unified.return_events")) == 3


def test_receiving_does_not_invent_repair_capacity(db, receipt):
    receipt.test_result = None
    db.flush()
    sent = _send(db, receipt, 3)
    assert active_deducted(db, receipt.rkd_line_id) == 0
    assert _list(db, receipt)["available_qty"] == 3
    params = {"id": sent["handoff_id"], "actor": uuid4()}
    result = db.execute(text(
        "SELECT * FROM unified.receive_return(:id,1,3,:actor,'full')"
    ), params).mappings().one()
    assert result["status"] == "received" and result["remaining_qty"] == 0
    assert _list(db, receipt)["available_qty"] == 3
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("SELECT * FROM unified.receive_return(:id,2,1,:actor,'extra')"), params)


@pytest.mark.parametrize("unified, enabled", [(False, True), (True, False), (False, False)])
def test_optional_gate_requires_both_switches(monkeypatch, unified, enabled):
    from fastapi import HTTPException
    from app.api.return_handoffs import _require_enabled
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "unified_mode", unified)
    monkeypatch.setattr(get_settings(), "unified_return_handoffs_enabled", enabled)
    with pytest.raises(HTTPException) as exc:
        _require_enabled()
    assert exc.value.status_code == 404


def test_new_orders_and_imported_sources(db, receipt):
    from app.models.maintenance_project import MaintenanceProject
    from app.models.dimensions import DimPart
    from app.models.maintenance_repair_orders import MaintenanceRepairOrder, MaintenanceRepairOrderLine
    from app.models.system import SysUser

    row = _receipt(
        db, db.get(MaintenanceProject, receipt.project_id), db.get(DimPart, receipt.part_id),
        "5", source="rkd_import",
    )
    row.return_type = "replaced"
    actor = SysUser(username="supervisor", password_hash="unused", role="readonly")
    db.add(actor)
    db.flush()
    order = MaintenanceRepairOrder(
        id=str(uuid4()), creator_id=actor.id, mode="internal", route="pool", note="",
    )
    order.lines.append(MaintenanceRepairOrderLine(
        position=0, pn=row.pn, qty=2, description="test", source_receipt_id=row.rkd_line_id,
        source_head_no=row.head_no, source_version=row.version, source_reserved_qty=2,
    ))
    db.add(order)
    db.flush()
    assert _list(db, row)["available_qty"] == 3
    _send(db, row, 3)
    # D-0089. Even at zero balance a new reference or a correction consumes nothing extra.
    db.execute(text("UPDATE maintenance_repair_order_line SET qty=8"))
    order.lines.append(MaintenanceRepairOrderLine(
        position=1, pn=row.pn, qty=9, description="reference", source_receipt_id=row.rkd_line_id,
        source_head_no=row.head_no, source_version=row.version,
    ))
    db.flush()
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE maintenance_repair_order_line SET source_reserved_qty=4 WHERE position=0"))
    assert active_deducted(db, row.rkd_line_id) == 5
    assert _list(db, row)["available_qty"] == 0
    assert _list(db, receipt)["available_qty"] == 6
    # A rollback in the receiving warehouse must leave neither an allocation nor an event.
    with db.begin_nested() as transaction:
        db.execute(text("""
            SELECT * FROM unified.receive_return(
                (SELECT handoff_id FROM unified.shop_return_handoffs),1,1,:actor,'rollback')
        """), {"actor": uuid4()})
        transaction.rollback()
    assert _list(db, row)["handoffs"][0]["received_qty"] == 0
    assert db.scalar(text("SELECT COUNT(*) FROM unified.return_events")) == 1


def test_project_scope_and_fallback_cannot_authorize_handoff(db, receipt):
    from fastapi import HTTPException
    from app.api.return_handoffs import list_handoffs, send_handoff
    from app.security import UserContext

    outside = UserContext(user_id="not-assigned", role="readonly", is_authenticated=True)
    with pytest.raises(HTTPException) as denied:
        list_handoffs(receipt.rkd_line_id, db, outside)
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as fallback:
        send_handoff(
            HandoffCreate(version=1, qty=1, idempotency_key="key"), receipt.rkd_line_id, db,
            {"authn": "sys_user", "sub": "shared", "fb": True},
        )
    assert fallback.value.status_code == 403
