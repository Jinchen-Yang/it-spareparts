"""V1 工作簿验证、写入和版本更新。"""

from __future__ import annotations

import io

from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.models.maintenance import FMaintenanceLine
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services import (
    maintenance_expense_collection_workbook as ec,
    maintenance_field_protection as field_protection,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.cost_writes import _merge_manual_cost_to_line
from app.services.maintenance_master.layout import (
    ALL_SHEETS,
    GLOBAL_SHEET,
    SHEET_COLLECTION,
    SHEET_EXPENSE,
    SHEET_PARTS,
    SHEET_SITE,
    _GLOBAL_HEADERS,
    _PARTS_HEADERS,
)
from app.services.maintenance_master.legacy_locks import (
    _lock_global_refill_rows,
    _lock_v1_site_rows,
)
from app.services.maintenance_master.legacy_parse import _parse_cost_refills, _parse_site_flags
from app.services.maintenance_master.plans import CostRefill, MasterPlan, SiteReturnFlag
from app.services.maintenance_site_issue_facts import (
    LegacySiteIssueEditContext,
    apply_locked_site_issue_edits,
)


def validate(db: Session, *, project_id: str | None, data: bytes) -> MasterPlan:
    """解析并产出无副作用计划；任何一行不合法即整份拒绝（与 AB-3 同语义）。"""
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:                                    # noqa: BLE001
        raise WorkbookError("invalid_file",
                            f"无法读取 .xlsx：{type(exc).__name__}") from exc
    present = [name for name in ALL_SHEETS if name in wb.sheetnames]
    if not present:
        raise WorkbookError(
            "missing_sheet",
            f"文件里没有任何可识别的工作表（期望其一：{'、'.join(ALL_SHEETS)}）")

    refills: list[CostRefill] = []
    flags: list[SiteReturnFlag] = []
    if SHEET_PARTS in wb.sheetnames:
        refills = _parse_cost_refills(
            db,
            wb[SHEET_PARTS],
            headers=_PARTS_HEADERS,
            cost_col=12,
            reason_col=14,
            require_active_assignment=project_id is not None,
            allowed_project_ids=({project_id} if project_id is not None else None),
        )
    if SHEET_SITE in wb.sheetnames:
        flags = _parse_site_flags(
            db, wb[SHEET_SITE], project_id=project_id)

    inner = None
    if project_id is not None and (SHEET_EXPENSE in wb.sheetnames
                                   or SHEET_COLLECTION in wb.sheetnames):
        # 04/05 直接复用 AB-3 已验收的解析；缺哪张就跳过哪张
        inner = ec.validate_partial(db, project_id=project_id, workbook=wb)
    return MasterPlan(project_id=project_id, cost_refills=tuple(refills),
                      site_flags=tuple(flags), inner=inner,
                      sheets=tuple(present))


def validate_global(
    db: Session,
    *,
    data: bytes,
    allowed_project_ids: set[str] | None = None,
) -> MasterPlan:
    """主页全局备件行级表回传：只有补价一件事。"""
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:                                    # noqa: BLE001
        raise WorkbookError("invalid_file",
                            f"无法读取 .xlsx：{type(exc).__name__}") from exc
    if GLOBAL_SHEET not in wb.sheetnames:
        raise WorkbookError("missing_sheet", f"缺少工作表：{GLOBAL_SHEET}")
    refills = _parse_cost_refills(db, wb[GLOBAL_SHEET], headers=_GLOBAL_HEADERS,
                                  cost_col=10, reason_col=12,
                                  require_active_assignment=True,
                                  allowed_project_ids=allowed_project_ids,
                                  require_concurrency_token=True)
    return MasterPlan(project_id=None, cost_refills=tuple(refills),
                      sheets=(GLOBAL_SHEET,))


# ------------------------------------------------------------------ 应用

def apply(
    db: Session,
    plan: MasterPlan,
    *,
    operated_by: str,
    import_batch_id: str,
    _prelocked_workbook_states: dict | None = None,
    _line_project_ids: dict[int, str] | None = None,
) -> dict:
    """整份事务应用；上传即覆盖。"""
    workbook_state = None
    operating_fact_changed = False
    changed_project_ids: set[str] = set()
    if plan.project_id is not None:
        # Standalone V1 and nested 04/05 uploads share the same global lock
        # prefix as V2: workbook state -> project.  The inner service receives
        # this already-locked state and therefore neither reverses the order nor
        # advances the revision a second time.
        workbook_state = ec._lock_project_apply_context(
            db, project_id=plan.project_id)
        refill_line_ids = [
            int(refill.line_id)
            for refill in plan.cost_refills
            if refill.line_id is not None
        ]
        if len(refill_line_ids) != len(plan.cost_refills):
            raise WorkbookError(
                "invalid_plan", "V1 项目总表包含无效备件行标识")
        _lock_global_refill_rows(
            db,
            line_ids=refill_line_ids,
            allowed_project_ids={plan.project_id},
            prelocked_project_ids={plan.project_id},
        )
        _lock_v1_site_rows(
            db,
            project_id=plan.project_id,
            issue_line_ids=[flag.issue_line_id for flag in plan.site_flags],
        )
    # Stable lock order prevents two uploads with different Excel row orders
    # from taking assignment locks in opposite order.
    for refill in sorted(plan.cost_refills, key=lambda item: item.line_id or -1):
        refill_changed = False
        # 备注与成本独立——只改备注/原因不写覆盖表
        if refill.unit_cost_ex_tax is not None or refill.reason is not None:
            refill_changed = _merge_manual_cost_to_line(
                db, refill, operated_by=operated_by
            )
            operating_fact_changed = refill_changed or operating_fact_changed
        if refill.note is not None:
            line = db.get(FMaintenanceLine, refill.line_id)
            if line is not None:
                before_fields = field_protection.snapshot_fields(line)
                note = field_protection.normalized_value("line_note", refill.note)
                if field_protection.changed_fields(before_fields, {"line_note": note}):
                    line.line_note = note
                    field_protection.record_manual_changes(
                        line, before=before_fields, operated_by=operated_by,
                        source="workbook_manual",
                    )
                    _write_audit(
                        db, project_id=plan.project_id or _line_project_ids[line.id],
                        entity_type="maintenance_line", entity_id=line.id,
                        action="UPDATE", operated_by=operated_by,
                        reason="工作簿备注修改",
                        before={"line_note": before_fields["line_note"]},
                        after={"line_note": line.line_note,
                               "manual_override": line.manual_override},
                    )
                    refill_changed = True
                    operating_fact_changed = True
        if refill_changed and _line_project_ids is not None:
            project_id = _line_project_ids.get(int(refill.line_id))
            if project_id is None:
                raise WorkbookError(
                    "project_scope_denied",
                    "工作簿包含归属已变化的备件行，请重新下载",
                )
            changed_project_ids.add(project_id)

    from app.services import maintenance_site_return_requirements as requirements
    requirement_before = {
        flag.issue_line_id: requirements.snapshot(line)
        for flag in plan.site_flags
        if (line := db.get(MaintenanceSiteIssueLine, flag.issue_line_id)) is not None
    }
    for flag in plan.site_flags:
        line = db.get(MaintenanceSiteIssueLine, flag.issue_line_id)
        if line is None:
            raise WorkbookError("line_not_found",
                                f"领用行 {flag.issue_line_id} 已不存在，请重新下载")
        issue = db.get(MaintenanceSiteIssue, line.issue_id)
        patch = {"no_return": flag.no_return, **{
            key: value for key in ("pn", "serial_number", "quantity", "remark")
            if (value := getattr(flag, key)) is not None
        }}
        header = {key: value for key in ("issue_no", "issue_date")
                  if (value := getattr(flag, key)) is not None}
        edited = apply_locked_site_issue_edits(
            db, project=db.get(MaintenanceProject, plan.project_id), issue=issue,
            line_changes={line.issue_line_id: patch}, header_changes=header,
            operated_by=operated_by, reason="项目总表返还要求更正",
            legacy_context=LegacySiteIssueEditContext("v1"),
        )
        operating_fact_changed = edited.changed or operating_fact_changed

    # Preserve one P3 correction/event per issue, including caller-owned VOID.
    corrections_by_issue: dict[str, dict] = {}
    for line_id, snapshot in requirement_before.items():
        issue_id = db.get(MaintenanceSiteIssueLine, line_id).issue_id
        corrections_by_issue.setdefault(issue_id, {})[line_id] = snapshot
    for issue_id, snapshots in corrections_by_issue.items():
        apply_locked_site_issue_edits(
            db, project=db.get(MaintenanceProject, plan.project_id),
            issue=db.get(MaintenanceSiteIssue, issue_id),
            line_changes={}, header_changes=None,
            operated_by=operated_by, reason="项目总表返还要求更正",
            legacy_context=LegacySiteIssueEditContext("v1", snapshots),
        )
    if plan.inner is not None:
        inner_result = ec.apply(
            db,
            plan.inner,
            operated_by=operated_by,
            import_batch_id=import_batch_id,
            commit=False,
            workbook_state=workbook_state,
            bump_revision=False,
            track_change=True,
        )
        operating_fact_changed = (
            bool(inner_result.pop("_operating_fact_changed", False))
            or operating_fact_changed
        )
    if workbook_state is not None and operating_fact_changed:
        from app.services import maintenance_project_operations as operations

        operations.bump_locked_workbook_revision(db, state=workbook_state)
    elif changed_project_ids:
        from app.services import maintenance_project_operations as operations

        if _prelocked_workbook_states is None:
            raise WorkbookError(
                "invalid_plan", "全局备件工作簿缺少项目并发上下文"
            )
        for project_id in sorted(changed_project_ids):
            state = _prelocked_workbook_states.get(project_id)
            if state is None:
                raise WorkbookError(
                    "project_scope_denied",
                    "工作簿包含未预锁的项目备件行，请重新下载",
                )
            operations.bump_locked_workbook_revision(db, state=state)
    db.commit()
    return {"applied_by": operated_by, "import_batch_id": import_batch_id,
            "sheets": list(plan.sheets), **plan.summary}
