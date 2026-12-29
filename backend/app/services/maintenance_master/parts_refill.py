"""已有备件行的人工成本变更识别。"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine, MaintenanceManualCostOverride
from app.services import maintenance_field_protection as field_protection
from app.services.maintenance_expense_collection_workbook import TAX_RATE, WorkbookError
from app.services.maintenance_master.plans import CostRefill
from app.services.maintenance_master.values import _exact_part_for_pn
from app.services.maintenance_workbook_v2_values import _cell, _v2_decimal


def _v2_refill_for_existing_line(
    db: Session,
    *,
    row,
    index: dict[str, int],
    row_no: int,
    line: FMaintenanceLine,
    resolved_part: DimPart | None = None,
) -> CostRefill | None:
    """把一行人工回传与既有事实做 diff；原样行返回 ``None``。

    带实体 ID 的正常回传和「人工认证后、尚未出现在本项目导出中的全局 WBDD
    行」共用这一套字段语义，避免认领归属时顺手制造一份重复明细。

    ``resolved_part``：认领分支的 PN 已由 :func:`_resolve_part_flexible` 解析过
    （可能做了空格归一/补前导零/粘连取首段），调用方把结果传进来复用。否则这里
    会拿**原始单元格**再做一次严格匹配，柔性解析刚命中的行必定 part_not_found
    且当场中断整本上传——正好废掉柔性解析要解决的场景（2026-09-03 契约）。
    """

    pn = None
    part_id = None
    pn_cell = str(_cell(row, index, "PN") or "").strip()
    if pn_cell and pn_cell != (line.pn_std or line.pn_raw or ""):
        part = (
            resolved_part if resolved_part is not None
            else _exact_part_for_pn(db, pn_cell)
        )
        if part is None:
            raise WorkbookError("part_not_found",
                                f"第 {row_no} 行 PN {pn_cell!r} 未匹配备件主数据")
        # 别名/大小写解析到当前身份时是原样回传，不能停用旧人工价。
        if (field_protection.normalized_value("pn_std", part.pn_std)
                != field_protection.normalized_value("pn_std", line.pn_std)
                or part.id != line.part_id):
            pn = part.pn_std
            part_id = part.id
    desc_cell = str(_cell(row, index, "描述") or "").strip()
    description = desc_cell if desc_cell != (line.description or "") else None
    qty_cell = _cell(row, index, "需求数量")
    qty_parsed = (
        _v2_decimal(qty_cell, row_no=row_no, label="需求数量", demand_quantity=True)
        if qty_cell not in (None, "") else None
    )
    if qty_parsed is not None and qty_parsed <= 0:
        raise WorkbookError("invalid_amount", f"第 {row_no} 行需求数量必须大于 0")
    qty = (
        qty_parsed
        if qty_parsed is not None and qty_parsed != (line.qty or Decimal(0))
        else None
    )
    raw_return = _cell(row, index, "退货数量")
    return_parsed = (
        _v2_decimal(raw_return, row_no=row_no, label="退货数量", demand_quantity=True)
        if raw_return not in (None, "") else None
    )
    return_qty = (
        return_parsed
        if return_parsed is not None
        and return_parsed != (line.return_qty or Decimal(0))
        else None
    )
    effective_qty = qty if qty is not None else (line.qty or Decimal(0))
    effective_return = (
        return_qty if return_qty is not None else (line.return_qty or Decimal(0))
    )
    if effective_return > effective_qty:
        raise WorkbookError("invalid_amount",
                            f"第 {row_no} 行退货数量不能大于需求数量")
    sn_cell = str(_cell(row, index, "SN") or "").strip()
    serial_numbers = sn_cell if sn_cell != (line.serial_numbers or "") else None
    note_cell = str(_cell(row, index, "备注") or "").strip()
    note = note_cell if note_cell != (line.line_note or "") else None

    override = db.scalar(
        select(MaintenanceManualCostOverride).where(
            MaintenanceManualCostOverride.line_id == line.id,
            MaintenanceManualCostOverride.active.is_(True),
        ))
    raw_manual = _cell(row, index, "人工未税单位成本")
    amount = inc = None
    if raw_manual not in (None, ""):
        parsed_amount = _v2_decimal(raw_manual, row_no=row_no,
                                    label="人工未税单位成本", required=True)
        if override is None or parsed_amount != (override.unit_cost_ex_tax or Decimal(0)):
            amount = parsed_amount
            inc = (amount * (Decimal("1") + TAX_RATE)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
    reason_cell = str(_cell(row, index, "人工成本原因") or "").strip() or None
    reason = reason_cell if reason_cell != (override.reason if override else None) else None

    if (pn is None and description is None and qty is None
            and return_qty is None and serial_numbers is None and note is None
            and amount is None and reason is None):
        return None
    return CostRefill(
        line_id=line.id, operation="UPDATE",
        pn=pn, part_id=part_id,
        description=description, qty=qty, return_qty=return_qty,
        serial_numbers=serial_numbers,
        unit_cost_ex_tax=amount, unit_cost_inc_tax=inc,
        reason=reason, note=note,
    )
