"""明细查询、成本证据及物料匹配。"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.dimensions import DimPart, PartAlias
from app.services import maintenance_cost_quality
from app.services.maintenance_assigned_lines import assigned_lines_query
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import _RANGE_PRESETS


def resolve_range(preset: str, date_from: date | None,
                  date_to: date | None) -> tuple[date, date]:
    """今天/昨天/本周/本月/自定义（#38）。周一为周首。"""
    if preset not in _RANGE_PRESETS:
        raise WorkbookError("invalid_range", f"时间预设必须是 {'/'.join(_RANGE_PRESETS)}")
    today = business_today()
    if preset == "today":
        return today, today
    if preset == "yesterday":
        return today - timedelta(days=1), today - timedelta(days=1)
    if preset == "this_week":
        return today - timedelta(days=today.weekday()), today
    if preset == "this_month":
        return today.replace(day=1), today
    if date_from is None or date_to is None:
        raise WorkbookError("invalid_range", "自定义区间必须同时给 from 与 to")
    if date_from > date_to:
        raise WorkbookError("invalid_range", "起始日期不能晚于结束日期")
    return date_from, date_to


def _assigned_lines(db: Session, **kwargs):
    """保留工作簿调用契约；网页/核对导出可在同一 SQL 上筛选、分页或迭代。"""
    return db.execute(assigned_lines_query(**kwargs)).all()


def _num(value) -> float | str:
    return float(value) if value is not None else ""


def _line_cost_evidence(line, override, *, basis: str) -> dict:
    """Canonical normalized line cost for workbook and row-API consumers."""
    normalized_amount = (
        line.cost_amount_inc_tax if basis == "inc" else line.cost_amount_ex_tax
    )
    manual_unit = None
    if override is not None:
        manual_unit = (
            override.unit_cost_inc_tax
            if basis == "inc"
            else override.unit_cost_ex_tax
        )
    fact = maintenance_cost_quality.normalized_line_cost(
        source=line.cost_source,
        tax_basis=line.cost_tax_basis,
        legacy_amount=line.cost_amount,
        normalized_amount=normalized_amount,
        normalized_basis=basis,
        anomaly_flags=line.anomaly_flags,
        qty=line.qty,
        return_qty=line.return_qty,
        manual_unit_cost=manual_unit,
        manual_active=override is not None and override.active is True,
    )
    if fact["tier"] == "missing":
        unit = None
    elif fact["source"] == "manual" and override is not None:
        unit = manual_unit
    else:
        unit = line.unit_cost_inc_tax if basis == "inc" else line.unit_cost_ex_tax
    return {**fact, "unit_cost": unit}


def _exact_part_for_pn(db: Session, pn: str) -> DimPart | None:
    normalized = pn.strip().upper()
    part = db.scalar(select(DimPart).where(
        DimPart.pn_std == normalized,
        DimPart.status != "merged",
    ))
    if part is not None:
        return part
    return db.scalar(
        select(DimPart)
        .join(PartAlias, PartAlias.part_id == DimPart.id)
        .where(
            PartAlias.pn_raw == pn.strip(),
            PartAlias.status == "active",
            DimPart.status != "merged",
        )
    )
