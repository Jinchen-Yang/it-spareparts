"""D-0080 项目领用退回表。每个原单和稳定备件只出现一次，导出与页面共用。"""

from collections import Counter
from decimal import Decimal
from operator import itemgetter
from typing import Literal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.config import ACTIVE_STATUS
from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.services.maintenance_demand_issue_comparison import project_order_candidates
from app.services.maintenance_export_ordering import wbdd_export_order_by
from app.services.maintenance_project_export import (
    ExportField,
    ProjectExportTooLarge,
    build_project_xlsx,
)
from app.services.maintenance_quantity_summary import (
    ZERO,
    _Quantities,
    project_part_actuals,
)

SheetStatus = Literal["all", "pending", "none", "partial", "complete", "exempt", "not_issued", "review"]
LABELS = {
    "review": "待核对", "none": "未返", "partial": "部分返还", "complete": "已返清",
    "exempt": "免返", "not_issued": "未领用",
}
ORDER_FIELDS = (
    "order_no", "order_date", "linked_sales_order_no", "demand_type",
    "warehouse", "salesperson", "business_type",
)
QTY_FIELDS = (
    "demand_qty", "issued_qty", "returned_qty", "pending_return_qty", "required_qty",
    "replaced_qty", "unused_qty", "exempt_qty", "unclassified_qty", "pending_requirement_qty",
)


def _demand_rows(db: Session, project_id: str):
    o, line = FMaintenanceOrder, FMaintenanceLine
    scope = project_order_candidates([project_id]).subquery()
    # 只选需求数量，不读原表的消耗、已发、返还、成本退货或待返数量。
    stmt = select(
        o.raw_order_id, *(getattr(o, field) for field in ORDER_FIELDS),
        line.part_id, func.coalesce(DimPart.pn_std, line.pn_std, line.pn_raw).label("pn"),
        line.description, line.qty,
    ).select_from(scope).join(o, o.id == scope.c.id).outerjoin(line, and_(
        line.order_id == o.id, line.is_active.is_(True),
    )).outerjoin(DimPart, DimPart.id == line.part_id).where(
        scope.c.voided.is_(False), scope.c.data_status == ACTIVE_STATUS,
    ).order_by(*wbdd_export_order_by())
    return db.execute(stmt.execution_options(yield_per=500))


def _return_state(q: _Quantities, *, matched: bool, linked: bool, known_part: bool, conflict: bool, unresolved: bool):
    reasons = []
    if not linked:
        reasons.append("未关联有效需求单")
    elif not known_part:
        reasons.append("备件身份待核对")
    elif not matched:
        reasons.append("需求单中无此备件")
    elif not q.demand_qty:
        reasons.append("需求数量缺失或无效")
    elif q.issued_qty.is_finite() and q.unused_qty.is_finite() and q.issued_qty + q.unused_qty > q.demand_qty:
        reasons.append("领用与未使用退回超过需求")
    valid_issue = all(value.is_finite() for value in (q.issued_qty, q.required_qty, q.exempt_qty, q.pending_requirement_qty))
    if not valid_issue:
        reasons.append("领用数量无效")
    if unresolved:
        reasons.append("领用关联待核对")
    if conflict:
        reasons.append("实收项目归属冲突")
    if q.pending_requirement_qty:
        reasons.append("应返或免返未判定")
    if q.requirement_mismatch_count:
        reasons.append("仓库冻结数量不一致")
    if q.unclassified_qty:
        reasons.append("实收类型未分类")
    if q.review_required_count:
        reasons.append("实收数量待核对")
    if not all(value.is_finite() for value in (q.unused_qty, q.replaced_qty, q.unclassified_qty)):
        reasons.append("实收数量无效")
    elif valid_issue and q.replaced_qty > q.required_qty and not q.pending_requirement_qty:
        reasons.append("已返旧件超过应返")
    pending = q.pending if matched and valid_issue and not (conflict or unresolved) else None
    if reasons or pending is None:
        return "review", "、".join(reasons) or "返还要求待核对", pending
    if not q.issued_qty:
        return "not_issued", None, pending
    if not q.required_qty:
        return "exempt", None, pending
    if not pending:
        return "complete", None, pending
    return ("partial" if q.replaced_qty else "none"), None, pending


def _number(value: Decimal | None):
    return format(value, ".3f") if value is not None and value.is_finite() else None


