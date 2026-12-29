"""核定多行共用的最终单头并分配新行归属。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_issue_order_links import (
    active_identity,
    demand_candidates_by_number,
)
from app.services.maintenance_master.merge import _V2MergeContext
from app.services.maintenance_master.plans import SiteReturnFlag
from app.services.maintenance_master.site_numbers import _v2_check_site_issue_numbers


def assign_site_owners(
    db: Session, project_id: str, out: list[SiteReturnFlag], header_changes: dict,
    generated_line_ids: set[str], merge: _V2MergeContext,
) -> list[SiteReturnFlag]:
    chosen_headers: dict[str, tuple[str, date]] = {}
    for issue_id, header in header_changes.items():
        new_nos = header["new_nos"]
        new_dates = header["new_dates"]
        if len(new_nos) > 1 or len(new_dates) > 1:
            rows = sorted(merge.site_issue_rows.get(issue_id, []))
            numbers = '、'.join(sorted(new_nos)) if new_nos else header["original_no"]
            raise WorkbookError(
                "conflicting_issue_header",
                f"06_领用返还 第 {'、'.join(map(str, rows))} 行的领用单号 {numbers} 填写了不同单号或日期，请统一后重试",
                details={"rows": [{"row_no": value, "issue_id": issue_id, "issue_no": numbers} for value in rows]},
            )
        chosen_no = next(iter(new_nos), header["original_no"])
        chosen_date = next(iter(new_dates), header["original_date"])
        chosen_headers[issue_id] = (chosen_no, chosen_date)
    merged_out = [
        replace(
            flag,
            issue_no=chosen_headers[flag.issue_id][0],
            issue_date=chosen_headers[flag.issue_id][1],
        )
        if flag.issue_id in chosen_headers
        else flag
        for flag in out
    ]
    # 非自动新明细按最终单号附加到稳定单头；自动逐行建单保持独立身份。
    # A→B 后的新 B 归 A，新增 A 则建新单，不能再按数据库旧号归属。
    final_owners: dict[str, list[MaintenanceSiteIssue]] = defaultdict(list)
    for issue in db.scalars(select(MaintenanceSiteIssue).where(
        MaintenanceSiteIssue.project_id == project_id,
    )):
        final_no = chosen_headers.get(issue.issue_id, (issue.issue_no, issue.issue_date))[0]
        final_owners[final_no].append(issue)
    new_counts: dict[str, int] = {}
    line_bases: dict[str, int] = {}
    demand_candidates = demand_candidates_by_number(
        db, project_id, (flag.demand_order_no for flag in merged_out if flag.is_create),
    )
    for position, flag in enumerate(merged_out):
        if not flag.is_create:
            continue
        candidates = final_owners.get(flag.issue_no, [])
        candidates.sort(key=lambda issue: (issue.issue_no != flag.issue_no, issue.created_at, issue.issue_id))
        owner = (candidates[0].issue_id if candidates
                 and flag.issue_line_id not in generated_line_ids else None)
        if owner and owner not in line_bases:
            line_bases[owner] = db.scalar(select(func.max(MaintenanceSiteIssueLine.line_no)).where(
                MaintenanceSiteIssueLine.issue_id == owner,
            )) or 0
        base = line_bases.get(owner, 0)
        new_counts[flag.issue_no] = new_counts.get(flag.issue_no, 0) + 1
        demand_id = active_identity(demand_candidates.get(flag.demand_order_no, ()))
        if flag.demand_order_no and not demand_id:
            merge.warnings.append(
                f"06_领用返还第 {flag.row_no} 行未唯一匹配本项目有效需求单，"
                "将保留原号，请在领用明细中核对关联"
            )
        merged_out[position] = replace(
            flag, issue_id=owner, line_no=int(base) + new_counts[flag.issue_no], demand_order_id=demand_id,
        )
    _v2_check_site_issue_numbers(db, project_id, merged_out)
    return merged_out
