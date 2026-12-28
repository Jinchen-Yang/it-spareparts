"""D-0085. Handoff commands and immutable results share a PostgreSQL transaction."""
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.maintenance_doc_import import MaintenanceRkdReturnLine


_FIELDS = (
    "handoff_id", "part_id", "pn", "condition", "qty", "received_qty",
    "remaining_qty", "status", "version", "created_at", "updated_at",
)
_COLUMNS = ", ".join("h." + name for name in _FIELDS)


def list_for_receipt(db: Session, row: MaintenanceRkdReturnLine) -> dict:
    # One snapshot for the available quantity and all receipts from the warehouse.
    # A transferred source must not expose the former project's canceled handoffs.
    results = db.execute(text(f"""
        SELECT c.available_qty, {_COLUMNS}
        FROM (VALUES (CAST(:receipt AS text), CAST(:project AS text))) AS src(receipt_id,project_id)
        LEFT JOIN unified.return_capacity c USING (receipt_id,project_id)
        LEFT JOIN unified.itsp_return_handoffs h USING (receipt_id,project_id)
        ORDER BY h.created_at DESC,h.handoff_id DESC
    """), {"receipt": row.rkd_line_id, "project": row.project_id}).mappings().all()
    available = results[0]["available_qty"]
    reason = None
    if available is None:
        reason = "仅有效、已核实的换下旧件可交接，请核对零件主档、实收数量和来源。"
    elif available == 0:
        reason = "实收件数已全部送修或交接。"
    return {
        "receipt_version": row.version,
        "available_qty": available or 0,
        "unavailable_reason": reason,
        "handoffs": [
            {k: item[k] for k in _FIELDS} for item in results if item["handoff_id"] is not None
        ],
    }


def create(
    db: Session, *, receipt_id: str, version: int, qty: int, operator: str, idempotency_key: str,
) -> dict:
    return dict(db.execute(text(f"""
        SELECT {_COLUMNS} FROM unified.send_return(:receipt,:version,:qty,:actor,:key) h
    """), {
        "receipt": receipt_id, "version": version, "qty": qty,
        "actor": operator, "key": idempotency_key,
    }).mappings().one())


def withdraw(
    db: Session, *, receipt_id: str, handoff_id: UUID, version: int, operator: str, idempotency_key: str,
) -> dict:
    return dict(db.execute(text(f"""
        SELECT {_COLUMNS} FROM unified.withdraw_return(:receipt,:handoff,:version,:actor,:key) h
    """), {
        "receipt": receipt_id, "handoff": handoff_id, "version": version,
        "actor": operator, "key": idempotency_key,
    }).mappings().one())
