"""应用工作簿中的领用单改号、改址和合单意图。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services import maintenance_site_issue_merge as site_merges
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.plans import MasterV2Plan, SiteReturnFlag
from app.services.maintenance_site_issue_facts import (
    LegacySiteIssueEditContext,
    apply_locked_site_issue_edits,
)


@dataclass(frozen=True)
class SiteHeaderResult:
    changed: bool
    reprice_ids: set[str]
    new_addresses: dict[str, str | None]
    flags: list[SiteReturnFlag]


def write_site_headers(
    db: Session, plan: MasterV2Plan, *, project: MaintenanceProject,
    requested_headers: dict[str, tuple[str, date]], operated_by: str, audit_reason: str,
) -> SiteHeaderResult:
    operating_fact_changed = False
    # Apply each repeated issue header once.  Parser normalization guarantees
    # all rows of the same issue carry one chosen value, but recheck the plan so
    # a forged in-process plan cannot restore row-order-dependent behavior.
    requested_addresses: dict[str, str | None] = {}
    new_addresses: dict[str, str | None] = {}
    for flag in plan.site_flags:
        if not flag.is_void and flag.site_location_action != "keep":
            if flag.site_location_action not in {"set", "clear"} or (
                    flag.site_location_action == "set" and
                    (not flag.site_location or len(flag.site_location) > 256)):
                raise WorkbookError("invalid_site_address", "领用地址更新无效，本次未写入")
            address = flag.site_location if flag.site_location_action == "set" else None
            address_issue = db.get(MaintenanceSiteIssue, flag.issue_id) if flag.issue_id else None
            address_map = requested_addresses if address_issue else new_addresses
            address_key = address_issue.issue_id if address_issue else flag.issue_no
            if address_key in address_map and address_map[address_key] != address:
                raise WorkbookError("conflicting_issue_address", "同一领用单包含不同地址，本次未写入")
            address_map[address_key] = address
    merged_into = {}
    occupied_numbers = set(db.scalars(select(MaintenanceSiteIssue.issue_no).where(
        MaintenanceSiteIssue.project_id == plan.project_id,
    ))) | {number for number, _date in requested_headers.values()}
    for item in plan.site_issue_merges:
        source_ids = [source["issue_id"] for source in item["sources"]]
        try:
            site_merges.references.prepare_references(db, source_ids)
        except WorkbookError as exc:
            raise site_merges.conflict(item["target_issue_no"], item["rows"], exc.message) from exc
        survivor_id = item["survivor_issue_id"]
        for issue_id in source_ids:
            merged_into[issue_id] = survivor_id
            requested_addresses.pop(issue_id, None)
            if issue_id != survivor_id:
                tombstone_no = "WB-MERGED-" + uuid4().hex
                while tombstone_no in occupied_numbers:
                    tombstone_no = "WB-MERGED-" + uuid4().hex
                occupied_numbers.add(tombstone_no)
                requested_headers[issue_id] = (tombstone_no, db.get(MaintenanceSiteIssue, issue_id).issue_date)
        requested_headers[survivor_id] = (
            item["target_issue_no"], date.fromisoformat(item["final_header"]["issue_date"]),
        )
        requested_addresses[survivor_id] = item["final_header"]["site_location"]
    for issue_id in requested_addresses:
        address_issue = db.get(MaintenanceSiteIssue, issue_id)
        requested_headers.setdefault(issue_id, (address_issue.issue_no, address_issue.issue_date))
    # 强引用保留原始 ORM 头；Session identity map 为弱引用，不能在临时改号后
    # 重新加载头，否则审计与原语快照会读到数据库中的暂号。
    header_issues = {issue_id: db.get(MaintenanceSiteIssue, issue_id)
                     for issue_id in requested_headers}
    # 两阶段改名：先在数据库内腾空所有待改号，再由既有原语一次完成原号→终号。
    # Core UPDATE 不同步 identity map，原语的 before 快照与外层审计仍看到原号；
    # 不额外 bump、不记临时号审计，也不让中途的逐单 flush 撞互换/链式改名。
    renames = {
        issue_id: issue_no for issue_id, (issue_no, _date) in requested_headers.items()
        if header_issues[issue_id].issue_no != issue_no
    }
    if renames:
        occupied = set(db.scalars(select(MaintenanceSiteIssue.issue_no).where(
            MaintenanceSiteIssue.project_id == plan.project_id,
        ))) | set(renames.values())
        with db.no_autoflush:
            for issue_id in sorted(renames):
                temporary_no = "WB-TEMP-" + uuid4().hex  # 40 字符，列上限 64。
                while temporary_no in occupied:
                    temporary_no = "WB-TEMP-" + uuid4().hex
                occupied.add(temporary_no)
                db.execute(
                    MaintenanceSiteIssue.__table__.update()
                    .where(MaintenanceSiteIssue.issue_id == issue_id)
                    .values(issue_no=temporary_no)
                )
        db.flush()
    header_changed_issue_ids: set[str] = set()
    for issue_id, (issue_no, issue_date) in requested_headers.items():
        issue = header_issues[issue_id]
        if issue is None or issue.project_id != plan.project_id:
            raise WorkbookError("project_mismatch", "领用单归属已变化，请重新下载")
        header_changed = issue.issue_no != issue_no or issue.issue_date != issue_date
        address_changed = issue_id in requested_addresses and issue.site_location != requested_addresses[issue_id]
        if header_changed or address_changed:
            before_header = {
                "issue_no": issue.issue_no,
                "issue_date": issue.issue_date.isoformat(),
                "site_location": issue.site_location,
            }
            apply_locked_site_issue_edits(
                db, project=project, issue=issue, line_changes={},
                operated_by=operated_by, reason=audit_reason,
                legacy_context=LegacySiteIssueEditContext("v2"),
                header_changes={
                    "issue_no": issue_no, "issue_date": issue_date,
                    **({"site_location": requested_addresses[issue_id]} if address_changed else {}),
                },
            )
            issue.version += 1
            if header_changed:
                header_changed_issue_ids.add(issue_id)
            _write_audit(
                db,
                project_id=plan.project_id,
                entity_type="site_issue",
                entity_id=issue_id,
                action="UPDATE",
                operated_by=operated_by,
                reason=audit_reason,
                before=before_header,
                after={
                    "issue_no": issue_no,
                    "issue_date": issue_date.isoformat(),
                    "site_location": issue.site_location,
                },
            )
            operating_fact_changed = True

    if header_changed_issue_ids:
        # Session 禁用 autoflush；同文件新明细随后按新单号查头，必须先
        # 刷出本次合法改名，否则会误建同号新单并撞唯一键。
        db.flush()

    for item in plan.site_issue_merges:
        try:
            site_merges.move_lines(db, item, project_id=plan.project_id,
                                  operated_by=operated_by, reason=audit_reason)
        except WorkbookError as exc:
            raise site_merges.conflict(item["target_issue_no"], item["rows"], exc.message) from exc
        header_changed_issue_ids.add(item["survivor_issue_id"])
        operating_fact_changed = True
    # 合单后新增明细追加到最终头的最大行号后，不能复用合单前的序号。
    site_flags = []
    next_line_numbers = {}
    for flag in plan.site_flags:
        if flag.is_create and flag.issue_id in merged_into:
            owner = merged_into[flag.issue_id]
            if owner not in next_line_numbers:
                next_line_numbers[owner] = db.scalar(select(func.max(MaintenanceSiteIssueLine.line_no)).where(
                    MaintenanceSiteIssueLine.issue_id == owner,
                )) or 0
            next_line_numbers[owner] += 1
            flag = replace(flag, issue_id=owner, line_no=next_line_numbers[owner])
        site_flags.append(flag)
    return SiteHeaderResult(
        changed=operating_fact_changed, reprice_ids=header_changed_issue_ids,
        new_addresses=new_addresses, flags=site_flags,
    )
