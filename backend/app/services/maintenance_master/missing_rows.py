"""根据原下载行集、上传身份与当前事实识别缺失行。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    FProjectExpense,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_master.export_lines import (
    _v2_expense_row_values,
    _v2_part_row_values,
)
from app.services.maintenance_master.layout import (
    V2_EXPENSE_BASE_FIELDS,
    V2_PART_BASE_FIELDS,
    V2_SHEET_EXPENSE,
    V2_SHEET_SITE,
    V2_SITE_BASE_FIELDS,
)
from app.services.maintenance_master.merge import _V2MergeContext
from app.services.maintenance_master.metadata import _decode_base_hashes, _decode_row_ids
from app.services.maintenance_master.parse_site import _v2_parse_site
from app.services.maintenance_master.plans import CostRefill, SiteReturnFlag
from app.services.maintenance_master.site_rows import _v2_site_identity_values
from app.services.maintenance_workbook_part_actuals import V2_SHEET_PARTS
from app.services.maintenance_workbook_v2_values import _v2_row_base_hash


def site_changes(
    db: Session, project_id: str, ws, meta: dict[str, str],
    merge: _V2MergeContext, *, has_link_snapshot: bool,
) -> tuple[SiteReturnFlag, ...]:
    site_flags, uploaded_site_ids = _v2_parse_site(
        db, project_id, ws, merge, export_id=meta["export_id"], has_link_snapshot=has_link_snapshot,
    )
    site_flags = list(site_flags)
    # 2026-08-23：06 缺行=作废（用户口径：Excel 删行覆盖上传，没有的默认作废）
    export_site_ids = _decode_row_ids(meta.get("site_row_ids"))
    export_site_hashes = _decode_base_hashes(meta.get("site_base_hashes"))
    missing_site_ids = [sid for sid in export_site_ids
                        if sid not in uploaded_site_ids]
    for sid in missing_site_ids:
        line_row = db.get(MaintenanceSiteIssueLine, sid)
        issue_row = (db.get(MaintenanceSiteIssue, line_row.issue_id)
                     if line_row is not None else None)
        # 单头已作废（面板整单作废）的行与已软作废的行一样：删行 = 无事发生。
        # 否则旧文件删到这种行会进写集合，再被实体范围校验整本打回。
        if (line_row is not None and line_row.is_active
                and (issue_row is None
                     or issue_row.normalized_status != "void")):
            # 删行守卫与导出 meta 同口径：领用单号取身份号（hash），
            # 与旧版文件兼容；回执标签给用户看可读号。
            values = _v2_site_identity_values(line_row, issue_row) if issue_row else {}
            row_label = str(
                issue_row.display_no_effective if issue_row is not None else sid)
            exported_hash = export_site_hashes.get(sid)
            if (exported_hash is not None
                    and _v2_row_base_hash(values, V2_SITE_BASE_FIELDS)
                    != exported_hash):
                if not merge.record_row_conflict(
                        sheet="06_领用返还",
                        row_label=row_label,
                        entity_id=sid, action="删行=作废（服务端该行已变）"):
                    continue
            # 哈希吻合（没人动过）也要发指纹：那才是删行的常态路径
            # （Codex P1，2026-09-04）。
            if values:
                merge.guard(
                    sheet=V2_SHEET_SITE, entity_id=sid,
                    row_label=row_label,
                    values=values, fields=V2_SITE_BASE_FIELDS)
            site_flags.append(SiteReturnFlag(
                issue_line_id=sid, no_return=None, is_void=True))
    return tuple(site_flags)


def include_missing_parts(
    db: Session, cost_refills: tuple[CostRefill, ...], uploaded_line_ids: set[int],
    meta: dict[str, str], merge: _V2MergeContext, will_void_rows: list[dict],
) -> tuple[CostRefill, ...]:
    export_parts_ids = _decode_row_ids(meta.get("parts_row_ids"))
    export_parts_hashes = _decode_base_hashes(meta.get("parts_base_hashes"))
    voided_line_ids = {r.line_id for r in cost_refills if r.operation == "VOID"}
    for line_id_str in export_parts_ids - {str(i) for i in uploaded_line_ids}:
        line_id = int(line_id_str)
        if line_id in voided_line_ids:
            continue
        missing_line = db.get(FMaintenanceLine, line_id)
        exported_hash = export_parts_hashes.get(line_id_str)
        if (missing_line is not None and missing_line.is_active
                and exported_hash is not None):
            missing_order = db.get(FMaintenanceOrder, missing_line.order_id)
            missing_override = db.scalar(
                select(MaintenanceManualCostOverride).where(
                    MaintenanceManualCostOverride.line_id == line_id,
                    MaintenanceManualCostOverride.active.is_(True),
                ))
            values = _v2_part_row_values(
                missing_line, missing_order, missing_override)
            row_label = str(values.get("维保单号") or line_id_str)
            takeover = False
            if _v2_row_base_hash(values, V2_PART_BASE_FIELDS) != exported_hash:
                if not merge.record_row_conflict(
                        sheet="03_备件明细", row_label=row_label,
                        entity_id=line_id_str,
                        action="删行=作废（服务端该行已变）"):
                    continue
                takeover = True
            # 哈希吻合（没人动过）也要发指纹：那才是删行的常态路径，
            # 不发就等于把 validate→apply 窗口对整条常态路径敞着
            # （Codex P1，2026-09-04）。
            merge.guard(
                sheet=V2_SHEET_PARTS, entity_id=line_id,
                row_label=row_label, values=values,
                fields=V2_PART_BASE_FIELDS)
            cost_refills = cost_refills + (CostRefill(
                line_id=line_id, operation="VOID",
                unit_cost_ex_tax=None, unit_cost_inc_tax=None,
                reason=None),)
            will_void_rows.append(
                {"sheet": "03_备件明细", "entity_id": line_id_str,
                 "label": "",
                 "reason": ("上传文件缺行（接管覆盖）" if takeover
                            else "上传文件缺行")})
            continue
        cost_refills = cost_refills + (CostRefill(
            line_id=line_id, operation="VOID",
            unit_cost_ex_tax=None, unit_cost_inc_tax=None, reason=None),)
        will_void_rows.append({"sheet": "03_备件明细", "entity_id": line_id_str,
                               "label": "", "reason": "上传文件缺行"})
    return cost_refills


def include_missing_expenses(
    db: Session, expense_voids: list[str], uploaded_expense_present: set[str],
    meta: dict[str, str], merge: _V2MergeContext, will_void_rows: list[dict],
) -> None:
    # 缺行=作废只针对导出时存在的行（P1，Codex review #272）：
    # 导出后新导入的行不在导出全集里，天然豁免误杀。
    export_expense_ids = _decode_row_ids(meta.get("expense_row_ids"))
    export_expense_hashes = _decode_base_hashes(meta.get("expense_base_hashes"))
    missing_expense_ids = [rid for rid in export_expense_ids
                           if rid not in uploaded_expense_present]
    for rid in missing_expense_ids:
        expense_row = db.scalar(select(FProjectExpense).where(
            FProjectExpense.raw_line_id == rid))
        exported_hash = export_expense_hashes.get(rid)
        if (expense_row is not None and exported_hash is not None
                and _v2_row_base_hash(
                    _v2_expense_row_values(expense_row, ""),
                    V2_EXPENSE_BASE_FIELDS) != exported_hash):
            if not merge.record_row_conflict(
                    sheet="04_费用报销",
                    row_label=str(expense_row.bxd_no or rid),
                    entity_id=rid, action="删行=作废（服务端该行已变）"):
                continue
        if expense_row is not None:
            # 哈希吻合（没人动过）也要发指纹：那才是删行的常态路径
            # （Codex P1，2026-09-04）。
            merge.guard(
                sheet=V2_SHEET_EXPENSE, entity_id=rid,
                row_label=str(expense_row.bxd_no or rid),
                values=_v2_expense_row_values(expense_row, ""),
                fields=V2_EXPENSE_BASE_FIELDS)
        expense_voids.append(rid)
        will_void_rows.append({"sheet": "04_费用报销", "entity_id": rid, "label": ""})
