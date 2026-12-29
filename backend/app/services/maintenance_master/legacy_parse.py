"""V1 备件成本与领用标记解析。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_expense_collection_workbook import TAX_RATE, WorkbookError
from app.services.maintenance_master.global_baseline import _parse_global_cost_base_token
from app.services.maintenance_master.layout import _SITE_HEADERS
from app.services.maintenance_master.plans import CostRefill, SiteReturnFlag


def _decimal(value, *, label: str, row_no: int) -> Decimal:
    try:
        parsed = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, AttributeError, ValueError):
        raise WorkbookError("invalid_amount", f"第 {row_no} 行{label}不是合法数字")
    if parsed < 0:
        raise WorkbookError("invalid_amount", f"第 {row_no} 行{label}不能为负")
    return parsed.quantize(Decimal("0.01"))


def _global_line_in_scope(
    db: Session,
    *,
    line_id: int,
    allowed_project_ids: set[str] | None,
    lock_assignment: bool = False,
) -> FMaintenanceLine | None:
    """Return an active, assigned demand line only when its project is visible."""
    from app.services import maintenance_demands
    from app.services.query_filters import active_orders

    stmt = (
        select(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(
            MaintenanceSourceOrderAssignment,
            (MaintenanceSourceOrderAssignment.source_order_id
             == FMaintenanceOrder.raw_order_id)
            & MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        .where(
            FMaintenanceLine.id == line_id,
            FMaintenanceLine.is_active.is_(True),
            maintenance_demands.active_demand_condition(),
        )
    )
    stmt = active_orders(stmt, FMaintenanceOrder)
    if allowed_project_ids is not None:
        stmt = stmt.where(
            MaintenanceSourceOrderAssignment.project_id.in_(allowed_project_ids)
        )
    if lock_assignment:
        # Keep the active project edge stable between scope validation and the
        # override write. Reassignment uses the same row lock and therefore
        # either completes first (this query sees the new scope) or waits.
        stmt = stmt.with_for_update(of=MaintenanceSourceOrderAssignment)
    return db.scalar(stmt)


def _parse_cost_refills(
    db: Session,
    ws,
    *,
    headers: list[str],
    cost_col: int,
    reason_col: int,
    require_active_assignment: bool = False,
    allowed_project_ids: set[str] | None = None,
    require_concurrency_token: bool = False,
) -> list[CostRefill]:
    """缺价补录：只认隐藏列里的 line_id，未填金额的行原样不动。
    2026-08-17 全面放开：含税单价也可直接填写。"""
    key_col = len(headers) + 1
    token_col = key_col + 1
    out: list[CostRefill] = []
    seen_line_ids: set[int] = set()
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all(ec._text(v) == "" for v in row):
            continue
        raw_key = ec._text(row[key_col - 1]) if len(row) >= key_col else ""
        if not raw_key:
            raise WorkbookError(
                "line_not_recognized",
                f"第 {row_no} 行不是导出的备件行——需求单只能由氚云导入，本表只补价")
        try:
            line_id = int(raw_key)
        except (TypeError, ValueError):
            raise WorkbookError(
                "line_not_recognized",
                f"第 {row_no} 行的备件行标识无效，请重新下载",
            )
        if line_id in seen_line_ids:
            raise WorkbookError(
                "duplicate_line",
                f"第 {row_no} 行与前面重复引用同一备件行，请删除重复行",
            )
        seen_line_ids.add(line_id)

        base = None
        if require_concurrency_token:
            raw_token = row[token_col - 1] if len(row) >= token_col else None
            if raw_token in (None, ""):
                raise WorkbookError(
                    "missing_concurrency_token",
                    f"第 {row_no} 行缺少并发校验信息，请重新下载全局备件表",
                )
            base = _parse_global_cost_base_token(
                raw_token, line_id=line_id, row_no=row_no)

        raw_ex = row[cost_col - 1] if len(row) >= cost_col else None
        # 含税单价列（紧跟未税之后）
        inc_col = cost_col + 1
        raw_inc = row[inc_col - 1] if len(row) >= inc_col else None
        reason = (
            ec._text(row[reason_col - 1]) or None
            if len(row) >= reason_col else None
        )
        has_ex = ec._text(raw_ex) != ""
        has_inc = ec._text(raw_inc) != ""
        line = (
            _global_line_in_scope(
                db,
                line_id=line_id,
                allowed_project_ids=allowed_project_ids,
            )
            if require_active_assignment
            else db.get(FMaintenanceLine, line_id)
        )
        if line is None:
            code = "project_scope_denied" if require_active_assignment else "line_not_found"
            raise WorkbookError(
                code,
                f"第 {row_no} 行的备件行已不存在或不在当前可见项目范围，请重新下载"
                if require_active_assignment
                else f"第 {row_no} 行的备件行已不存在，请重新下载",
            )
        # D-0082：全局补价有签名基线。旧 03 表无基线，继续按原规则解析；
        # 06 领用数量也使用 _decimal，不能随金额一起改变。
        parse_cost = ec._manual_money if base is not None else _decimal
        if has_ex:
            ex_tax = parse_cost(raw_ex, label="未税单位成本", row_no=row_no)
            if (base is not None and ex_tax == base["unit_cost_ex_tax"]
                    and reason == base["reason"]):
                # 有未税价时含税列仅供展示。未修改的价格不从两位未税价反推。
                continue
            inc_tax = (ex_tax * (Decimal("1") + TAX_RATE)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
        elif has_inc:
            # 只填含税 → 推算未税
            inc_val = parse_cost(raw_inc, label="含税单位成本", row_no=row_no)
            inc_tax = inc_val
            ex_tax = (inc_val / (Decimal("1") + TAX_RATE)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            ex_tax = inc_tax = None

        if base is not None:
            if (
                ex_tax == base["unit_cost_ex_tax"]
                and inc_tax == base["unit_cost_inc_tax"]
                and reason == base["reason"]
            ):
                continue
            if inc_tax is not None:
                ec._check_money_limit(inc_tax, label="含税单位成本", row_no=row_no)
                # manual_cost_override 要求未税价正算得到相同含税价，反推未必可逆。
                if not has_ex and (ex_tax * (Decimal("1") + TAX_RATE)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ) != inc_tax:
                    raise WorkbookError(
                        "invalid_amount",
                        f"第 {row_no} 行含税单位成本无法按两位未税价还原，请填写未税单位成本",
                    )
            if ex_tax is None and base["override_version"] is None:
                raise WorkbookError(
                    "missing_amount",
                    f"第 {row_no} 行尚无人工成本，不能只填写变更原因",
                )
        elif not has_ex and not has_inc:
            continue
        out.append(CostRefill(
            line_id=line.id,
            unit_cost_ex_tax=ex_tax,
            unit_cost_inc_tax=inc_tax,
            reason=reason,
            base_override_version=(base["override_version"] if base else None),
            base_override_active=(base["override_active"] if base else None),
            base_unit_cost_ex_tax=(base["unit_cost_ex_tax"] if base else None),
            base_unit_cost_inc_tax=(base["unit_cost_inc_tax"] if base else None),
            base_reason=(base["reason"] if base else None),
        ))
    return out


def _parse_site_flags(
    db: Session,
    ws,
    *,
    project_id: str | None = None,
) -> list[SiteReturnFlag]:
    """2026-08-17 全面放开：06 所有列可改后回传覆盖。"""
    key_col = len(_SITE_HEADERS) + 1
    out: list[SiteReturnFlag] = []
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all(ec._text(v) == "" for v in row):
            continue
        raw_key = ec._text(row[key_col - 1]) if len(row) >= key_col else ""
        if not raw_key:
            raise WorkbookError("line_not_recognized",
                                f"第 {row_no} 行不是导出的领用行")
        existing_line = db.get(MaintenanceSiteIssueLine, raw_key)
        existing_issue = (
            db.get(MaintenanceSiteIssue, existing_line.issue_id)
            if existing_line is not None
            else None
        )
        if project_id is not None:
            if (
                existing_line is None
                or not existing_line.is_active
                or existing_issue is None
                or existing_issue.project_id != project_id
            ):
                raise WorkbookError(
                    "project_scope_denied",
                    f"第 {row_no} 行领用事实不属于当前项目，请重新下载",
                )

        issue_no = ec._text(row[0]) if len(row) > 0 and ec._text(row[0]) else None
        raw_date = ec._text(row[1]) if len(row) > 1 else ""
        parsed_date = None
        if raw_date:
            from datetime import datetime as dt_cls
            try:
                parsed_date = dt_cls.strptime(raw_date, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                try:
                    parsed_date = dt_cls.strptime(raw_date, "%Y/%m/%d").date()
                except (ValueError, TypeError):
                    parsed_date = None
        pn = ec._text(row[2]) if len(row) > 2 and ec._text(row[2]) else None
        sn = ec._text(row[3]) if len(row) > 3 and ec._text(row[3]) else None
        raw_qty = row[4] if len(row) > 4 else None
        qty = _decimal(raw_qty, label="领用数量", row_no=row_no) if ec._text(raw_qty) != "" else None
        raw_flag = ec._text(row[5]) if len(row) > 5 else ""
        no_return: bool | None = None
        if raw_flag != "":
            if raw_flag not in ("是", "否"):
                raise WorkbookError("invalid_flag",
                                    f"第 {row_no} 行「是否应返还」只能填 是 / 否")
            no_return = raw_flag == "否"
        remark = ec._text(row[6]) if len(row) > 6 and ec._text(row[6]) else None
        # The unsigned V1 template has no row/header OCC envelope.  Identity,
        # date, PN and quantity edits could otherwise detach PN from part_id or
        # overwrite a shared issue header in row order.  Current V2 supports
        # those edits safely; reject them here rather than silently corrupting
        # cost provenance.
        if existing_line is None or existing_issue is None:
            raise WorkbookError("line_not_found", f"第 {row_no} 行领用事实已不存在")
        if issue_no is not None and issue_no == existing_issue.display_no:
            # 导出展示的是可读展示号（决策 0006）：不是身份修改。
            issue_no = None
        requested_no = issue_no or existing_issue.issue_no
        requested_date = parsed_date or existing_issue.issue_date
        requested_pn = pn or existing_line.pn
        requested_qty = qty if qty is not None else existing_line.quantity
        if (
            requested_no != existing_issue.issue_no
            or requested_date != existing_issue.issue_date
            or requested_pn != existing_line.pn
            or requested_qty != existing_line.quantity
        ):
            raise WorkbookError(
                "legacy_site_identity_readonly",
                f"第 {row_no} 行使用旧版项目总表，领用单号/日期/PN/数量不可修改；"
                "请重新下载当前 V2 项目总表",
            )
        issue_no = parsed_date = pn = qty = None
        # 至少有一个字段变化才记录
        if no_return is None and remark is None and parsed_date is None and pn is None and sn is None and qty is None and issue_no is None:
            continue
        out.append(SiteReturnFlag(
            issue_line_id=raw_key,
            no_return=no_return,
            issue_no=issue_no,
            issue_date=parsed_date,
            pn=pn,
            serial_number=sn,
            quantity=qty,
            remark=remark,
        ))
    return out
