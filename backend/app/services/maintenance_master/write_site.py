"""领用明细写入、返还事件和成本重算。"""

from __future__ import annotations

from datetime import date
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_issue_order_links import (
    active_identity,
    demand_candidates_by_number,
)
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.plans import MasterV2Plan
from app.services.maintenance_master.site_numbers import (
    _v2_allocate_site_display_no,
    _v2_auto_site_prefix,
)
from app.services.maintenance_master.write_site_headers import write_site_headers
from app.services.maintenance_site_issue_facts import (
    LegacySiteIssueEditContext,
    apply_locked_site_issue_edits,
)


def _apply_v2_site_issues(
    db: Session,
    plan: MasterV2Plan,
    *,
    project: MaintenanceProject,
    requested_headers: dict[str, tuple[str, date]],
    revision_drift: bool,
    operated_by: str,
    import_batch_id: str,
    audit_reason: str,
) -> bool:
    """按已复核的 06 单头意图和合单计划写入领用事实、返还事件与成本。"""
    headers = write_site_headers(
        db, plan, project=project, requested_headers=requested_headers,
        operated_by=operated_by, audit_reason=audit_reason,
    )
    site_flags = headers.flags
    operating_fact_changed = headers.changed

    # Recheck generated scopes under the apply locks. A second validation of
    # an edited original file must not add a second copy after the first wins.
    auto_prefix = _v2_auto_site_prefix(plan.project_id, plan.export_id)
    if any(f.is_create and (f.issue_no or "").startswith(auto_prefix) for f in site_flags):
        if db.scalar(select(MaintenanceSiteIssue.issue_id).where(
            MaintenanceSiteIssue.project_id == plan.project_id,
            MaintenanceSiteIssue.issue_no.startswith(auto_prefix),
        ).limit(1)):
            raise WorkbookError("stale_site_replay", "原文件已完成自动编号领用导入，请重新下载总表后编辑")
    pricing_entries: dict[str, tuple[date, MaintenanceSiteIssueLine]] = {}
    from app.services import maintenance_site_return_requirements as requirements
    requirement_before = {
        flag.issue_line_id: requirements.snapshot(line)
        for flag in site_flags
        if (line := db.get(MaintenanceSiteIssueLine, flag.issue_line_id)) is not None
    }
    # 06 允许先录未匹配单号。仅唯一有效需求单可写入稳定身份，歧义留待人工选择。
    demand_candidates = demand_candidates_by_number(
        db, plan.project_id, (flag.demand_order_no for flag in site_flags if flag.is_create),
    )
    created_issues: dict[str, MaintenanceSiteIssue] = {}
    for flag in site_flags:
        line = db.get(MaintenanceSiteIssueLine, flag.issue_line_id)
        # 2026-08-23：缺行=作废——领用行软作废，退出成本与返还义务计算；
        # 一张单全部行都作废时，单据状态同步置 void（与系统内作废同观感）
        if flag.is_void:
            if line is not None and line.is_active:
                line.is_active = False
                db.flush()
                issue_doc = db.get(MaintenanceSiteIssue, line.issue_id)
                if issue_doc is not None:
                    remaining = db.scalar(
                        select(func.count()).select_from(MaintenanceSiteIssueLine).where(
                            MaintenanceSiteIssueLine.issue_id == issue_doc.issue_id,
                            MaintenanceSiteIssueLine.is_active.is_(True)))
                    if not remaining:
                        issue_doc.normalized_status = "void"
                        issue_doc.version += 1
                        db.flush()
                _write_audit(db, project_id=plan.project_id,
                             entity_type="site_issue_line", entity_id=line.issue_line_id,
                             action="VOID", operated_by=operated_by, reason=audit_reason,
                             after={"issue_no": (db.get(MaintenanceSiteIssue, line.issue_id).issue_no
                                                 if db.get(MaintenanceSiteIssue, line.issue_id) else None)})
                operating_fact_changed = True
            continue
        if flag.is_create and line is not None:
            # validate→apply 窗口内同身份行被建出/作废：手工新增行的单头没有行锁，
            # 不能拿 validate 时的判断当真。作废优先，整本零写入让用户重传。
            raise WorkbookError(
                "row_voided",
                f"领用单 {flag.issue_no} 的同单号/PN/SN 行在校验后已存在或已作废，"
                "本次上传未写入任何数据；请重新下载后再传",
            )
        if line is None and flag.is_create:
            # 附加明细已在 parse 明确绑定、锁内复核，不能被并发出现的同号头接走。
            issue = (db.get(MaintenanceSiteIssue, flag.issue_id) if flag.issue_id
                     else created_issues.get(flag.issue_no))
            if issue is not None and issue.normalized_status == "void":
                # 解析期已按 D-02 把落在 void 单头下的新增行挡下；这里只剩
                # validate→apply 窗口内被面板作废的单头。活行不得挂到 void 单头。
                raise WorkbookError(
                    "row_voided",
                    f"领用单 {flag.issue_no} 在校验后已被作废，本次上传未写入任何"
                    "数据；作废行不复活，如需重新领用请换单号重录",
                )
            if issue is None:
                issue = MaintenanceSiteIssue(
                    issue_id=str(uuid4()),
                    project_id=plan.project_id,
                    issue_no=flag.issue_no,
                    # LY-AUTO 自动单首次落库时分配可读展示号；用户单号不带展示号。
                    # replay 永远命中上方 issue 查询，不会二次分配（决策 0006）。
                    display_no=(
                        _v2_allocate_site_display_no(db, flag.issue_date)
                        if flag.issue_no.startswith("LY-AUTO-") else None
                    ),
                    issue_date=flag.issue_date,
                    site_location=headers.new_addresses.get(flag.issue_no),
                    raw_status="已确认",
                    status_mapping_state="mapped",
                    normalized_status="confirmed",
                    status_mapping_version="workbook-manual-v1",
                    source="workbook",
                    import_batch_id=import_batch_id,
                    created_by=operated_by,
                    version=1,
                )
                db.add(issue)
                db.flush()
                created_issues[flag.issue_no] = issue
            demand_id = active_identity(demand_candidates.get(flag.demand_order_no, ()))
            # 预览和应用两次解析期间如有需求单改号，旧号可能已被新单复用。
            # 一旦导出基线发生漂移，只保存原始参考号，交页面人工核对。
            if revision_drift:
                demand_id = None
            elif demand_id != flag.demand_order_id:
                raise WorkbookError("stale_site_replay", "校验后关联需求单已变化，请重新核对后上传")
            line = MaintenanceSiteIssueLine(
                issue_line_id=flag.issue_line_id,
                issue_id=issue.issue_id,
                line_no=flag.line_no,
                part_id=flag.part_id,
                pn=flag.pn,
                quantity=flag.quantity,
                serial_number=flag.serial_number,
                demand_order_no=flag.demand_order_no,
                source_order_id=demand_id,
                demand_link_pending=bool(flag.demand_order_no and not demand_id),
                remark=flag.remark,
                no_return=flag.no_return,
                is_active=True,
                algorithm_version="workbook-manual-v1",
            )
            db.add(line)
            pricing_entries[line.issue_line_id] = (issue.issue_date, line)
            operating_fact_changed = True
            continue
        if line is None:
            raise WorkbookError("line_not_found", f"领用行 {flag.issue_line_id} 已不存在，请重新下载")
        patch = {"no_return": flag.no_return}
        if flag.pn is not None and (
            flag.pn != line.pn
            or (flag.part_id is not None and flag.part_id != line.part_id)
        ):
            if flag.part_id is None:
                raise WorkbookError(
                    "part_not_found", "PN 已变化但未解析到备件主数据"
                )
            patch.update(pn=flag.pn, part_id=flag.part_id)
        patch.update({key: value for key in ("serial_number", "quantity", "remark")
                      if (value := getattr(flag, key)) is not None})
        issue_for_price = db.get(MaintenanceSiteIssue, line.issue_id)
        edited = apply_locked_site_issue_edits(
            db, project=project, issue=issue_for_price,
            line_changes={line.issue_line_id: patch}, header_changes=None,
            operated_by=operated_by, reason=audit_reason,
            legacy_context=LegacySiteIssueEditContext("v2"),
        )
        if edited.pricing_line_ids:
            pricing_entries[line.issue_line_id] = (issue_for_price.issue_date, line)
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
            operated_by=operated_by, reason=audit_reason,
            legacy_context=LegacySiteIssueEditContext("v2", snapshots),
        )
    if headers.reprice_ids:
        for issue, line in db.execute(
            select(MaintenanceSiteIssue, MaintenanceSiteIssueLine)
            .join(
                MaintenanceSiteIssueLine,
                MaintenanceSiteIssueLine.issue_id == MaintenanceSiteIssue.issue_id,
            )
            .where(
                MaintenanceSiteIssue.issue_id.in_(
                    sorted(headers.reprice_ids)
                ),
                MaintenanceSiteIssueLine.is_active.is_(True),
            )
            .order_by(
                MaintenanceSiteIssue.issue_id,
                MaintenanceSiteIssueLine.line_no,
            )
        ):
            pricing_entries[line.issue_line_id] = (issue.issue_date, line)
    if pricing_entries:
        from app.services import maintenance_consumption_cost as _consumption_cost
        _consumption_cost.resolve_lines(db, lines=list(pricing_entries.values()))
    return operating_fact_changed
