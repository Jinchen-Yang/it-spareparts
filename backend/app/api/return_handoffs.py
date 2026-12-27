"""实名维保返件交接。与返还收货台账使用同一项目范围、锁顺序和失败审计。"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.api.maintenance_bad_returns import _real_operator
from app.api.maintenance_project_scope import enforce_maintenance_project_access
from app.api.maintenance_return_receipts import (
    ReceiptAuditRoute,
    _lock_receipt_write_context,
    _locked_receipt_editor,
    _raise_service_error,
)
from app.auth import current_identity
from app.config import get_settings
from app.db import get_db
from app.maintenance_boss import require_maintenance_boss
from app.security import UserContext, get_current_user_context, record_access_log, require_action, require_page
from app.services import maintenance_return_receipts as receipts
from app.services import return_handoffs
from app.services.maintenance_repair import lock_parts


def _require_enabled() -> None:
    settings = get_settings()
    if not settings.unified_mode or not settings.unified_return_handoffs_enabled:
        raise HTTPException(404, "页面不存在")


router = APIRouter(
    prefix="/maintenance/return-receipts", tags=["maintenance"], route_class=ReceiptAuditRoute,
    dependencies=[Depends(_require_enabled), Depends(require_maintenance_boss),
                  Depends(require_page("page_maintenance"))],
)


class HandoffCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int = Field(ge=1, le=2147483647, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=128)


class HandoffCreate(HandoffCommand):
    qty: int = Field(gt=0, le=2147483647, strict=True)


@router.get("/{receipt_id}/handoffs")
def list_handoffs(
    receipt_id: str = Path(min_length=1, max_length=36),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        receipts.lock_receipt_context(db)
        row = receipts.lock_receipt_row(db, receipt_id)
        enforce_maintenance_project_access(db, project_id=row.project_id, ctx=ctx)
        result = return_handoffs.list_for_receipt(db, row)
    except (receipts.ReturnReceiptError, DBAPIError) as exc:
        _raise_service_error(exc)
        raise
    record_access_log(ctx, "list_handoffs", "maintenance_return_receipt", {"receipt_id": receipt_id})
    return result


def _write(
    db: Session, ident: dict, receipt_id: str, body: HandoffCommand, handoff_id: UUID | None = None,
) -> dict:
    try:
        _lock_receipt_write_context(db)
        peek = db.get(receipts.MaintenanceRkdReturnLine, receipt_id)
        if peek is None:
            raise HTTPException(404, "返还记录不存在")
        operator = _real_operator(db, ident)
        part_id = peek.part_id
        lock_parts(db, [part_id])
        row = receipts.lock_receipt_row(db, receipt_id)
        if part_id != row.part_id:
            raise HTTPException(409, "返还型号已改变，请刷新后重试")
        ctx = _locked_receipt_editor(db, ident, operator)
        enforce_maintenance_project_access(db, project_id=row.project_id, ctx=ctx)
        if isinstance(body, HandoffCreate):
            payload = return_handoffs.create(
                db, receipt_id=receipt_id, operator=operator, **body.model_dump(),
            )
        else:
            assert handoff_id is not None
            payload = return_handoffs.withdraw(
                db, receipt_id=receipt_id, handoff_id=handoff_id, operator=operator, **body.model_dump(),
            )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        if isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) in {"P0001", "23505"}:
            raise HTTPException(409, "交接状态、实收可用量或请求标识冲突，请刷新后核对") from exc
        _raise_service_error(exc)
        raise
    details = {"receipt_id": receipt_id, "handoff_id": str(payload["handoff_id"])}
    if isinstance(body, HandoffCreate):
        record_access_log(ctx, "send_handoff", "maintenance_return_receipt", details)
    else:
        record_access_log(ctx, "withdraw_handoff", "maintenance_return_receipt", details)
    return payload


@router.post("/{receipt_id}/handoffs",
             dependencies=[Depends(require_action("action_maintenance_bad_return_manage"))])
def send_handoff(
    body: HandoffCreate,
    receipt_id: str = Path(min_length=1, max_length=36),
    db: Session = Depends(get_db),
    ident: dict = Depends(current_identity),
) -> dict:
    return _write(db, ident, receipt_id, body)


@router.post("/{receipt_id}/handoffs/{handoff_id}/withdraw",
             dependencies=[Depends(require_action("action_maintenance_bad_return_manage"))])
def withdraw_handoff(
    body: HandoffCommand,
    handoff_id: UUID,
    receipt_id: str = Path(min_length=1, max_length=36),
    db: Session = Depends(get_db),
    ident: dict = Depends(current_identity),
) -> dict:
    return _write(db, ident, receipt_id, body, handoff_id)