def _rows(db: Session, project_id: str, *, can_view_issues: bool):
    facts = project_part_actuals(db, project_id)
    actuals = facts.groups
    orders = {}
    demands = {}
    for line in _demand_rows(db, project_id):
        oid = line.raw_order_id
        if oid not in orders:
            orders[oid] = {k: getattr(line, k) for k in ORDER_FIELDS}
        if line.part_id is None:
            # 保留单头给实际记录定位，左连接的空明细不能增加一条备件。
            continue
        key = (oid, line.part_id, None)
        if key not in demands:
            demands[key] = {"pn": line.pn, "descriptions": {}, "qty": ZERO}
        data = demands[key]
        if line.description:
            data["descriptions"][line.description] = None
        if line.qty is None or not line.qty.is_finite() or line.qty < ZERO:
            data["qty"] = None
        elif data["qty"] is not None:
            data["qty"] += line.qty

    numbers = Counter(row["order_no"] for row in orders.values() if row["order_no"])
    # 未挂单、已失效单、退回型号不在原单上等仍保留本项目实际数量，不分摊。
    extra_keys = actuals.keys() - demands.keys()
    extra_ids = {part_id for _, part_id, _ in extra_keys if part_id is not None}
    pn_names = dict(db.execute(select(DimPart.id, DimPart.pn_std).where(
        DimPart.id.in_(extra_ids),
    )).all()) if extra_ids else {}
    for key in sorted(extra_keys, key=lambda k: (k[0] or "", k[1] or 0, k[2] or "")):
        demands[key] = {"pn": pn_names.get(key[1]) or key[2], "descriptions": {}, "qty": None}

    empty = dict.fromkeys(ORDER_FIELDS)
    for key, demand in demands.items():
        oid, part_id, _ = key
        order = orders.get(oid, empty)
        matched = oid is not None and part_id is not None and key not in extra_keys
        q = actuals.get(key) or _Quantities()
        q.demand_qty = demand["qty"]
        state, reason, pending = _return_state(
            q, matched=matched, linked=oid is not None, known_part=part_id is not None,
            conflict=oid in facts.conflicts, unresolved=(oid, part_id) in facts.unresolved,
        )
        issue_review = can_view_issues and (q.requirement_mismatch_count or q.pending_requirement_qty)
        yield {
            **order, "order_id": oid, "duplicate_order_no": numbers[order["order_no"]] > 1,
            "part_id": part_id, "pn": demand["pn"], "matched_demand": matched,
            "description": " / ".join(demand["descriptions"]) or None,
            **{k: _number(getattr(q, k)) for k in QTY_FIELDS if k not in ("returned_qty", "pending_return_qty")},
            "returned_qty": _number(q.replaced_qty + q.unused_qty),
            "pending_return_qty": _number(pending),
            "status": state, "status_label": LABELS[state], "review_reason": reason,
            # 现有核对抽屉按整单计算超量，只有 PN 超量不能保证原单有核对记录。
            "can_review_order": bool(oid and (
                oid in facts.conflicts or q.review_required_count or q.unclassified_qty or issue_review
            )),
        }


def return_sheet(
    db: Session, project_id: str, *, q: str, status: SheetStatus, can_view_issues: bool = False,
    page: int | None = None, page_size: int | None = None,
):
    query = (q or "").strip().casefold()
    counts = dict.fromkeys(("all", "pending", "complete", "review"), 0)
    rows = []
    total = 0
    start = (page - 1) * page_size if page else 0
    for row in _rows(db, project_id, can_view_issues=can_view_issues):
        if query and not any(query in (row[key] or "").casefold()
                             for key in ("order_no", "linked_sales_order_no", "pn", "description")):
            continue
        pending = Decimal(row["pending_return_qty"] or 0) > 0
        counts["all"] += 1
        counts["pending"] += int(pending)
        counts["complete"] += int(row["status"] == "complete")
        counts["review"] += int(row["status"] == "review")
        if status not in ("all", row["status"]) and not (status == "pending" and pending):
            continue
        if page is None or start <= total < start + page_size:
            rows.append(row)
        total += 1
    return {"rows": rows, "total": total, "counts": counts, "page": page, "page_size": page_size}


# B 至 M 对齐项目备件明细样表。只读下载用退回状态替代可编辑表的操作列。
_COLUMNS = (
    ("status_label", "退回状态", 14), ("order_no", "维保单号", 26), ("order_date", "制单日期", 15),
    ("linked_sales_order_no", "XSDD", 23), ("demand_type", "需求类型", 14), ("warehouse", "仓库", 20),
    ("salesperson", "销售人员", 14), ("business_type", "业务类型", 15), ("pn", "PN", 26),
    ("description", "描述", 38), ("demand_qty", "需求数量", 14), ("issued_qty", "领用数量", 14),
    ("returned_qty", "退回数量", 14), ("pending_return_qty", "待返旧件", 14),
    ("required_qty", "应返旧件", 14), ("replaced_qty", "已返旧件", 14), ("unused_qty", "未使用退回", 15),
    ("exempt_qty", "免返数量", 14), ("unclassified_qty", "未分类实收", 15),
    ("pending_requirement_qty", "未判定应返", 15), ("review_reason", "待核对原因", 40),
    ("order_id", "原单标识", 40),
)


def _column_value(key):
    if key not in QTY_FIELDS:
        return itemgetter(key)
    return lambda row: Decimal(row[key]) if row[key] is not None else None


def export_return_sheet(rows: list[dict]) -> bytes:
    if len(rows) > 1_048_575:
        raise ProjectExportTooLarge("超出 Excel 行数上限，请缩小筛选范围")
    colors = {
        "未返": "FCE0E0", "部分返还": "FFF1CC", "已返清": "D6F3DE",
        "免返": "E3EEFF", "未领用": "EBEEF2", "待核对": "FFE2C6",
    }
    fields = [
        ExportField(key, label, "领用退回表", _column_value(key), width=width,
                    value_colors=colors if key == "status_label" else None)
        for key, label, width in _COLUMNS
    ]
    return build_project_xlsx(rows, fields, title="领用退回表", freeze="C2")
