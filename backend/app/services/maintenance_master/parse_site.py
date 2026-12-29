"""V2 领用明细解析，兼容旧表、自动编号和已有行三路合并。"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.formatting import _is_example_row
from app.services.maintenance_master.layout import (
    V2_SHEET_SITE,
    V2_SITE_ADDRESS_GUARD_FIELDS,
    V2_SITE_BASE_FIELDS,
)
from app.services.maintenance_master.merge import (
    _V2MergeContext,
    _resolve_part_flexible,
    _v2_merge_row,
    _v2_touched_fields,
)
from app.services.maintenance_master.plans import SiteReturnFlag
from app.services.maintenance_master.site_intents import (
    _SiteAddressPatch,
    prepare_site_rows,
    read_site_baseline,
)
from app.services.maintenance_master.site_numbers import _v2_auto_site_no, _v2_auto_site_prefix
from app.services.maintenance_master.site_owners import assign_site_owners
from app.services.maintenance_master.site_replay import SiteReplayConflicts
from app.services.maintenance_master.site_rows import (
    _v2_note_voided_site_row,
    _v2_site_identity_values,
    _v2_site_row_values,
)
from app.services.maintenance_master.values import _exact_part_for_pn
from app.services.maintenance_workbook_v2_values import _cell, _v2_date, _v2_decimal


def _v2_parse_site(
    db: Session, project_id: str, ws, merge: _V2MergeContext, *, export_id: str = "",
    has_link_snapshot: bool = False,
) -> tuple[list[SiteReturnFlag], set[str]]:
    index, address_patches = prepare_site_rows(
        db, project_id, ws, merge, has_link_snapshot=has_link_snapshot,
    )
    auto_scope_used = bool(export_id and db.scalar(select(MaintenanceSiteIssue.issue_id).where(
        MaintenanceSiteIssue.project_id == project_id,
        MaintenanceSiteIssue.issue_no.startswith(_v2_auto_site_prefix(project_id, export_id)),
    ).limit(1)))
    occurrences: dict[str, int] = defaultdict(int)
    out: list[SiteReturnFlag] = []
    present_ids: set[str] = set()
    manual_ids: dict[str, int] = {}
    # One issue header is repeated on every line in Excel.  Track changes
    # relative to the stored header so changing a single row propagates once;
    # two different new values fail closed instead of "last row wins".
    header_changes: dict[str, dict[str, object]] = {}
    new_issue_dates: dict[str, date] = {}
    generated_line_ids: set[str] = set()
    replay = SiteReplayConflicts()
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not row or all(value in (None, "") for value in row):
            continue
        if _is_example_row(row):
            continue
        raw_id = _cell(row, index, "实体ID")
        address_patch = address_patches.get(row_no, _SiteAddressPatch())
        if raw_id not in (None, ""):
            present_ids.add(str(raw_id))
        issue_no = str(_cell(row, index, "领用单号") or "").strip() or None
        issue_date = (_v2_date(_cell(row, index, "领用日期"), row_no=row_no, label="领用", epoch=ws.parent.epoch)
                      if _cell(row, index, "领用日期") not in (None, "") else None)
        pn = str(_cell(row, index, "PN") or "").strip() or None
        serial_number = str(_cell(row, index, "SN") or "").strip() or None
        quantity = (_v2_decimal(_cell(row, index, "领用数量"), row_no=row_no, label="领用数量")
                    if _cell(row, index, "领用数量") not in (None, "") else None)
        flag = str(_cell(row, index, "是否应返还") or "").strip()
        if flag and flag not in {"是", "否"}:
            raise WorkbookError("invalid_flag", f"第 {row_no} 行是否应返还只能填 是 / 否")
        is_create = raw_id in (None, "")
        issue_id = None
        line_no = None
        part_id = None
        if is_create:
            generated = False
            legacy_replay = False
            if issue_date is None or not pn or quantity is None:
                raise WorkbookError(
                    "missing_site_identity",
                    f"06_领用返还第 {row_no} 行手工新增必须填写日期、PN 和数量",
                )
            if quantity <= 0:
                raise WorkbookError("invalid_amount", f"第 {row_no} 行领用数量必须大于 0")
            part = _resolve_part_flexible(
                db, pn, row_no=row_no, sheet="06_领用返还", merge=merge)
            if part is None:
                continue
            part_id = part.id
            raw_pn = pn
            pn = part.pn_std
            demand_no = None
            if not issue_no or re.fullmatch(r"WBDD-\d{8}-\d+", issue_no):
                # A previously imported legacy WBDD row must not be duplicated
                # under a new generated identity when an old file is replayed.
                legacy_identity = "|".join([project_id, issue_no or "", pn, serial_number or ""])
                legacy_id = f"manual-site:{hashlib.sha1(legacy_identity.encode('utf-8')).hexdigest()}"
                legacy = db.get(MaintenanceSiteIssueLine, legacy_id) if issue_no else None
                legacy_replay = legacy is not None
                if legacy is None:
                    if not export_id:
                        raise WorkbookError("missing_export_id", "自动编号需要原始项目总表的导出标识，请重新下载")
                    demand_no = issue_no
                    issue_no = _v2_auto_site_no(project_id, export_id, raw_pn, issue_date,
                                              serial_number, demand_no, quantity, flag,
                                              str(_cell(row, index, "备注") or "").strip(), occurrences)
                    generated = True
                    merge.warnings.append(f"06_领用返还第 {row_no} 行已自动登记领用，单号由系统在导入时分配，导入后可在总表/面板查看"
                                          + (f"，原需求单号 {demand_no}" if demand_no else ""))
            identity = "|".join([project_id, issue_no, pn, serial_number or ""])
            raw_id = f"manual-site:{hashlib.sha1(identity.encode('utf-8')).hexdigest()}"
            if generated:
                generated_line_ids.add(raw_id)
            # 同文件内重复的手工行（同单号/PN/SN）会推导出相同确定性主键，
            # apply 期双 INSERT 撞主键变 500（本地 E2E 实测）。解析期拒绝。
            prior_row = manual_ids.get(raw_id)
            if prior_row is not None:
                raise WorkbookError(
                    "duplicate_site_row",
                    f"06_领用返还第 {row_no} 行与第 {prior_row} 行重复"
                    "（同领用单号/PN/SN）；请核实是否重复，不同次领用请分别编号或将单号留空自动编号")
            manual_ids[raw_id] = row_no
            existing_line = db.get(MaintenanceSiteIssueLine, raw_id)
            if generated and existing_line is None and auto_scope_used:
                raise WorkbookError("stale_site_replay", f"第 {row_no} 行所在原文件已导入过；请重新下载总表后新增或修改，避免重复登记")
            if existing_line is not None:
                existing_issue = db.get(MaintenanceSiteIssue, existing_line.issue_id)
                if existing_issue is None or existing_issue.project_id != project_id:
                    raise WorkbookError(
                        "project_mismatch", f"第 {row_no} 行领用事实不属于本项目")
                if (not existing_line.is_active
                        or existing_issue.normalized_status == "void"):
                    # 同单号/PN/SN 的确定性主键落在已作废的行/单上：D-02 作废
                    # 优先，不复活也不整本拒绝（此前会走到实体范围校验，整本
                    # site_line_not_in_project，同一身份从此永远录不回来）。
                    _v2_note_voided_site_row(
                        db, merge, project_id=project_id, row_no=row_no,
                        issue=existing_issue, line=existing_line,
                        issue_no=issue_no, entity_id=raw_id,
                    )
                    continue
                if generated or legacy_replay:
                    replay_values = {
                        "领用单号": issue_no, "领用日期": issue_date, "PN": pn,
                        "SN": serial_number or "", "领用数量": quantity,
                        "是否应返还": flag, "备注": str(_cell(row, index, "备注") or "").strip(),
                    }
                    if replay.conflicts_with(
                        existing_line, existing_issue, replay_values, row_no=row_no,
                        generated=generated, demand_no=demand_no, address_patch=address_patch,
                    ):
                        # This row cannot become an update/create or a missing-row void.
                        # Validation will fail after inspecting the remaining site rows.
                        continue
                    present_ids.add(str(raw_id))
                    continue
                is_create = False
                issue_id = existing_line.issue_id
                line_no = existing_line.line_no
                part_id = existing_line.part_id
            else:
                void_header = db.scalar(
                    select(MaintenanceSiteIssue).where(
                        MaintenanceSiteIssue.project_id == project_id,
                        MaintenanceSiteIssue.issue_no == issue_no,
                        MaintenanceSiteIssue.normalized_status == "void",
                    ).limit(1)
                )
                if void_header is not None:
                    # 单头已作废的单号下新增 SN：apply 会把活行挂到 void 单头
                    # （导出/面板可见、成本不计、不能再作废）。作废优先，换单号重录。
                    _v2_note_voided_site_row(
                        db, merge, project_id=project_id, row_no=row_no,
                        issue=void_header, issue_no=issue_no, entity_id=raw_id,
                    )
                    continue
                # 单头归属与明细序号在收齐最终改号意图后统一分配。
                previous_date = new_issue_dates.setdefault(issue_no, issue_date)
                if previous_date != issue_date:
                    conflicting_rows = sorted({row_no} | {
                        flag.row_no for flag in out
                        if flag.is_create and flag.issue_no == issue_no and flag.row_no is not None
                    })
                    raise WorkbookError(
                        "conflicting_issue_header",
                        f"06_领用返还 第 {'、'.join(map(str, conflicting_rows))} 行的领用单号 {issue_no} 填了不同日期，请统一后重试",
                        details={"rows": [{"row_no": value, "issue_no": issue_no} for value in conflicting_rows]},
                    )
        else:
            demand_no = None
            raw_id = str(raw_id)
            existing_line = db.get(MaintenanceSiteIssueLine, raw_id)
            if existing_line is None:
                raise WorkbookError("line_not_found", f"第 {row_no} 行领用事实已不存在，请重新下载")
            issue = db.get(MaintenanceSiteIssue, existing_line.issue_id)
            if issue is None or issue.project_id != project_id:
                raise WorkbookError("project_mismatch", f"第 {row_no} 行领用事实不属于本项目")
            if issue_no is not None and issue_no == issue.display_no:
                # 导出单号列展示的是可读展示号：不是用户改号，回写 hash 身份（决策 0006）。
                issue_no = issue.issue_no
            issue_id = existing_line.issue_id
            line_no = existing_line.line_no
            baseline = read_site_baseline(
                row, index, row_no=row_no, existing_line=existing_line,
                address_patch=address_patch, has_link_snapshot=has_link_snapshot,
            )
            if flag == "否" and existing_line.no_return is not True:
                from app.services.maintenance_return_receipts import receipt_summary
                received = receipt_summary(db, project_id=project_id)["project_total_qty"]
                if received is None or Decimal(received) > 0:
                    merge.warnings.append(f"第 {row_no} 行改为免返；项目已有收货记录，实际返还数量和历史均保留")
            if not existing_line.is_active or issue.normalized_status == "void":
                # 旧文件里的行在下载之后被作废（面板整单作废 / 别人删行）。
                # 未触碰 = 无事发生；触碰了 = D-02 作废优先，行级回执，
                # 不再让 _expected_site_ids 把整本打成 site_line_not_in_project。
                if _v2_touched_fields(
                        row=row, index=index, base_fields=V2_SITE_BASE_FIELDS,
                        baseline=baseline) or address_patch.action != "keep":
                    _v2_note_voided_site_row(
                        db, merge, project_id=project_id, row_no=row_no,
                        issue=issue, line=existing_line, entity_id=raw_id,
                    )
                continue
            server_values = _v2_site_row_values(existing_line, issue)
            merged_row = _v2_merge_row(
                    sheet="06_领用返还", row_label=(
                        str(server_values.get("领用单号") or raw_id)),
                    entity_id=raw_id,
                    row=row, index=index, base_fields=V2_SITE_BASE_FIELDS,
                    server_values=server_values, baseline=baseline, ctx=merge)
            if merged_row is None and address_patch.action == "keep":
                continue
            if merged_row is None:
                # 地址是单头独立补丁；同行其他字段必须取服务端现值，
                # 避免旧文件仅改地址时回退别人已改的数量/备注。
                merged = list(row)
                for name in V2_SITE_BASE_FIELDS:
                    column = index.get(name)
                    if column is not None and column < len(merged):
                        merged[column] = server_values.get(name)
                merged_row = tuple(merged)
            # 未触碰的基线字段已换成服务端现值。下游 SiteReturnFlag 用的是**合并之前**
            # 解析出来的局部量，不重解析就会拿导出时的旧值静默盖掉他人改动
            # （D-02，2026-09-08 审查 P1；cd3abfe 03e8b8f 与 #321 同机修复，此处合并）。
            #
            # 注意重解析必须落在这里：上面的「作废优先」分支（D-02 / #319）要拿**用户
            # 原始行**判「碰没碰」，喂 rebase 行会让「未触碰」永远成立、行级作废回执失效；
            # 那段先 continue，走不到这里。手工新增分支（raw_id 空）没有基线可 rebase，
            # 同样不受影响。_v2_date 带 workbook epoch：WPS/Excel 拷贝可能丢日期样式
            # 只留序列值（#321）。
            row = merged_row
            issue_no = str(_cell(row, index, "领用单号") or "").strip() or None
            if issue_no is not None and issue_no == issue.display_no:
                # rebase 会把服务端现值（可读展示号）写进未触碰的单号列——
                # 展示口径不是改号，同样回写身份号。
                issue_no = issue.issue_no
            issue_date = _v2_date(_cell(row, index, "领用日期"), row_no=row_no,
                                  label="领用", epoch=ws.parent.epoch)
            pn = str(_cell(row, index, "PN") or "").strip() or None
            serial_number = str(_cell(row, index, "SN") or "").strip() or None
            quantity = _v2_decimal(_cell(row, index, "领用数量"), row_no=row_no,
                                   label="领用数量")
            flag = str(_cell(row, index, "是否应返还") or "").strip()
            merge.guard(sheet=V2_SHEET_SITE, entity_id=raw_id,
                        row_label=str(server_values.get("领用单号") or raw_id),
                        values=_v2_site_identity_values(existing_line, issue),
                        fields=(V2_SITE_ADDRESS_GUARD_FIELDS
                            if address_patch.action != "keep" else V2_SITE_BASE_FIELDS))
            if pn is not None and pn != existing_line.pn:
                part = _exact_part_for_pn(db, pn)
                if part is None:
                    raise WorkbookError(
                        "part_not_found",
                        f"06_领用返还第 {row_no} 行 PN {pn!r} 未匹配备件主数据",
                    )
                part_id = part.id
                pn = part.pn_std
            else:
                part_id = existing_line.part_id
                pn = existing_line.pn
        if issue_id is not None:
            existing_issue = db.get(MaintenanceSiteIssue, issue_id)
            if existing_issue is None or existing_issue.project_id != project_id:
                raise WorkbookError(
                    "project_mismatch", f"第 {row_no} 行领用事实不属于本项目"
                )
            requested_no = issue_no or existing_issue.issue_no
            requested_date = issue_date or existing_issue.issue_date
            header = header_changes.setdefault(
                issue_id,
                {
                    "original_no": existing_issue.issue_no,
                    "original_date": existing_issue.issue_date,
                    "new_nos": set(),
                    "new_dates": set(),
                },
            )
            if requested_no != header["original_no"]:
                header["new_nos"].add(requested_no)
            if requested_date != header["original_date"]:
                header["new_dates"].add(requested_date)
        out.append(SiteReturnFlag(
            issue_line_id=str(raw_id), is_create=is_create,
            row_no=row_no,
            issue_id=issue_id, line_no=line_no, part_id=part_id,
            no_return=(flag == "否") if flag else None,
            issue_no=issue_no,
            issue_date=issue_date,
            demand_order_no=demand_no,
            pn=pn,
            serial_number=serial_number,
            quantity=quantity,
            remark=str(_cell(row, index, "备注") or "").strip() or None,
            site_location_action=address_patch.action,
            site_location=address_patch.value,
        ))
    replay.raise_if_conflicts()
    present_ids |= {f.issue_line_id for f in out if not f.is_create}
    merged_out = assign_site_owners(db, project_id, out, header_changes, generated_line_ids, merge)
    return merged_out, present_ids
