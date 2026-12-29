"""只读校验各表变更、实体归属及合单计划。"""

from __future__ import annotations

import hashlib
import io

from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.security import FULL_SCOPE_ROLES, UserContext
from app.services import (
    maintenance_expense_collection_workbook as ec,
    maintenance_site_issue_merge as site_merges,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import (
    V2_ALL_SHEETS,
    V2_SHEET_EXPENSE,
    V2_SHEET_OVERVIEW,
    V2_SHEET_PLAN,
    V2_SHEET_RECEIPTS,
    V2_SHEET_SITE,
)
from app.services.maintenance_master.merge import _V2MergeContext, _unmatched_pn_error
from app.services.maintenance_master.metadata import _v2_verify_meta
from app.services.maintenance_master.missing_finance import (
    milestone_changes_for_sheet,
    receipt_changes,
)
from app.services.maintenance_master.missing_rows import (
    include_missing_expenses,
    include_missing_parts,
    site_changes,
)
from app.services.maintenance_master.parse_expenses import _v2_parse_expenses
from app.services.maintenance_master.parse_overview import overview_changes
from app.services.maintenance_master.parse_parts import _v2_parse_parts
from app.services.maintenance_master.plans import (
    CostRefill,
    MasterV2Plan,
    SiteReturnFlag,
    SourceOrderAssignmentChange,
    V2MilestoneChange,
)
from app.services.maintenance_master.scope import _v2_assert_entity_scope
from app.services.maintenance_master.site_numbers import _v2_check_site_issue_numbers
from app.services.maintenance_workbook_part_actuals import (
    V2_SHEET_PARTS,
    _check_part_actual_formulas,
)


def validate_project_master_v2(
    db: Session,
    *,
    project_id: str,
    data: bytes,
    user_ctx: UserContext | None = None,
    force_takeover: bool = False,
) -> MasterV2Plan:
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:
        raise WorkbookError("invalid_file", f"无法读取 .xlsx：{type(exc).__name__}") from exc
    meta = _v2_verify_meta(db, wb, project_id)
    merge = _V2MergeContext(force_takeover=force_takeover)
    included_meta = tuple(
        name.strip() for name in meta["included_sheets"].split(",") if name.strip()
    )
    included = tuple(name for name in included_meta if name in V2_ALL_SHEETS[:-2])

    cost_refills: tuple[CostRefill, ...] = ()
    site_flags: tuple[SiteReturnFlag, ...] = ()
    expense_updates: list[ec.ExpenseUpdate] = []
    expense_voids: list[str] = []
    receipt_ops: tuple[ec.CollectionOp, ...] = ()
    milestone_changes: tuple[V2MilestoneChange, ...] = ()
    will_void_rows: list[dict] = []
    uploaded_line_ids: set[int] = set()
    assignment_changes: tuple[SourceOrderAssignmentChange, ...] = ()
    contract_amount_change = None
    project_note_change = None
    if V2_SHEET_OVERVIEW in included:
        project_note_change, contract_amount_change = overview_changes(
            db, project_id=project_id, data=data, meta=meta, included=included,
            ws=wb[V2_SHEET_OVERVIEW], user_ctx=user_ctx, merge=merge,
        )
    if V2_SHEET_PARTS in included:
        _check_part_actual_formulas(data, wb[V2_SHEET_PARTS])
        (parsed_refills, _row_count, uploaded_line_ids,
         assignment_changes) = _v2_parse_parts(
            db, project_id, wb[V2_SHEET_PARTS], merge)
        cost_refills = tuple(parsed_refills)
        if (assignment_changes and user_ctx is not None
                and user_ctx.role not in FULL_SCOPE_ROLES):
            raise WorkbookError(
                "assignment_permission_denied",
                "这份项目总表会更正统一 WBDD 的项目归属，仅管理员或全量项目账号可确认")
    if V2_SHEET_SITE in included:
        site_flags = site_changes(
            db, project_id, wb[V2_SHEET_SITE], meta, merge,
            has_link_snapshot=(V2_SHEET_PARTS in included and meta.get("site_demand_link_snapshot") == "1"),
        )
    if V2_SHEET_EXPENSE in included:
        (expense_updates, expense_voids,
         uploaded_expense_present) = _v2_parse_expenses(
            db, project_id, wb[V2_SHEET_EXPENSE], merge)
    if V2_SHEET_RECEIPTS in included:
        receipt_ops = receipt_changes(
            db, project_id, wb[V2_SHEET_RECEIPTS], meta, merge, will_void_rows,
        )
    if V2_SHEET_PLAN in included:
        milestone_changes = milestone_changes_for_sheet(
            db, project_id, wb[V2_SHEET_PLAN], meta, will_void_rows,
        )

    for refill in cost_refills:
        if refill.operation == "VOID":
            will_void_rows.append({"sheet": "03_备件明细", "entity_id": str(refill.line_id),
                                   "label": f"{refill.order_no or ''}"})

    # 03 缺行=作废（用户 2026-08-20 拍板，与 04 同语义）：只命中「导出时存在、
    # 上传时消失」的行；导出后新导入的行不在导出全集里，天然豁免。
    if V2_SHEET_PARTS in included:
        cost_refills = include_missing_parts(
            db, cost_refills, uploaded_line_ids, meta, merge, will_void_rows,
        )
    if V2_SHEET_EXPENSE in included:
        include_missing_expenses(
            db, expense_voids, uploaded_expense_present, meta, merge, will_void_rows,
        )

        # 2026-08-22 用户拍板：撤销行损失防呆（原 50% 批量损失拦截）——
        # 线上进入大批量作废期，需要能全量增删改。缺行=作废的语义与审计不变；
        # 误传风险由前端的 will_void_rows 确认弹窗兜底。

    unmatched_error = _unmatched_pn_error(db, merge)
    if unmatched_error is not None:
        raise unmatched_error

    # Metadata HMAC proves the exported identity envelope was not forged, while
    # this live check proves every explicit/implicit target still belongs to
    # the URL project.  Do not treat signed metadata as an authorization cache.
    _v2_assert_entity_scope(
        db,
        project_id=project_id,
        part_ids={
            int(refill.line_id)
            for refill in cost_refills
            if not refill.is_create and refill.line_id is not None
        },
        site_ids={
            flag.issue_line_id for flag in site_flags if not flag.is_create
        },
        expense_ids=(
            {
                update.raw_line_id
                for update in expense_updates
                if not getattr(update, "is_create", False)
            }
            | set(expense_voids)
        ),
    )

    merges = site_merges.plan_merges(
        db, project_id, _v2_check_site_issue_numbers(db, project_id, site_flags), site_flags,
        intents=merge.site_header_intents, issue_rows=merge.site_issue_rows,
    )
    for item in merges:
        merge.changes.append({"sheet": V2_SHEET_SITE, "row": item["target_issue_no"],
            "entity_id": item["survivor_issue_id"], "field": "领用单合并", "old": "",
            "new": item["message"]})
    return MasterV2Plan(
        project_id=project_id,
        sheets=included,
        export_id=meta["export_id"],
        file_sha256=hashlib.sha256(data).hexdigest(),
        expected_workbook_revision=int(meta["workbook_revision"]),
        expected_workbook_data_version=meta["workbook_data_version"],
        row_guards=tuple(merge.guards),
        cost_refills=cost_refills,
        site_flags=site_flags,
        site_issue_merges=merges,
        site_header_intents=tuple(merge.site_header_intents),
        site_issue_rows=merge.site_issue_rows,
        expense_updates=tuple(expense_updates),
        receipt_ops=receipt_ops,
        milestone_changes=milestone_changes,
        assignment_changes=assignment_changes,
        contract_amount_change=contract_amount_change,
        project_note_change=project_note_change,
        expense_voids=tuple(expense_voids),
        will_void_rows=tuple(will_void_rows),
        force_takeover=merge.force_takeover,
        field_changes=tuple(merge.changes),
        conflicts=tuple(merge.conflicts),
        overridden=tuple(merge.overridden),
        warnings=tuple(merge.warnings),
        voided_rows=tuple(merge.voided_rows),
    )
