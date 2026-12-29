"""V2 备件明细校验与变更计划。"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.maintenance_expense_collection_workbook import TAX_RATE, WorkbookError
from app.services.maintenance_master.export_lines import _v2_part_row_values
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_PART_BASE_FIELDS,
    V2_PART_HASH_COLUMNS,
)
from app.services.maintenance_master.merge import (
    _V2MergeContext,
    _resolve_part_flexible,
    _v2_merge_row,
    _v2_server_row_changed,
)
from app.services.maintenance_master.parts_refill import _v2_refill_for_existing_line
from app.services.maintenance_master.plans import CostRefill, SourceOrderAssignmentChange
from app.services.maintenance_workbook_part_actuals import (
    V2_PART_ACTUAL_COLUMNS,
    V2_SHEET_PARTS,
    check_part_actuals,
    part_actual_columns_present,
)
from app.services.maintenance_workbook_v2_values import (
    _cell,
    _parse_v2_row_base_token,
    _v2_decimal,
    _v2_hash,
)


def _v2_parse_parts(
    db: Session,
    project_id: str,
    ws,
    merge: _V2MergeContext,
) -> tuple[
    list[CostRefill],
    int,
    set[int],
    tuple[SourceOrderAssignmentChange, ...],
]:
    headers = [str(cell.value or "") for cell in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    required = {"操作", "维保单号", "PN", "需求数量", "人工未税单位成本",
                "人工成本原因", "实体ID", "只读哈希", "备注", V2_BASE_COLUMN}
    if not required.issubset(index):
        raise WorkbookError("template_version_mismatch",
                            "03_备件明细列定义不是当前 V2.7 版本，请重新下载当前项目总表")
    has_actuals = part_actual_columns_present(headers)
    out: list[CostRefill] = []
    uploaded_entity_rows = 0
    uploaded_entity_ids: set[int] = set()
    claimed_existing_line_ids: set[int] = set()
    assignment_changes: dict[str, SourceOrderAssignmentChange] = {}
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not row or all(value in (None, "") for value in row):
            continue
        raw_id = _cell(row, index, "实体ID")
        operation = str(_cell(row, index, "操作") or "").strip().upper()
        has_entity = raw_id not in (None, "")
        if not has_entity and operation == "示例":
            continue
        actual_values = (
            [_cell(row, index, name) for name in V2_PART_ACTUAL_COLUMNS] if has_actuals else None
        )
        if has_entity:
            uploaded_entity_rows += 1
            uploaded_entity_ids.add(int(raw_id))

        if not has_entity:
            check_part_actuals(actual_values, row_no=row_no)
            # 空实体行有两种明确语义：
            # - 操作留空：优先唯一识别全局 WBDD 的既有行（人工认证/幂等回传）；
            #   无匹配才新增。
            # - 显式 CREATE：强制新增。
            # 一旦该 WBDD 当前挂在别的项目，本项目内人工回传就是改挂确认；apply
            # 阶段仍经来源单归属服务做权限、乐观锁、历史和审计。
            order_no = str(_cell(row, index, "维保单号") or "").strip()
            pn_raw = str(_cell(row, index, "PN") or "").strip()
            qty_raw = _cell(row, index, "需求数量")
            if not order_no and not pn_raw and qty_raw in (None, ""):
                continue
            if operation and operation != "CREATE":
                raise WorkbookError("invalid_operation",
                                    f"第 {row_no} 行无实体ID，只能填 CREATE 或留空")
            if not order_no:
                raise WorkbookError("missing_field", f"第 {row_no} 行新增明细必须填写维保单号")
            from app.services.query_filters import active_beta_maintenance_orders

            order_stmt = (
                select(FMaintenanceOrder)
                .where(FMaintenanceOrder.order_no == order_no)
                .order_by(FMaintenanceOrder.raw_order_id)
            )
            orders = list(db.scalars(
                active_beta_maintenance_orders(order_stmt, FMaintenanceOrder)
            ).all())
            if not orders:
                raise WorkbookError(
                    "order_not_found",
                    f"第 {row_no} 行维保单号 {order_no!r} 尚未导入统一 WBDD，"
                    "请先导入原始 WBDD，再回传项目总表")
            if len(orders) > 1:
                raise WorkbookError(
                    "order_no_ambiguous",
                    f"第 {row_no} 行维保单号 {order_no!r} 对应多张活动来源单，"
                    "无法安全确认归属，请管理员核查来源 ID")
            order = orders[0]
            if not pn_raw:
                raise WorkbookError("missing_field", f"第 {row_no} 行新增明细必须填写 PN")
            part = _resolve_part_flexible(
                db, pn_raw, row_no=row_no, sheet="03_备件明细", merge=merge)
            if part is None:
                continue
            qty = _v2_decimal(qty_raw, row_no=row_no, label="需求数量", required=True,
                              demand_quantity=True)
            if qty is None or qty <= 0:
                raise WorkbookError("invalid_amount",
                                    f"第 {row_no} 行需求数量必须大于 0")
            return_qty = _v2_decimal(_cell(row, index, "退货数量"),
                                     row_no=row_no, label="退货数量",
                                     demand_quantity=True) or Decimal(0)
            if return_qty > qty:
                raise WorkbookError("invalid_amount",
                                    f"第 {row_no} 行退货数量不能大于需求数量")
            current_assignment = db.scalar(
                select(MaintenanceSourceOrderAssignment).where(
                    MaintenanceSourceOrderAssignment.source_order_id == order.raw_order_id,
                    MaintenanceSourceOrderAssignment.is_active.is_(True),
                )
            )
            if current_assignment is None or current_assignment.project_id != project_id:
                previous_project = (
                    db.get(MaintenanceProject, current_assignment.project_id)
                    if current_assignment is not None else None
                )
                change = SourceOrderAssignmentChange(
                    source_order_id=order.raw_order_id,
                    order_no=order_no,
                    expected_assignment_id=(
                        current_assignment.assignment_id
                        if current_assignment is not None else None
                    ),
                    expected_version=(
                        current_assignment.version
                        if current_assignment is not None else None
                    ),
                    previous_project_id=(
                        current_assignment.project_id
                        if current_assignment is not None else None
                    ),
                    previous_project_name=(
                        previous_project.display_name if previous_project is not None else None
                    ),
                )
                prior = assignment_changes.get(order.raw_order_id)
                if prior is not None and prior != change:
                    raise WorkbookError(
                        "stale_assignment",
                        f"第 {row_no} 行维保单号 {order_no!r} 的项目归属已变化，"
                        "请重新预检")
                assignment_changes[order.raw_order_id] = change

            # 操作留空时先认领已存在的全局明细。PN+数量+退货数量是基础身份；
            # SN/描述只在出现多个候选时用于收窄，仍多义则整本拒绝。
            existing_line: FMaintenanceLine | None = None
            if not operation:
                candidates = [
                    candidate
                    for candidate in db.scalars(
                        select(FMaintenanceLine)
                        .where(
                            FMaintenanceLine.order_id == order.id,
                            FMaintenanceLine.part_id == part.id,
                            FMaintenanceLine.is_active.is_(True),
                        )
                        .order_by(FMaintenanceLine.id)
                    ).all()
                    if candidate.id not in claimed_existing_line_ids
                    and (candidate.qty or Decimal(0)) == qty
                    and (candidate.return_qty or Decimal(0)) == return_qty
                ]
                sn_value = str(_cell(row, index, "SN") or "").strip()
                if len(candidates) > 1 and sn_value:
                    candidates = [
                        candidate for candidate in candidates
                        if (candidate.serial_numbers or "").strip() == sn_value
                    ]
                description_value = str(_cell(row, index, "描述") or "").strip()
                if len(candidates) > 1 and description_value:
                    narrowed = [
                        candidate for candidate in candidates
                        if (candidate.description or "").strip() == description_value
                    ]
                    if narrowed:
                        candidates = narrowed
                if len(candidates) > 1:
                    raise WorkbookError(
                        "manual_line_ambiguous",
                        f"第 {row_no} 行 {order_no}/{part.pn_std} 在统一 WBDD 中有"
                        "多条相同数量明细，无法唯一认领；请保留实体ID或明确填 CREATE")
                if candidates:
                    existing_line = candidates[0]

            if existing_line is not None:
                claimed_existing_line_ids.add(existing_line.id)
                uploaded_entity_rows += 1
                uploaded_entity_ids.add(existing_line.id)
                refill = _v2_refill_for_existing_line(
                    db, row=row, index=index, row_no=row_no, line=existing_line,
                    resolved_part=part)
                if refill is not None:
                    out.append(refill)
                continue

            raw_manual = _cell(row, index, "人工未税单位成本")
            amount = inc = None
            if raw_manual not in (None, ""):
                amount = _v2_decimal(raw_manual, row_no=row_no,
                                     label="人工未税单位成本", required=True)
                inc = (amount * (Decimal("1") + TAX_RATE)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
            out.append(CostRefill(
                line_id=None, operation="CREATE", is_create=True,
                order_no=order_no, order_id=order.id, part_id=part.id, pn=part.pn_std,
                description=str(_cell(row, index, "描述") or "").strip() or None,
                qty=qty, return_qty=return_qty,
                serial_numbers=str(_cell(row, index, "SN") or "").strip() or None,
                unit_cost_ex_tax=amount, unit_cost_inc_tax=inc,
                reason=(str(_cell(row, index, "人工成本原因") or "").strip() or None),
                note=(str(_cell(row, index, "备注") or "").strip() or None),
            ))
            continue

        line = db.get(FMaintenanceLine, int(raw_id))
        if line is None or not line.is_active:
            raise WorkbookError("line_not_found",
                                f"第 {row_no} 行备件事实已不存在或已作废，请重新下载")
        # 行必须归属本项目（P1，Codex review #272）：防止拿别项目工作簿的
        # 实体ID（或构造行）越权 UPDATE/VOID 本项目之外的事实。
        owner_project = db.scalar(
            select(MaintenanceSourceOrderAssignment.project_id)
            .join(FMaintenanceOrder,
                  FMaintenanceOrder.id == line.order_id)
            .where(
                MaintenanceSourceOrderAssignment.source_order_id
                == FMaintenanceOrder.raw_order_id,
                MaintenanceSourceOrderAssignment.is_active.is_(True),
            )
            .limit(1)
        )
        if owner_project != project_id:
            raise WorkbookError("line_not_in_project",
                                f"第 {row_no} 行备件事实不属于本项目，请重新下载")
        # 只读事实哈希校验（只覆盖锁定列；可编辑列改动不触发）
        readonly_values = [_cell(row, index, name) for name in V2_PART_HASH_COLUMNS]
        if _v2_hash(readonly_values) != str(_cell(row, index, "只读哈希") or ""):
            raise WorkbookError(
                "readonly_cell_modified",
                f"第 {row_no} 行只读事实（单号/日期/XSDD/系统成本等）已修改或已过期，"
                "请重新下载；如需改数量/PN/备注请改黄底列")
        # 行级基线三路合并（2.7.0）：未触碰行直接跳过（服务端已变也不回写），
        # 触碰行按字段判定冲突；VOID 行在服务端已变时登记整行冲突。
        baseline = _parse_v2_row_base_token(
            _cell(row, index, V2_BASE_COLUMN), sheet="03_备件明细",
            entity_id=line.id, row_no=row_no)
        check_part_actuals(actual_values, row_no=row_no, baseline=baseline)
        address_column = "收货地址（只读）"
        address_hash = "收货地址参考哈希"
        if address_hash in baseline or address_column in index:
            if (address_hash not in baseline or address_column not in index
                    or _v2_hash([_cell(row, index, address_column)]) != baseline[address_hash]):
                raise WorkbookError("readonly_cell_modified",
                                    f"第 {row_no} 行收货地址为只读参考，请在需求单中更正后重新下载")
        baseline_order = db.get(FMaintenanceOrder, line.order_id)
        baseline_override = db.scalar(
            select(MaintenanceManualCostOverride).where(
                MaintenanceManualCostOverride.line_id == line.id,
                MaintenanceManualCostOverride.active.is_(True),
            ))
        server_values = _v2_part_row_values(
            line, baseline_order, baseline_override)
        row_label = str(server_values.get("维保单号") or line.id)
        if operation == "VOID":
            if _v2_server_row_changed(
                    server_values=server_values, baseline=baseline,
                    fields=V2_PART_BASE_FIELDS):
                if merge.record_row_conflict(
                        sheet="03_备件明细", row_label=row_label,
                        entity_id=line.id, action="VOID（整行作废）"):
                    merge.guard(sheet=V2_SHEET_PARTS, entity_id=line.id,
                                row_label=row_label, values=server_values,
                                fields=V2_PART_BASE_FIELDS)
                    out.append(CostRefill(line_id=line.id, operation="VOID",
                                          unit_cost_ex_tax=None, unit_cost_inc_tax=None,
                                          reason=None))
                continue
            merge.guard(sheet=V2_SHEET_PARTS, entity_id=line.id,
                        row_label=row_label, values=server_values,
                        fields=V2_PART_BASE_FIELDS)
            out.append(CostRefill(line_id=line.id, operation="VOID",
                                  unit_cost_ex_tax=None, unit_cost_inc_tax=None,
                                  reason=None))
            continue
        if operation and operation != "UPDATE":
            raise WorkbookError("invalid_operation",
                                f"第 {row_no} 行操作只能是 UPDATE、VOID 或留空")
        merged_row = _v2_merge_row(
            sheet="03_备件明细", row_label=row_label, entity_id=line.id,
            row=row, index=index, base_fields=V2_PART_BASE_FIELDS,
            server_values=server_values, baseline=baseline, ctx=merge)
        if merged_row is None:
            continue
        merge.guard(sheet=V2_SHEET_PARTS, entity_id=line.id, row_label=row_label,
                    values=server_values, fields=V2_PART_BASE_FIELDS)

        # 必须用 rebase 后的行：未触碰字段已换成服务端现值，refill 才不会拿
        # 导出时的旧值静默盖掉他人改动（D-02）。
        refill = _v2_refill_for_existing_line(
            db, row=merged_row, index=index, row_no=row_no, line=line)
        if refill is not None:
            out.append(refill)
    return (
        out,
        uploaded_entity_rows,
        uploaded_entity_ids,
        tuple(assignment_changes.values()),
    )
