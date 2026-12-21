"""统一返还收货台账（2026-09-11 拍板口径）。

页面手工登记与（后续）RKD 入库导入共用 maintenance_rkd_return_line 一张台账：
- 归属：project 必填；source_order_id 可空（未关联需求单，补选只改归属不重复计数）。
- 统计：项目总量 = Σ(active)，按本项目有效需求单归集，空关联及失效关联计未关联。
- 手工登记即视为已收到返件；数量限正整数（§5.2 拍板）；件况不影响数量。
- 修改/作废走版本 CAS + maintenance_project_operation_audit 留痕（前后值、原因、操作人）。
- 旧坏件口径按导入来源、坏品件况和有效状态筛选；修改导入事实会同步改变
  旧读模型的结果，手工来源不会进入旧指标，前置库账本不受影响。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha1
from uuid import uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY, RKD_RETURN_CATEGORIES, RKD_RETURN_TEST_RESULTS
from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_doc_import import MaintenanceDocLineRow, MaintenanceRkdReturnLine
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit,
)
from app.models.maintenance_source_assignment import (
    MaintenanceSourceOrderAssignment,
)
from app.models.system import SysUser
from app.services.query_filters import active_beta_maintenance_orders
from app.services.maintenance_return_request_summary import (
    MAX_BATCH_SIZE, ReturnSummaryError, summarize_demand_returns,
)

MANUAL_CONDITIONS = ("成品", "坏品", "废品")

# 凭据字段上限（v1.36）：扫描多个 SN/快递单需要长文本；DB 列为 Text。
_EVIDENCE_REF_MAX = 16384

ALLOWED_UPDATE_FIELDS = frozenset(
    {
        "project_id",
        "wbdd_no",
        "source_order_id",
        "confirm_qty",
        "pn",
        "part_id",
        "description",
        "qty",
        "condition",
        "return_type",
        "note",
        "evidence_ref",
        "occurred_at",
        "serial_numbers",
    }
)

_AUDIT_ENTITY_TYPE = "return_receipt"


def legacy_bad_return_filter() -> tuple:
    """旧坏件口径（D-14 分子）：只看 rkd_import 来源 + 坏品类件况 + 有效行。

    台账统一后本表会出现手工行（source='manual'）与「件况全收」导入行
    （成品也入账）；旧口径消费方（返还率 / boss 坏件回收 / PN 分析 / 回收清单）
    保留原指标定义（先并存后切换，计划 §3.4）。这不是历史快照：被更正的
    导入数量、件况、项目和作废状态会反映在这些实时读模型中。
    """
    return (
        MaintenanceRkdReturnLine.source == "rkd_import",
        MaintenanceRkdReturnLine.test_result.in_(RKD_RETURN_TEST_RESULTS),
        MaintenanceRkdReturnLine.line_status == "active",
        # Historical rows already passed the old importer's category allowlist.
        # New source evidence must explicitly retain that same category scope.
        or_(MaintenanceRkdReturnLine.source_payload.is_(None),
            MaintenanceRkdReturnLine.source_payload["category"].astext.in_(RKD_RETURN_CATEGORIES)),
    )


class ReturnReceiptError(RuntimeError):
    """返还台账操作失败。"""


class ReturnReceiptNotFound(ReturnReceiptError):
    """返还记录或项目不存在。"""


class ReturnReceiptConflict(ReturnReceiptError):
    """版本冲突或状态不允许该操作。"""


class ReturnReceiptDataBusy(ReturnReceiptConflict):
    """另一个事务正在独占更新维保数据。"""


class ReturnReceiptValidation(ReturnReceiptError):
    """入参不合法。"""


class ReturnReceiptCapacityConflict(ReturnReceiptConflict):
    """Stable business conflict, shared by HTTP commands and import plans."""

    def __init__(self, code: str, message: str, details: dict):
        self.code = code
        self.details = details
        super().__init__(message)


def lock_receipt_demands(db: Session, source_order_ids: set[str]) -> None:
    """After context/project/existing receipt locks; never lock more receipts after this.

    Distinct namespace and sorted stable IDs serialize even an empty ledger.
    Demand/ownership writers already hold the exclusive data-change context.
    """
    for source_order_id in sorted(source_order_ids):
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"return-capacity:{source_order_id}"})


def check_receipt_capacity(
    db: Session, *, project_id: str, source_order_id: str | None,
    requested: Decimal, old_source_order_id: str | None = None,
    old_qty: Decimal = Decimal(0), old_project_id: str | None = None,
    additional_qty: Decimal = Decimal(0),
    old_receipt_id: str | None = None,
) -> None:
    """Check a proposed row without mutation. Caller owns locks and transaction.

    additional_qty combines planned reductions and preceding accepted increases
    for this target, not a second N/R computation. Same-owner non-increases remain legal
    even for a historically overfull or unknown basis.
    """
    if source_order_id is None:
        return
    if not requested.is_finite() or requested <= 0:
        raise ReturnReceiptValidation("请先更正异常收货数量")
    same_owner = (source_order_id == old_source_order_id
                  and project_id == old_project_id)
    if same_owner and old_qty.is_finite() and requested <= old_qty:
        return
    # A non-increasing transfer may repair one of several stale links. For an
    # increase (or corrupt original qty) every *other* link must already agree.
    transfer = (old_receipt_id and source_order_id == old_source_order_id
                and old_project_id != project_id)
    nonincreasing_transfer = transfer and old_qty.is_finite() and requested <= old_qty
    summary = summarize_demand_returns(
        db, source_order_ids=[source_order_id], allowed_project_ids=[project_id],
        exclude_receipt_id=old_receipt_id if transfer or (same_owner and not old_qty.is_finite()) else None,
        transfer_order_id=source_order_id if nonincreasing_transfer else None,
    ).get(source_order_id)
    details = {
        "demand_order_id": source_order_id,
        "order_no": summary.order_no if summary else None,
        "N": _qty(summary.demand_qty) if summary and summary.demand_qty is not None else None,
        "R": _qty(summary.received_qty) if summary and summary.received_qty is not None else None,
        "requested": _qty(requested), "remaining": None,
    }
    if summary is None or summary.basis_state != "complete":
        raise ReturnReceiptCapacityConflict(
            "return_capacity_unknown", "需求单数量基数不完整、已失效或归属异常，不能增加关联收货，请先核对",
            details,
        )
    prior = old_qty if same_owner and old_qty.is_finite() else Decimal(0)
    received = summary.received_qty + additional_qty - prior
    remaining = max(summary.demand_qty - received, Decimal(0))
    details["R"] = _qty(received)
    details["remaining"] = _qty(remaining)
    if requested > remaining:
        def display(value):
            return format(value, "f").rstrip("0").rstrip(".") if "." in format(value, "f") else str(value)
        raise ReturnReceiptCapacityConflict(
            "return_capacity_exceeded",
            f"需求单 {summary.order_no or source_order_id} 下单量 {display(summary.demand_qty)}，"
            f"已收 {display(received)}，本次最多还能录入 {display(remaining)}，当前提交 {display(requested)}",
            details,
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _qty(value: Decimal) -> str:
    return format(value, ".3f")


def _audit(
    db: Session,
    *,
    project_id: str,
    entity_id: str,
    action: str,
    before: dict | None,
    after: dict | None,
    reason: str,
    operated_by: str,
) -> None:
    db.add(
        MaintenanceProjectOperationAudit(
            project_id=project_id,
            entity_type=_AUDIT_ENTITY_TYPE,
            entity_id=entity_id,
            action=action,
            before_json=before,
            after_json=after,
            reason=reason,
            operated_by=operated_by,
        )
    )


def _receipt_dict(row: MaintenanceRkdReturnLine, order_no: str | None = None) -> dict:
    return {
        "receipt_id": row.rkd_line_id,
        "project_id": row.project_id,
        "source": row.source,
        "receipt_kind": row.receipt_kind,
        "review_required": row.review_required,
        "source_order_id": row.source_order_id,
        "order_no": order_no,
        "batch_id": row.batch_id,
        "head_row_id": row.head_row_id,
        "head_no": row.head_no,
        "source_ref": row.source_ref,
        "part_id": row.part_id,
        "pn": row.pn,
        "description": row.description,
        "qty": _qty(Decimal(row.qty)),
        "serial_numbers": list(row.serial_numbers or []),
        "condition": row.test_result,
        "return_type": row.return_type,
        "note": row.note,
        "evidence_ref": row.evidence_ref,
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
        "line_status": row.line_status,
        "version": row.version,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "voided_by": row.voided_by,
        "voided_at": row.voided_at.isoformat() if row.voided_at else None,
        "void_reason": row.void_reason,
    }


def lock_receipt_context(db: Session, *, blocking: bool = True) -> None:
    """Order/identity writers take this lock exclusively, before any fact lock.

    Receipt commands share it, so independent receipts still run concurrently.
    Hold it through authorization, validation and commit to prevent reassign,
    tombstone or project merge from changing the facts being authorized.
    Interactive writes can fail promptly when an exclusive writer holds it.
    """
    params = {"key": DATA_CHANGE_ADVISORY_LOCK_KEY}
    if blocking:
        db.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), params)
    elif not db.scalar(text("SELECT pg_try_advisory_xact_lock_shared(:key)"), params):
        raise ReturnReceiptDataBusy("维保数据正在更新，请稍后重试")


def lock_receipt_projects(db: Session, project_ids: set[str]) -> None:
    """Keep master fields and manager/viewer scope stable until receipt commit.

    Project writers take state -> project -> assignment locks. Receipt commands
    never acquire workbook state, and acquire these shared project locks before
    receipt rows, so scope writers cannot revoke an already authorized write.
    """
    db.execute(
        select(MaintenanceProject.project_id)
        .where(MaintenanceProject.project_id.in_(project_ids))
        .order_by(MaintenanceProject.project_id)
        .with_for_update(read=True)
    ).all()


def _get_project(db: Session, project_id: str, *, lock: bool = False) -> MaintenanceProject:
    stmt = select(MaintenanceProject).where(MaintenanceProject.project_id == project_id)
    if lock:
        stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
    project = db.scalar(stmt)
    if project is None:
        raise ReturnReceiptNotFound("维保项目不存在")
    if lock and not project.is_active:
        raise ReturnReceiptValidation("维保项目已停用，不能登记或修改返还")
    return project


def _resolve_part_id(db: Session, pn: str, part_id: int | None) -> int | None:
    if part_id is not None:
        part = db.get(DimPart, part_id, with_for_update={"read": True}, populate_existing=True)
        if part is None or part.status != "active" or part.pn_std != pn:
            raise ReturnReceiptValidation("所选备件与 PN 不一致，请重新选择")
        return part_id
    return db.scalar(select(DimPart.id).where(
        DimPart.pn_std == pn, DimPart.status == "active",
    ).with_for_update(read=True))


def _project_demands(project_id: str):
    """同一项目有效需求单范围，供登记、改挂、台账及汇总共用。"""
    return active_beta_maintenance_orders(
        select(FMaintenanceOrder.raw_order_id, FMaintenanceOrder.order_no,
               FMaintenanceOrder.order_date)
        .join(MaintenanceSourceOrderAssignment,
              MaintenanceSourceOrderAssignment.source_order_id == FMaintenanceOrder.raw_order_id)
        .where(MaintenanceSourceOrderAssignment.project_id == project_id,
               MaintenanceSourceOrderAssignment.is_active.is_(True),
               FMaintenanceOrder.data_status == "已生效"),
        FMaintenanceOrder,
    )


def _resolve_source_order_id(
    db: Session, wbdd_no: str | None, project_id: str, source_order_id: str | None = None,
) -> str | None:
    if not wbdd_no and not source_order_id:
        return None
    stmt = _project_demands(project_id)
    if source_order_id:
        stmt = stmt.where(FMaintenanceOrder.raw_order_id == source_order_id)
    if wbdd_no:
        stmt = stmt.where(FMaintenanceOrder.order_no == wbdd_no)
    ids = db.scalars(stmt.limit(2).with_for_update(read=True)).all()
    if not ids:
        raise ReturnReceiptValidation("维保需求单不存在、已失效或与当前项目、单号冲突")
    if len(ids) != 1:
        raise ReturnReceiptValidation("当前项目维保需求单号不唯一，请重新选择具体需求单")
    return ids[0]


def _optional_text(value: object, name: str, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ReturnReceiptValidation(f"{name}格式或长度不合法")
    return value.strip() or None


def _occurred_at(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ReturnReceiptValidation("收货时间格式不合法")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _validate_return_type(value: str | None) -> None:
    if value is not None and value not in ("unused", "replaced"):
        raise ReturnReceiptValidation("返还类型仅支持未使用备件退回或换下来的旧件返还")


def _validate_manual_fields(
    *,
    pn: str | None,
    qty: object,
    condition: str | None,
) -> tuple[str, Decimal]:
    if not isinstance(pn, str) or not pn.strip() or len(pn) > 128:
        raise ReturnReceiptValidation("PN 不能为空")
    if isinstance(qty, bool) or not isinstance(qty, int) or not 0 < qty < 10**11:
        raise ReturnReceiptValidation("数量必须为正整数")
    if condition is not None and condition not in MANUAL_CONDITIONS:
        raise ReturnReceiptValidation(
            "件况仅支持 成品/坏品/废品，留空表示未填写"
        )
    return pn.strip(), Decimal(qty)


_MAX_SERIALS = 1000


def _validate_serial_numbers(
    serials: object,
    *,
    qty: int | Decimal,
    label: str = "SN",
) -> list[str]:
    """Normalize and validate per-unit SN evidence for manual registration.

    Rules: each SN is trimmed, non-empty and unique within the list; when any
    SN is provided the quantity must equal the SN count (1 unit = 1 SN).
    An empty/None value means "no SN evidence" and is stored as [].
    """
    if serials is None:
        return []
    if not isinstance(serials, list):
        raise ReturnReceiptValidation(f"{label} 必须是字符串列表")
    if len(serials) > _MAX_SERIALS:
        raise ReturnReceiptValidation(f"{label} 数量超出单条上限（{_MAX_SERIALS}）")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in serials:
        if not isinstance(item, str):
            raise ReturnReceiptValidation(f"{label} 必须是字符串")
        value = item.strip()
        if not value:
            raise ReturnReceiptValidation(f"{label} 不能为空白")
        if len(value) > 128:
            raise ReturnReceiptValidation(f"{label} 长度不能超过 128")
        if value in seen:
            raise ReturnReceiptValidation(f"{label} 重复：{value}")
        seen.add(value)
        cleaned.append(value)
    if cleaned and len(cleaned) != qty:
        raise ReturnReceiptValidation(
            f"带 {label} 时数量必须等于 {label} 个数（当前数量 {qty}，{label} {len(cleaned)} 个）"
        )
    return cleaned


def register_receipt(
    db: Session,
    *,
    project_id: str,
    pn: str,
    qty: int,
    wbdd_no: str | None = None,
    source_order_id: str | None = None,
    part_id: int | None = None,
    description: str | None = None,
    condition: str | None = None,
    return_type: str | None = None,
    note: str | None = None,
    evidence_ref: str | None = None,
    occurred_at: datetime | None = None,
    serial_numbers: list[str] | None = None,
    idempotency_key: str | None = None,
    operated_by: str,
) -> dict:
    lock_receipt_context(db)
    _get_project(db, project_id, lock=True)
    pn_clean, qty_clean = _validate_manual_fields(
        pn=pn, qty=qty, condition=condition
    )
    _validate_return_type(return_type)
    serials_clean = _validate_serial_numbers(serial_numbers, qty=qty)
    source_order_id = _resolve_source_order_id(
        db, _optional_text(wbdd_no, "需求单", 64), project_id, source_order_id,
    )
    resolved_part_id = _resolve_part_id(db, pn_clean, part_id)
    description = _optional_text(description, "描述", 256)
    note = _optional_text(note, "备注", 512)
    evidence_ref = _optional_text(evidence_ref, "凭证", _EVIDENCE_REF_MAX)
    occurred_at = _occurred_at(occurred_at)
    idempotency_key = _optional_text(idempotency_key, "幂等键", 128)
    request_values = {
        "project_id": project_id, "source_order_id": source_order_id,
        "pn": pn_clean, "part_id": resolved_part_id, "qty": _qty(qty_clean),
        "description": (description.strip() or None) if description else None,
        "condition": condition, "note": (note.strip() or None) if note else None,
        "return_type": return_type,
        "evidence_ref": (evidence_ref.strip() or None) if evidence_ref else None,
        "serial_numbers": serials_clean,
    }
    request_values["occurred_at"] = occurred_at.isoformat() if occurred_at else None
    if idempotency_key:
        digest = sha1(
            f"{project_id}:{idempotency_key}".encode("utf-8")
        ).hexdigest()
        source_ref = f"manual:{digest}"
        # Serialize only retries of the same command. Different registrations
        # proceed independently; transaction ownership stays with the caller.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": source_ref})
        existing = db.execute(
            select(MaintenanceRkdReturnLine).where(
                MaintenanceRkdReturnLine.source_ref == source_ref
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if existing is not None:
            original = db.scalar(select(MaintenanceProjectOperationAudit.after_json)
                .where(MaintenanceProjectOperationAudit.entity_type == _AUDIT_ENTITY_TYPE,
                       MaintenanceProjectOperationAudit.entity_id == existing.rkd_line_id,
                       MaintenanceProjectOperationAudit.action == "create")
                .order_by(MaintenanceProjectOperationAudit.id).limit(1))
            # Persist the command separately from the resulting timestamp: an
            # omitted date is different from a later explicit date on retry.
            original_request = original.get("request") if original else None
            if isinstance(original_request, dict):
                # D-0079 之前的登记请求没有返还类型，兼容旧请求的原样重试。
                original_request = {"return_type": None, **original_request}
            if original_request is None and original is not None:
                original_request = {k: original.get(k) for k in request_values}
                if occurred_at is None:
                    original_request["occurred_at"] = None
            if original_request != request_values:
                raise ReturnReceiptConflict("同一登记请求的内容已变化，请核对后重新登记")
            if existing.project_id != project_id or existing.line_status != "active":
                raise ReturnReceiptConflict("原登记已转移或作废，不可重复提交恢复")
            return {"replayed": True, **_receipt_dict(existing)}
    else:
        source_ref = f"manual:{uuid4().hex}"
    if source_order_id:
        lock_receipt_demands(db, {source_order_id})
        check_receipt_capacity(db, project_id=project_id, source_order_id=source_order_id,
                               requested=qty_clean)
    row = MaintenanceRkdReturnLine(
        rkd_line_id=str(uuid4()),
        batch_id=None,
        head_row_id=None,
        project_id=project_id,
        source_order_id=source_order_id,
        source="manual",
        head_no="手工登记",
        source_ref=source_ref,
        part_id=resolved_part_id,
        pn=pn_clean,
        description=(description.strip() or None) if description else None,
        qty=qty_clean,
        serial_numbers=serials_clean,
        test_result=condition,
        return_type=return_type,
        note=(note.strip() or None) if note else None,
        evidence_ref=(evidence_ref.strip() or None) if evidence_ref else None,
        occurred_at=occurred_at or _now(),
        line_status="active",
        version=1,
        created_by=operated_by,
    )
    db.add(row)
    db.flush()
    _audit(
        db,
        project_id=project_id,
        entity_id=row.rkd_line_id,
        action="create",
        before=None,
        after={**_receipt_dict(row), "request": request_values},
        reason=note.strip() if note and note.strip() else "登记返还收货",
        operated_by=operated_by,
    )
    db.flush()
    return {"replayed": False, **_receipt_dict(row)}


def _load_receipt(
    db: Session, receipt_id: str, *, lock: bool = False,
    target_project_id: str | None = None,
) -> MaintenanceRkdReturnLine:
    if lock:
        project_id = db.scalar(select(MaintenanceRkdReturnLine.project_id).where(
            MaintenanceRkdReturnLine.rkd_line_id == receipt_id,
        ))
        if project_id is None:
            raise ReturnReceiptNotFound("返还记录不存在")
        lock_receipt_projects(db, {project_id, target_project_id} if target_project_id else {project_id})
    row = db.get(MaintenanceRkdReturnLine, receipt_id,
                 with_for_update=lock, populate_existing=lock)
    if row is None:
        raise ReturnReceiptNotFound("返还记录不存在")
    if lock and row.project_id != project_id:
        raise ReturnReceiptConflict("返还记录归属已变化，请刷新后重试")
    return row


def lock_receipt_row(db: Session, receipt_id: str) -> MaintenanceRkdReturnLine:
    """锁一张返还行。调用方必须先拿共享 DATA_CHANGE，并先锁相关维修型号。"""
    return _load_receipt(db, receipt_id, lock=True)


def _repair_part_ids_for_update(db: Session, peeked, updates: dict) -> set[int]:
    part_ids: set[int] = set()
    if peeked.part_id is not None:
        part_ids.add(int(peeked.part_id))
    raw_part_id = updates.get("part_id")
    if isinstance(raw_part_id, int):
        part_ids.add(raw_part_id)
    if isinstance(updates.get("pn"), str) and updates["pn"].strip():
        candidate = db.scalar(
            select(DimPart.id).where(
                DimPart.pn_std == updates["pn"].strip(),
                DimPart.status == "active",
            )
        )
        if candidate is not None:
            part_ids.add(int(candidate))
    return part_ids


_PART_BUSY = "该型号正在被其他操作处理，请稍后重试"


def _lock_repair_parts(db: Session, part_ids, *, blocking: bool) -> None:
    """型号锁。已经持有返还行时只能 try-lock，避免和提交结果对锁。"""
    from app.services.maintenance_repair import lock_parts, try_lock_part

    ids = sorted({int(part_id) for part_id in part_ids if part_id is not None})
    if not ids:
        return
    if blocking:
        lock_parts(db, ids)
        return
    for part_id in ids:
        if not try_lock_part(db, part_id):
            raise ReturnReceiptConflict(_PART_BUSY)


def _guard_repair_deduction(db: Session, row, **changes) -> None:
    from app.services.maintenance_repair import (
        RepairDeductionExceeded,
        assert_receipt_change,
        lock_sources_and_intents,
    )

    lock_sources_and_intents(db, [row.rkd_line_id])
    try:
        assert_receipt_change(db, row, **changes)
    except RepairDeductionExceeded as exc:
        raise ReturnReceiptConflict(exc.detail) from exc


def _order_no(
    db: Session, source_order_id: str | None, *, project_id: str | None = None,
) -> str | None:
    if source_order_id is None:
        return None
    if project_id is not None:
        demands = _project_demands(project_id).subquery()
        return db.scalar(select(demands.c.order_no).where(demands.c.raw_order_id == source_order_id))
    # Compatibility check only: an old client may resend the historical
    # display number after the order was archived. Never return it to callers.
    return db.scalar(
        select(FMaintenanceOrder.order_no).where(
            FMaintenanceOrder.raw_order_id == source_order_id
        )
    )


def demand_candidates(
    db: Session, *, project_id: str, page: int, page_size: int, q: str | None = None,
    part_id: int | None = None, capacity_only: bool = False,
    receipt_id: str | None = None,
    transfer_from_project_id: str | None = None,
    include_address: bool = False,
) -> dict:
    """Receipt selectors expose only effective WBDD identities in this project."""
    _get_project(db, project_id)
    stmt = _project_demands(project_id)
    if q and q.strip():
        # 完整原单 ID 可定位同号或未编号单。单号和单内有效明细 PN 继续支持模糊搜索。
        # 需求单候选框里直接输 PN 也要能搜出单（原话：输入 pn 自行匹配维保订单）。
        # PN 文本三路兜底：行 pn_std / 行 pn_raw / 型号主数据当前 pn_std（治理
        # 合并或改名后行内旧 PN 过期，按当前主数据仍可搜到）。仍用 EXISTS 不
        # join 外层，同单多行命中不重复，count/分页口径不变。
        text_q = q.strip()
        stmt = stmt.where(or_(
            FMaintenanceOrder.raw_order_id == text_q,
            FMaintenanceOrder.order_no.icontains(text_q, autoescape=True),
            select(FMaintenanceLine.id)
            .join(DimPart, DimPart.id == FMaintenanceLine.part_id)
            .where(
                FMaintenanceLine.order_id == FMaintenanceOrder.id,
                FMaintenanceLine.is_active.is_(True),
                or_(
                    FMaintenanceLine.pn_std.icontains(text_q, autoescape=True),
                    FMaintenanceLine.pn_raw.icontains(text_q, autoescape=True),
                    DimPart.pn_std.icontains(text_q, autoescape=True),
                ),
            ).exists(),
        ))
    if part_id is not None:
        # 按 PN 建议需求单（2026-10-12）：EXISTS 相关子查询只判断「单内存在该备件
        # 的活跃明细行」，不 join——同单多行同 PN 天然不重复，count/分页口径不变，
        # 且能吃 ix_ml_order_active 索引。
        stmt = stmt.where(
            select(FMaintenanceLine.id).where(
                FMaintenanceLine.order_id == FMaintenanceOrder.id,
                FMaintenanceLine.is_active.is_(True),
                FMaintenanceLine.part_id == part_id,
            ).exists()
        )
    ordering = (FMaintenanceOrder.order_no, FMaintenanceOrder.raw_order_id)
    if q and q.strip():
        ordering = ((FMaintenanceOrder.raw_order_id == q.strip()).desc(), *ordering)
    if not capacity_only:
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.execute(stmt.order_by(*ordering)
                          .offset((page - 1) * page_size).limit(page_size)).all()
        return {"rows": [{"source_order_id": row.raw_order_id, "order_no": row.order_no,
                           "order_date": row.order_date.isoformat() if row.order_date else None}
                          for row in rows],
                "total": total, "page": page, "page_size": page_size}

    current = None
    transfer = None
    if receipt_id:
        current = db.scalar(select(MaintenanceRkdReturnLine).where(
            MaintenanceRkdReturnLine.rkd_line_id == receipt_id,
            MaintenanceRkdReturnLine.project_id == (transfer_from_project_id or project_id),
            MaintenanceRkdReturnLine.line_status == "active",
        ))
        if current is None:
            raise ReturnReceiptNotFound("返还记录不存在")
        if current.project_id != project_id:
            transfer = current
            current = None  # The target has no existing capacity credit for this row.
    # 同号是本项目全部有效单的属性。PN、关键词和剩余容量只能缩小候选范围，
    # 不能让原本有歧义的单号变成可自动预选的唯一单。
    effective = _project_demands(project_id).subquery()
    duplicate = FMaintenanceOrder.order_no.in_(
        select(effective.c.order_no).group_by(effective.c.order_no).having(func.count() > 1)
    ).label("duplicate_order_no")
    # 搜索过滤后补回的原单与普通候选共用字段和地址权限。
    candidate_columns = [duplicate]
    if include_address:
        candidate_columns.append(FMaintenanceOrder.receiver_address)
    rows = db.execute(stmt.add_columns(*candidate_columns).order_by(*ordering)).all()
    # Preserve historical selections for a non-increasing edit, but never
    # retrieve a demand now owned by another project as a local option.
    if current and current.source_order_id not in {row.raw_order_id for row in rows}:
        own_order = db.execute(select(FMaintenanceOrder.raw_order_id, FMaintenanceOrder.order_no,
                                      FMaintenanceOrder.order_date, *candidate_columns)
            .where(FMaintenanceOrder.raw_order_id == current.source_order_id,
                   ~select(1).where(
                       MaintenanceSourceOrderAssignment.source_order_id == current.source_order_id,
                       MaintenanceSourceOrderAssignment.is_active.is_(True),
                       MaintenanceSourceOrderAssignment.project_id != project_id,
                   ).exists())).first()
        if own_order:
            rows.append(own_order)
    summaries = {}
    ids = [row.raw_order_id for row in rows]
    for start in range(0, len(ids), MAX_BATCH_SIZE):
        summaries.update(summarize_demand_returns(
            db, source_order_ids=ids[start:start + MAX_BATCH_SIZE],
            allowed_project_ids=[project_id],
            exclude_receipt_id=receipt_id if transfer else None,
        ))
    candidates = []
    for row in rows:
        summary = summaries.get(row.raw_order_id)
        # Match the locked check: only this exact row can move at or below
        # its original quantity while another owner conflict remains.
        transfer_limit = None
        if (transfer and transfer.source_order_id == row.raw_order_id and summary
                and summary.basis_state == "ownership_conflict"):
            if not transfer.qty.is_finite() or transfer.qty <= 0:
                continue
            transfer_limit = transfer.qty
            summary = summarize_demand_returns(
                db, source_order_ids=[row.raw_order_id], allowed_project_ids=[project_id],
                transfer_order_id=row.raw_order_id,
            ).get(row.raw_order_id)
        is_current = bool(current and current.source_order_id == row.raw_order_id)
        if not is_current and (summary is None or summary.basis_state != "complete"
                               or summary.remaining_qty <= 0):
            continue
        maximum = None
        if summary and summary.basis_state == "complete":
            maximum = max(summary.demand_qty - summary.received_qty
                          + (current.qty if is_current else Decimal(0)), Decimal(0))
            if transfer_limit is not None:
                maximum = min(maximum, transfer_limit)
        if is_current:
            maximum = max(maximum or Decimal(0), current.qty) if current.qty.is_finite() else None
        candidates.append({
            "source_order_id": row.raw_order_id, "order_no": row.order_no,
            "duplicate_order_no": row.duplicate_order_no,
            "order_date": row.order_date.isoformat() if row.order_date else None,
            # 编辑时会补回历史单号，仅当前项目内仍生效的需求单可展示地址。
            "receiver_address": row.receiver_address if include_address and summary and summary.effective else None,
            "demand_qty": _qty(summary.demand_qty) if summary and summary.demand_qty is not None else None,
            "received_qty": _qty(summary.received_qty) if summary and summary.received_qty is not None else None,
            "remaining_qty": _qty(summary.remaining_qty) if summary and summary.remaining_qty is not None else None,
            "max_qty": _qty(maximum) if maximum is not None else None,
            "basis_state": summary.basis_state if summary else "incomplete",
            "is_current": is_current,
        })
    # The edit selector must see its current order on the first page, even if
    # its display number would otherwise sort after hundreds of alternatives.
    candidates.sort(key=lambda item: not item["is_current"])
    return {"rows": candidates[(page - 1) * page_size:page * page_size],
            "total": len(candidates), "page": page, "page_size": page_size}


def update_receipt(
    db: Session,
    *,
    receipt_id: str,
    expected_version: int,
    updates: dict,
    reason: str,
    operated_by: str,
    authorized_project_id: str | None = None,
    parts_already_locked: bool = False,
) -> dict:
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 256:
        raise ReturnReceiptValidation("必须填写修改原因")
    unknown = set(updates) - ALLOWED_UPDATE_FIELDS
    if unknown:
        raise ReturnReceiptValidation(f"不支持的修改字段：{sorted(unknown)}")
    if "project_id" in updates and (
        not isinstance(updates["project_id"], str) or not updates["project_id"]
    ):
        raise ReturnReceiptValidation("项目不能为空")
    lock_receipt_context(db)
    peeked = db.get(MaintenanceRkdReturnLine, receipt_id)
    if peeked is None:
        raise ReturnReceiptNotFound("返还记录不存在")
    part_ids = _repair_part_ids_for_update(db, peeked, updates)
    # 调用方若已锁住返还行，这里不能再阻塞等待新型号锁。
    _lock_repair_parts(db, part_ids, blocking=not parts_already_locked)
    row = _load_receipt(db, receipt_id, lock=True, target_project_id=updates.get("project_id"))
    if authorized_project_id is not None and row.project_id != authorized_project_id:
        raise ReturnReceiptConflict("返还记录归属已变化，请刷新后重试")
    if row.part_id is not None and int(row.part_id) not in part_ids:
        _lock_repair_parts(db, [row.part_id], blocking=False)
        part_ids.add(int(row.part_id))
    if row.line_status != "active":
        raise ReturnReceiptConflict("已作废的返还记录不能修改")
    if row.version != expected_version:
        raise ReturnReceiptConflict("版本冲突：该记录已被他人修改，请刷新后重试")
    old_project_id = row.project_id
    new_project_id = updates.get("project_id", old_project_id)
    if not isinstance(new_project_id, str) or not new_project_id:
        raise ReturnReceiptValidation("项目不能为空")
    for project_id in sorted({old_project_id, new_project_id}):
        _get_project(db, project_id, lock=True)

    # Build a fully validated final state before mutating any ORM attribute.
    # A caller may catch the validation error and commit unrelated work, or
    # use an autoflush Session; neither may persist a partial receipt edit.
    values = {"project_id": new_project_id}
    pn = updates.get("pn", row.pn)
    if "pn" in updates:
        pn, _ = _validate_manual_fields(pn=pn, qty=1, condition=None)
        values["pn"] = pn
    if updates.get("confirm_qty"):
        if (updates["confirm_qty"] is not True or "qty" in updates or not row.review_required
                or not row.qty.is_finite() or row.qty <= 0
                or (row.receipt_kind == "machine" and row.qty != 1)):
            raise ReturnReceiptValidation("只能确认待审的有效原数量，修改数量时请勿同时确认")
        values["review_required"] = False
    if "qty" in updates:
        _, qty = _validate_manual_fields(pn=pn, qty=updates["qty"], condition=None)
        if row.receipt_kind == "machine" and qty != 1:
            raise ReturnReceiptValidation("整机返还固定记 1 台，组成明细不单独计数")
        values["qty"] = qty
        values["review_required"] = False
    if "part_id" in updates:
        values["part_id"] = (
            _resolve_part_id(db, pn, updates["part_id"])
            if updates["part_id"] is not None else None
        )
    elif "pn" in updates:
        values["part_id"] = _resolve_part_id(db, pn, None)
    if "condition" in updates:
        condition = updates["condition"]
        if condition is not None and condition not in MANUAL_CONDITIONS:
            raise ReturnReceiptValidation("件况仅支持 成品/坏品/废品，留空表示未填写")
        values["test_result"] = condition
    if "return_type" in updates:
        _validate_return_type(updates["return_type"])
        values["return_type"] = updates["return_type"]
    if "wbdd_no" in updates or "source_order_id" in updates:
        wbdd_no = _optional_text(updates.get("wbdd_no"), "需求单", 64)
        selected_id = _optional_text(updates.get("source_order_id"), "需求单身份", 64)
        if updates.get("source_order_id") is not None and not selected_id:
            raise ReturnReceiptValidation("需求单身份不能为空白")
        # 旧页面只回传单号。原单已失效、改挂或未编号时，回显空值不代表主动解绑。
        # 新页面显式传 source_order_id=null 仍可清空关联。
        if (new_project_id == old_project_id and row.source_order_id
                and "source_order_id" not in updates and not wbdd_no
                and not (_order_no(db, row.source_order_id, project_id=old_project_id) or "").strip()):
            selected_id = row.source_order_id
        # D-31 §3 retains historical links for non-increasing maintenance.
        # An unchanged displayed link is not a new association; any increase
        # still validates its stable identity/ownership in the locked summary.
        if (new_project_id == old_project_id and row.source_order_id
                and (selected_id == row.source_order_id or (not selected_id and wbdd_no))
                and (not wbdd_no or wbdd_no == _order_no(db, row.source_order_id))):
            values["source_order_id"] = row.source_order_id
        else:
            values["source_order_id"] = _resolve_source_order_id(
                db, wbdd_no, new_project_id, selected_id,
            )
    elif new_project_id != old_project_id and row.source_order_id is not None:
        raise ReturnReceiptValidation("转移项目时请重新选择或明确清空维保需求单")
    for key, limit in (("description", 256), ("note", 512),
                       ("evidence_ref", _EVIDENCE_REF_MAX)):
        if key in updates:
            values[key] = _optional_text(updates[key], key, limit)
    if "occurred_at" in updates:
        values["occurred_at"] = _occurred_at(updates["occurred_at"])
    if "serial_numbers" in updates and row.receipt_kind == "machine":
        # Explicit SN edits on machine rows are rejected; a plain qty edit
        # keeps its own "固定记 1 台" guard above and must not hit this one.
        raise ReturnReceiptValidation("整机返还不单独记录 SN 明细")
    if "serial_numbers" in updates or "qty" in updates:
        # SN evidence must stay consistent with the FINAL quantity of the row:
        # changing qty alone against an SN-bearing row must fail loudly, not
        # leave stale serials behind.
        final_qty = values.get("qty", row.qty)
        proposed_serials = (
            updates["serial_numbers"] if "serial_numbers" in updates
            else list(row.serial_numbers or [])
        )
        values["serial_numbers"] = _validate_serial_numbers(
            proposed_serials, qty=final_qty
        )
    final_order_id = values.get("source_order_id", row.source_order_id)
    lock_receipt_demands(db, {item for item in (row.source_order_id, final_order_id) if item})
    if "qty" in values or final_order_id != row.source_order_id or new_project_id != old_project_id:
        check_receipt_capacity(
            db, project_id=new_project_id, source_order_id=final_order_id,
            requested=values.get("qty", row.qty), old_source_order_id=row.source_order_id,
            old_qty=row.qty, old_project_id=old_project_id, old_receipt_id=row.rkd_line_id,
        )
    final_part_id = values.get("part_id", row.part_id)
    if final_part_id is not None and int(final_part_id) not in part_ids:
        _lock_repair_parts(db, [final_part_id], blocking=False)
    _guard_repair_deduction(
        db,
        row,
        new_qty=values.get("qty", row.qty),
        new_part_id=final_part_id,
        new_test_result=values.get("test_result", row.test_result),
        new_line_status=row.line_status,
    )
    before = _receipt_dict(row, _order_no(db, row.source_order_id, project_id=old_project_id))
    after_order_no = _order_no(db, final_order_id, project_id=new_project_id)
    for key, value in values.items():
        setattr(row, key, value)
    row.version += 1
    row.updated_by = operated_by
    row.updated_at = _now()
    after = _receipt_dict(row, after_order_no)
    _audit(
        db,
        project_id=row.project_id,
        entity_id=row.rkd_line_id,
        action="update",
        before=before,
        after=after,
        reason=reason.strip(),
        operated_by=operated_by,
    )
    if new_project_id != old_project_id:
        _audit(
            db,
            project_id=old_project_id,
            entity_id=row.rkd_line_id,
            action="transfer_out",
            before=before,
            after=after,
            reason=reason.strip(),
            operated_by=operated_by,
        )
    db.flush()
    return after


def void_receipt(
    db: Session,
    *,
    receipt_id: str,
    expected_version: int,
    reason: str,
    operated_by: str,
    authorized_project_id: str | None = None,
    parts_already_locked: bool = False,
) -> dict:
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 256:
        raise ReturnReceiptValidation("必须填写作废原因")
    lock_receipt_context(db)
    peeked = db.get(MaintenanceRkdReturnLine, receipt_id)
    if peeked is None:
        raise ReturnReceiptNotFound("返还记录不存在")
    if peeked.part_id is not None:
        _lock_repair_parts(db, [peeked.part_id], blocking=not parts_already_locked)
    row = _load_receipt(db, receipt_id, lock=True)
    if authorized_project_id is not None and row.project_id != authorized_project_id:
        raise ReturnReceiptConflict("返还记录归属已变化，请刷新后重试")
    if row.part_id is not None and (
        peeked.part_id is None or int(row.part_id) != int(peeked.part_id)
    ):
        _lock_repair_parts(db, [row.part_id], blocking=False)
    if row.line_status != "active":
        raise ReturnReceiptConflict("该返还记录已作废")
    if row.version != expected_version:
        raise ReturnReceiptConflict(
            "版本冲突：该记录已被他人修改，请刷新后重试"
        )
    _guard_repair_deduction(
        db,
        row,
        new_qty=row.qty,
        new_part_id=row.part_id,
        new_test_result=row.test_result,
        new_line_status="voided",
    )
    before = _receipt_dict(row, _order_no(db, row.source_order_id, project_id=row.project_id))
    lock_receipt_demands(db, {row.source_order_id} if row.source_order_id else set())
    row.line_status = "voided"
    row.version += 1
    row.updated_by = operated_by
    row.updated_at = _now()
    row.voided_by = operated_by
    row.voided_at = _now()
    row.void_reason = reason.strip()[:256]
    after = _receipt_dict(row)
    _audit(
        db,
        project_id=row.project_id,
        entity_id=row.rkd_line_id,
        action="void",
        before=before,
        after=after,
        reason=reason.strip(),
        operated_by=operated_by,
    )
    db.flush()
    return after


def search_receipts(
    db: Session,
    *,
    project_id: str,
    page: int = 1,
    page_size: int = 50,
    line_status: str = "active",
    q: str | None = None,
    receipt_id: str | None = None,
    source_order_id: str | None = None,
    source: str | None = None,
    unassigned: bool = False,
    category_major: str | None = None,
    category_minor: str | None = None,
    category_state: str | None = None,
) -> dict:
    _get_project(db, project_id)
    from app.services.maintenance_return_category_filter import category_match

    try:
        part_match = category_match(
            MaintenanceRkdReturnLine.part_id, category_major=category_major,
            category_minor=category_minor, category_state=category_state,
        )
    except ValueError as exc:
        raise ReturnReceiptValidation(str(exc)) from exc
    demands = _project_demands(project_id).subquery()
    stmt = (
        select(MaintenanceRkdReturnLine, demands.c.order_no)
        .outerjoin(demands, demands.c.raw_order_id == MaintenanceRkdReturnLine.source_order_id)
        .where(MaintenanceRkdReturnLine.project_id == project_id)
    )
    if receipt_id is not None:
        stmt = stmt.where(MaintenanceRkdReturnLine.rkd_line_id == receipt_id)
    if part_match is not None:
        stmt = stmt.where(part_match)
    if line_status in ("active", "voided"):
        stmt = stmt.where(MaintenanceRkdReturnLine.line_status == line_status)
    if source_order_id is not None:
        stmt = stmt.where(demands.c.raw_order_id == source_order_id)
    if unassigned:
        stmt = stmt.where(demands.c.raw_order_id.is_(None))
    if source is not None:
        stmt = stmt.where(MaintenanceRkdReturnLine.source == source)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            MaintenanceRkdReturnLine.pn.ilike(like)
            | MaintenanceRkdReturnLine.evidence_ref.ilike(like)
            | MaintenanceRkdReturnLine.note.ilike(like)
        )
    total = db.scalar(
        select(func.count()).select_from(stmt.subquery())
    )
    rows = db.execute(
        stmt.order_by(
            MaintenanceRkdReturnLine.occurred_at.desc().nulls_last(),
            MaintenanceRkdReturnLine.created_at.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    # Only read evidence for authorized receipts on this page. A source correction
    # moves head_row_id to its new batch; old raw rows remain audit evidence.
    head_ids = {
        row.head_row_id for row, _ in rows
        if row.receipt_kind == "machine" and row.head_row_id is not None
    }
    components: dict[str, list[dict]] = {head_id: [] for head_id in head_ids}
    if head_ids:
        for detail in db.scalars(
            select(MaintenanceDocLineRow)
            .where(MaintenanceDocLineRow.head_row_id.in_(head_ids))
            .order_by(MaintenanceDocLineRow.row_no, MaintenanceDocLineRow.row_id)
        ):
            raw = detail.raw_json
            components[detail.head_row_id].append({
                "row_id": detail.row_id,
                "pn": raw.get("备件明细.备件PN") or None,
                "description": raw.get("备件明细.备件描述") or None,
                "qty": raw.get("备件明细.入库数量"),
                "condition": raw.get("备件明细.测试结果") or None,
            })
    # Resolve only actors on this authorized page; keep stored/audited usernames
    # unchanged, including accounts that have since been disabled.
    usernames = {row.created_by for row, _ in rows}
    creator_names = dict(db.execute(
        select(SysUser.username, SysUser.display_name)
        .where(SysUser.username.in_(usernames))
    ).all()) if usernames else {}
    items = []
    for row, order_no in rows:
        item = _receipt_dict(row, order_no)
        item["association_invalid"] = row.source_order_id is not None and order_no is None
        item["created_by_name"] = (creator_names.get(row.created_by) or "").strip() or None
        # Imported SN is source evidence, not the manually maintained per-item
        # serial list (whose length must equal qty). Do not merge the two.
        source_metadata = (row.source_payload or {}).get("source_metadata") or {}
        source_sn = source_metadata.get("sn")
        item["source_serial_number"] = str(source_sn).strip() if source_sn is not None else None
        if row.receipt_kind == "machine":
            item["components"] = components.get(row.head_row_id, [])
        items.append(item)
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": items,
    }


def receipt_summary(db: Session, *, project_id: str) -> dict:
    _get_project(db, project_id)
    demands = _project_demands(project_id).subquery()
    rows = db.execute(
        select(
            demands.c.raw_order_id, demands.c.order_no,
            func.sum(MaintenanceRkdReturnLine.qty),
        )
        .select_from(MaintenanceRkdReturnLine)
        .outerjoin(demands, demands.c.raw_order_id == MaintenanceRkdReturnLine.source_order_id)
        .where(
            MaintenanceRkdReturnLine.project_id == project_id,
            MaintenanceRkdReturnLine.line_status == "active",
        )
        .group_by(demands.c.raw_order_id, demands.c.order_no)
    ).all()
    project_total = Decimal("0")
    unassigned = Decimal("0")
    by_demand: list[dict] = []
    for source_order_id, order_no, qty in rows:
        qty = Decimal(qty)
        project_total += qty
        if source_order_id is None:
            unassigned += qty
            continue
        by_demand.append(
            {
                "source_order_id": source_order_id,
                "order_no": order_no,
                "qty": _qty(qty) if qty.is_finite() else None,
            }
        )
    # 汇总不变式：Σ(需求单) + 未关联 = 项目总量（机器可查，防重复/漏计）。
    # A nonfinite historical value makes only its group and the total unknown.
    if project_total.is_finite():
        demand_sum = sum((Decimal(item["qty"]) for item in by_demand), Decimal("0"))
        assert demand_sum + unassigned == project_total, "返还汇总不变式被破坏"
    return {
        "project_id": project_id,
        "project_total_qty": _qty(project_total) if project_total.is_finite() else None,
        "unassigned_qty": _qty(unassigned) if unassigned.is_finite() else None,
        "by_demand": by_demand,
    }


def receipt_audit(db: Session, *, receipt_id: str) -> list[dict]:
    _load_receipt(db, receipt_id)
    rows = db.execute(
        select(MaintenanceProjectOperationAudit)
        .where(
            MaintenanceProjectOperationAudit.entity_type
            == _AUDIT_ENTITY_TYPE,
            MaintenanceProjectOperationAudit.entity_id == receipt_id,
        )
        .order_by(MaintenanceProjectOperationAudit.operated_at)
    ).scalars().all()
    return [
        {
            "id": row.id,
            "project_id": row.project_id,
            "entity_id": row.entity_id,
            "action": row.action,
            "before_json": row.before_json,
            "after_json": row.after_json,
            "reason": row.reason,
            "operated_by": row.operated_by,
            "operated_at": row.operated_at.isoformat() if row.operated_at else None,
        }
        for row in rows
    ]
