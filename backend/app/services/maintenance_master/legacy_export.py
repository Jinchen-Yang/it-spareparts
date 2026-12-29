"""V1 项目工作簿和全项目备件行级下载。"""

from __future__ import annotations

import io
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from openpyxl.styles import Font, PatternFill
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.config import get_settings
from app.models.maintenance import MaintenanceManualCostOverride
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectContract
from app.models.maintenance_project_operations import (
    MaintenanceCollectionSnapshot,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services import maintenance_expense_collection_workbook as ec, maintenance_periods
from app.services.excel_text_safety import SafeTextWorkbook
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import (
    _canonical_contract_read_model,
    _current_contracts,
)
from app.services.maintenance_master.global_baseline import _global_cost_base_token
from app.services.maintenance_master.layout import (
    ALL_SHEETS,
    GLOBAL_SHEET,
    PROTOCOL_VERSION,
    SHEET_BASICS,
    SHEET_COLLECTION,
    SHEET_EXPENSE,
    SHEET_OVERVIEW,
    SHEET_PARTS,
    SHEET_SITE,
    _EDITABLE,
    _GLOBAL_HEADERS,
    _META_SHEET,
    _PARTS_HEADERS,
    _READONLY,
    _SITE_HEADERS,
)
from app.services.maintenance_master.values import (
    _assigned_lines,
    _line_cost_evidence,
    _num,
    resolve_range,
)


def _style(ws, headers: list[str], fills: list[PatternFill]) -> None:
    ws.append(headers)
    for idx, fill in enumerate(fills, start=1):
        cell = ws.cell(row=1, column=idx)
        cell.fill = fill
        cell.font = Font(bold=True)


def _hide_key_column(ws, headers: list[str]) -> None:
    """行标识写进隐藏列：可编辑列不能当主键（改了单号就对不上行）。"""
    ws.column_dimensions[
        ws.cell(row=1, column=len(headers) + 1).column_letter].hidden = True


def _sheet_basics(wb, db: Session, project: MaintenanceProject,
                  contracts: list[MaintenanceProjectContract]) -> None:
    ws = wb.create_sheet(SHEET_BASICS)
    _style(ws, ["字段", "值"], [_READONLY, _READONLY])
    for label, value in (
        ("项目编号", project.project_code),
        ("项目名称", project.display_name),
        ("业务类型", project.business_type or ""),
        ("项目经理(CMO)", project.cmo_name or ""),
        ("销售人员", project.salesperson or ""),
        # 读侧动态计算，不读存库快照：该列只在某次写入时刷新，期限回填后
        # 会一直停着旧值，导致「项目状态=期限缺失」紧挨着完好的服务期。
        ("项目状态", maintenance_periods.lifecycle_status(
            project.period_from, project.period_to, business_today())),
        ("硬盘不返还默认值(项目级)", "是" if project.no_return_default else "否"),
        ("合同编号(XSDD)", "、".join(c.contract_no for c in contracts)),
        ("前置库种类数 / 件数 / 金额(含税)", "尚未接入"),
    ):
        ws.append([label, value])


def _sheet_overview(wb, db: Session, project: MaintenanceProject,
                    contracts: list[MaintenanceProjectContract],
                    lines, *, overrides=None) -> None:
    overrides = overrides or {}
    ws = wb.create_sheet(SHEET_OVERVIEW)
    _style(ws, ["合同编号", "合同额(含税)", "原始合同状态", "是否计入总额",
                "生效日期", "失效日期"],
           [_READONLY] * 6)
    for c in contracts:
        ws.append([c.contract_no, _num(c.amount_inc_tax), c.contract_status or "",
                   "是" if c.included_in_total else "否",
                   c.effective_from.isoformat() if c.effective_from else "",
                   c.effective_to.isoformat() if c.effective_to else ""])
    ws.append([])
    ws.append(["关键指标", "值"])
    contract = _canonical_contract_read_model(db, project.project_id)
    total = contract["amount_inc_tax"]
    cost_facts = [
        _line_cost_evidence(ln, overrides.get(ln.id), basis="inc")
        for ln, _o, _p in lines
    ]
    known = sum(
        (fact["amount"] or Decimal(0))
        for fact in cost_facts
        if fact["tier"] != "missing"
    )
    missing = sum(1 for fact in cost_facts if fact["tier"] == "missing")
    collected = db.execute(
        select(func.coalesce(func.sum(MaintenanceCollectionSnapshot.cumulative_amount), 0))
        .where(MaintenanceCollectionSnapshot.project_id == project.project_id,
               MaintenanceCollectionSnapshot.status == "confirmed")
    ).scalar_one()
    # 缺数据的行照常展示，缺失只提示、不按 0 计（表 6 §02 口径）
    ws.append(["合同总额(含税)", _num(total)])
    ws.append(["累计回款(含税)", _num(collected)])
    ws.append(["项目已计成本(含税)", _num(known)])
    ws.append(["成本率(进度条口径)",
               f"{known / total * 100:.1f}%"
               if total is not None and total > 0 else ""])
    if contract["contract_shared"]:
        contract_basis = "不完整：当前合同存在跨项目共享/归属冲突，总额与成本率不展示"
    elif contract["contract_incomplete"]:
        contract_basis = "不完整：当前合同金额、映射或唯一性事实缺失，总额与成本率不展示"
    else:
        contract_basis = "完整：当前含税合同事实"
    ws.append(["合同额口径", contract_basis])
    ws.append(["缺失成本行数", missing])


def _sheet_parts(wb, db: Session, lines, *, project_name_by_id=None,
                 overrides=None) -> None:
    overrides = overrides or {}
    ws = wb.create_sheet(SHEET_PARTS)
    # 2026-08-17 全面放开：未税单价+含税单价+变更原因 三列黄底可改
    _style(ws, _PARTS_HEADERS,
           [_READONLY] * 11 + [_EDITABLE, _EDITABLE, _EDITABLE])
    for ln, order, _pid in lines:
        override = overrides.get(ln.id)
        ex_fact = _line_cost_evidence(ln, override, basis="ex")
        inc_fact = _line_cost_evidence(ln, override, basis="inc")
        resolved_source = (
            inc_fact["source"]
            if inc_fact["tier"] != "missing"
            else (ln.cost_source or "none")
        )
        ws.append([
            order.order_no, order.order_date.isoformat() if order.order_date else "",
            order.linked_sales_order_no or "", order.project_raw or "",
            ln.pn_std or ln.pn_raw or "", ln.description or "",
            _num(ln.qty), _num(ln.return_qty), ln.serial_numbers or "",
            order.warehouse or "", resolved_source,
            _num(ex_fact["unit_cost"]), _num(inc_fact["unit_cost"]),
            override.reason if resolved_source == "manual" and override else "",
        ])
        ws.cell(row=ws.max_row, column=len(_PARTS_HEADERS) + 1, value=ln.id)
    _hide_key_column(ws, _PARTS_HEADERS)


def _sheet_site(wb, db: Session, project_id: str) -> None:
    ws = wb.create_sheet(SHEET_SITE)
    # 2026-08-17 全面放开：所有列黄底可改
    _style(ws, _SITE_HEADERS, [_EDITABLE] * 7)
    rows = db.execute(
        select(MaintenanceSiteIssueLine, MaintenanceSiteIssue)
        .join(MaintenanceSiteIssue,
              MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id)
        .where(MaintenanceSiteIssue.project_id == project_id)
        .order_by(MaintenanceSiteIssue.issue_date, MaintenanceSiteIssueLine.line_no)
    ).all()
    for line, issue in rows:
        ws.append([
            issue.display_no_effective, issue.issue_date.isoformat() if issue.issue_date else "",
            line.pn, line.serial_number or "", _num(line.quantity),
            "" if line.no_return is None else ("否" if line.no_return else "是"),
            "",
        ])
        ws.cell(row=ws.max_row, column=len(_SITE_HEADERS) + 1, value=line.issue_line_id)
    _hide_key_column(ws, _SITE_HEADERS)


def build_project_master(db: Session, *, project_id: str,
                         sheets: tuple[str, ...] = ALL_SHEETS) -> bytes | None:
    """项目总表：默认六 sheet；传 sheets 子集即「各 tab 单 sheet 下载」。"""
    project = db.get(MaintenanceProject, project_id)
    if project is None:
        return None
    unknown = [name for name in sheets if name not in ALL_SHEETS]
    if unknown:
        raise WorkbookError("unknown_sheet", f"未知 sheet：{'、'.join(unknown)}")
    contracts = ec._contracts(db, project_id)
    current_contracts = _current_contracts(db, project_id)
    lines = _assigned_lines(db, project_id=project_id, window=None, export_order=True)
    line_ids = [line.id for line, _order, _project_id in lines]
    active_overrides = {
        override.line_id: override
        for override in db.scalars(
            select(MaintenanceManualCostOverride)
            .where(
                MaintenanceManualCostOverride.line_id.in_(line_ids),
                MaintenanceManualCostOverride.active.is_(True),
            )
            .order_by(MaintenanceManualCostOverride.line_id)
        ).all()
    } if line_ids else {}

    wb = SafeTextWorkbook()
    wb.remove(wb.active)
    for name in sheets:
        if name == SHEET_BASICS:
            _sheet_basics(wb, db, project, current_contracts)
        elif name == SHEET_OVERVIEW:
            _sheet_overview(
                wb, db, project, current_contracts, lines,
                overrides=active_overrides)
        elif name == SHEET_PARTS:
            _sheet_parts(wb, db, lines, overrides=active_overrides)
        elif name == SHEET_EXPENSE:
            ec._build_expense_sheet(wb, db, project_id=project_id)
        elif name == SHEET_COLLECTION:
            ec._build_collection_sheet(wb, db, project_id, contracts)
        elif name == SHEET_SITE:
            _sheet_site(wb, db, project_id)

    meta = wb.create_sheet(_META_SHEET)
    meta.append(["协议版本", PROTOCOL_VERSION])
    meta.append(["项目ID", project_id])
    meta.append(["导出ID", str(uuid4())])
    meta.append(["导出时间", datetime.now(timezone.utc).isoformat()])
    meta.append(["包含 sheet", "、".join(sheets)])
    meta.sheet_state = "hidden"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_global_lines(
    db: Session,
    *,
    preset: str,
    date_from: date | None = None,
    date_to: date | None = None,
    allowed_project_ids: set[str] | None = None,
) -> bytes:
    """主页全局下载：当前账号可见项目的备件行级表（系统回填价之后）。"""
    window = resolve_range(preset, date_from, date_to)
    lines = _assigned_lines(
        db,
        project_id=None,
        window=window,
        allowed_project_ids=allowed_project_ids,
        export_order=True,
    )
    project_ids = {project_id for _line, _order, project_id in lines}
    names = dict(db.execute(
        select(MaintenanceProject.project_id, MaintenanceProject.display_name)
        .where(MaintenanceProject.project_id.in_(project_ids))
    ).all()) if project_ids else {}
    line_ids = [line.id for line, _order, _project_id in lines]
    overrides = {
        override.line_id: override
        for override in db.scalars(
            select(MaintenanceManualCostOverride)
            .where(MaintenanceManualCostOverride.line_id.in_(line_ids))
            .order_by(MaintenanceManualCostOverride.line_id)
        ).all()
    } if line_ids else {}

    wb = SafeTextWorkbook()
    wb.remove(wb.active)
    ws = wb.create_sheet(GLOBAL_SHEET)
    _style(ws, _GLOBAL_HEADERS, [_READONLY] * 9 + [_EDITABLE, _READONLY, _EDITABLE])
    # 表头占一行，此后每条明细追加一行。避免每写一行都用 max_row 扫描已有单元格。
    use_row_counter = get_settings().maintenance_workbook_row_counter
    for row_no, (ln, order, pid) in enumerate(lines, start=2):
        override = overrides.get(ln.id)
        ex_fact = _line_cost_evidence(ln, override, basis="ex")
        inc_fact = _line_cost_evidence(ln, override, basis="inc")
        resolved_source = (
            inc_fact["source"]
            if inc_fact["tier"] != "missing"
            else (ln.cost_source or "none")
        )
        visible_reason = (
            override.reason
            if resolved_source == "manual" and override is not None else None
        )
        ws.append([
            names.get(pid, ""), order.linked_sales_order_no or "",
            order.order_no, order.order_date.isoformat() if order.order_date else "",
            ln.pn_std or ln.pn_raw or "", ln.description or "",
            _num(ln.qty), _num(ln.return_qty), resolved_source,
            _num(ex_fact["unit_cost"]), _num(inc_fact["unit_cost"]),
            visible_reason or "",
        ])
        key_row = row_no if use_row_counter else ws.max_row
        ws.cell(row=key_row, column=len(_GLOBAL_HEADERS) + 1, value=ln.id)
        ws.cell(
            row=key_row,
            column=len(_GLOBAL_HEADERS) + 2,
            value=_global_cost_base_token(
                line=ln,
                override=override,
                display_unit_cost_ex_tax=ex_fact["unit_cost"],
                display_unit_cost_inc_tax=inc_fact["unit_cost"],
                visible_reason=visible_reason,
            ),
        )
    _hide_key_column(ws, _GLOBAL_HEADERS)
    ws.column_dimensions[
        ws.cell(row=1, column=len(_GLOBAL_HEADERS) + 2).column_letter
    ].hidden = True

    meta = wb.create_sheet(_META_SHEET)
    meta.append(["协议版本", PROTOCOL_VERSION])
    meta.append(["时间预设", preset])
    meta.append(["区间", f"{window[0].isoformat()}~{window[1].isoformat()}"])
    meta.append(["导出ID", str(uuid4())])
    meta.sheet_state = "hidden"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
