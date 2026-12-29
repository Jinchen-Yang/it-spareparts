"""领用单头意图、行身份预检和地址变更。"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.formatting import _is_example_row
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_SHEET_SITE,
    V2_SITE_BASE_FIELDS,
)
from app.services.maintenance_master.merge import (
    _V2MergeContext,
    _resolve_part_flexible,
    _unmatched_pn_error,
    _v2_touched_fields,
)
from app.services.maintenance_master.plans import V2RowGuard
from app.services.maintenance_workbook_v2_values import (
    _cell,
    _parse_v2_row_base_token,
    _v2_date,
    _v2_decimal,
    _v2_hash_value,
    _v2_row_base_hash,
)


def _v2_site_preflight(db: Session, ws, index, merge: _V2MergeContext) -> None:
    """Collect independent input problems before parsing any writable site rows."""
    errors: list[WorkbookError] = []
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if all(v in (None, "") for v in row) or _is_example_row(row):
            continue
        is_new = _cell(row, index, "实体ID") in (None, "")
        raw_date = _cell(row, index, "领用日期")
        try:
            parsed_date = _v2_date(raw_date, row_no=row_no, label="领用", epoch=ws.parent.epoch)
            if (is_new and parsed_date is None) or (
                raw_date not in (None, "") and re.fullmatch(r"\d{4}-\d{1,2}", str(raw_date).strip())
            ):
                raise WorkbookError("invalid_date", f"第 {row_no} 行领用日期须填写完整年月日 YYYY-MM-DD（原值：{raw_date!r}）")
        except WorkbookError as exc:
            errors.append(WorkbookError(exc.code, f"{exc.message}；原值 {raw_date!r}，请核实后填写 YYYY-MM-DD"))
        try:
            quantity = _v2_decimal(_cell(row, index, "领用数量"), row_no=row_no, label="领用数量", required=is_new)
            if quantity is not None and quantity <= 0:
                raise WorkbookError("invalid_amount", f"第 {row_no} 行领用数量必须大于 0")
        except WorkbookError as exc:
            errors.append(exc)
        flag = str(_cell(row, index, "是否应返还") or "").strip()
        if flag and flag not in {"是", "否"}:
            errors.append(WorkbookError("invalid_flag", f"第 {row_no} 行是否应返还只能填 是 / 否"))
        pn = str(_cell(row, index, "PN") or "").strip()
        if is_new and not pn:
            errors.append(WorkbookError("missing_site_identity", f"第 {row_no} 行必须填写 PN"))
        elif is_new:
            _resolve_part_flexible(db, pn, row_no=row_no, sheet=V2_SHEET_SITE, merge=merge)
        no = str(_cell(row, index, "领用单号") or "").strip()
        if len(no) > 64:
            errors.append(WorkbookError("invalid_site_identity", f"第 {row_no} 行领用单号不能超过 64 字符"))
        if is_new and any(_cell(row, index, field) not in (None, "") for field in ("应返数量", "返还状态", "返还单号")):
            errors.append(WorkbookError("readonly_field_changed", f"第 {row_no} 行应返数量、返还状态与返还单号为只读字段，新增时请留空"))
        if is_new and _cell(row, index, "关联需求单号") not in (None, ""):
            errors.append(WorkbookError("readonly_field_changed", f"第 {row_no} 行关联需求单号为系统展示列；新增时请将 WBDD 填在领用单号列，系统会单独保存"))
    unmatched = _unmatched_pn_error(db, merge, full=True)
    if unmatched:
        errors.append(unmatched)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise WorkbookError("invalid_site_rows", f"06_领用返还有 {len(errors)} 项待补正，本次未写入：" + "；".join(e.message for e in errors))


@dataclass(frozen=True)
class _SiteAddressPatch:
    action: str = "keep"
    value: str | None = None


def _v2_site_address_patches(db, project_id, ws, index, merge):
    """D-26：先按单汇总地址意图，旧签名/空白不产生清空或回写。"""
    address_columns = [i for i, cell in enumerate(ws[1])
                       if cell.value in {"领用地址", "地址", "现场位置"}]
    operation_columns = [i for i, cell in enumerate(ws[1])
                         if cell.value in {"地址操作", "领用地址操作"}]
    rows = list(enumerate(ws.iter_rows(min_row=2, values_only=True), 2))
    active_baselines = {}
    rename_candidates = defaultdict(dict)
    for row_no, row in rows:
        raw_id = _cell(row, index, "实体ID")
        if not raw_id or _is_example_row(row):
            continue
        line = db.get(MaintenanceSiteIssueLine, str(raw_id))
        issue = db.get(MaintenanceSiteIssue, line.issue_id) if line else None
        if (line is None or not line.is_active or issue is None
                or issue.project_id != project_id or issue.normalized_status == "void"):
            continue
        baseline = _parse_v2_row_base_token(
            _cell(row, index, V2_BASE_COLUMN), sheet=V2_SHEET_SITE,
            entity_id=raw_id, row_no=row_no)
        if "领用地址" in baseline:
            active_baselines[issue.issue_id] = baseline
        requested_no = str(_cell(row, index, "领用单号") or "").strip()
        if requested_no and requested_no != baseline.get("领用单号", issue.issue_no):
            rename_candidates[requested_no][issue.issue_id] = issue
    renamed_away_ids = {
        issue.issue_id for name, candidates in rename_candidates.items()
        for issue in candidates.values() if name != issue.issue_no
    }
    if not address_columns and not operation_columns:
        return {}
    groups = {}
    patches = {}
    for row_no, row in rows:
        if not row or all(value in (None, "") for value in row) or _is_example_row(row):
            continue
        raw_id = str(_cell(row, index, "实体ID") or "")
        issue_no = str(_cell(row, index, "领用单号") or "").strip()
        issue = None
        baseline = {}
        blocked = False
        if raw_id:
            line = db.get(MaintenanceSiteIssueLine, raw_id)
            if line is None:
                continue  # 正式解析器报告稳定的实体错误。
            issue = db.get(MaintenanceSiteIssue, line.issue_id)
            if issue is None or issue.project_id != project_id:
                continue
            baseline = _parse_v2_row_base_token(
                _cell(row, index, V2_BASE_COLUMN), sheet=V2_SHEET_SITE,
                entity_id=raw_id, row_no=row_no)
            blocked = not line.is_active or issue.normalized_status == "void"
        elif issue_no and not re.fullmatch(r"WBDD-\d{8}-\d+", issue_no):
            candidates = rename_candidates.get(issue_no, {})
            issue = (next(iter(candidates.values())) if len(candidates) == 1 else
                     db.scalar(select(MaintenanceSiteIssue).where(
                         MaintenanceSiteIssue.project_id == project_id,
                         MaintenanceSiteIssue.issue_no == issue_no)))
            if not candidates and issue is not None and issue.issue_id in renamed_away_ids:
                issue = None
            blocked = issue is not None and issue.normalized_status == "void"
        # 空单号/WBDD 输入按现有规则逐行自动编号，不是同一个领用单头。
        new_key = (row_no if not issue_no or re.fullmatch(r"WBDD-\d{8}-\d+", issue_no)
                   else issue_no)
        key = ("issue", issue.issue_id) if issue else ("new", new_key)
        values = {str(row[column]).strip() for column in address_columns
                  if column < len(row) and row[column] not in (None, "")
                  and str(row[column]).strip()}
        ops = {str(row[column]).strip() for column in operation_columns
               if column < len(row) and row[column] not in (None, "")
               and str(row[column]).strip()}
        # 导出同行的原地址是基线，不是第二个新地址；旧签名缺此键时，
        # 非空新列仍可设置，空列依然不清空。
        if len(values) == 1 and "领用地址" in baseline and ops != {"设置"}:
            values -= {baseline["领用地址"]}
        if blocked:
            # 作废行只产生原有的作废优先回执，不参与活跃单头地址投票。
            if (values or ops) and ops != {"保留"}:
                patches[row_no] = _SiteAddressPatch("set", next(iter(values), None))
            continue
        if any(len(value) > 256 for value in values):
            raise WorkbookError("invalid_site_address",
                                f"06_领用返还第 {row_no} 行领用地址不能超过 256 字符")
        group = groups.setdefault(key, {"rows": [], "values": set(), "ops": set(),
                                        "issue": issue, "baseline": active_baselines.get(issue.issue_id, baseline) if issue else baseline,
                                        "label": issue.display_no_effective if issue else issue_no or "自动编号领用单"})
        if not values and not ops:
            continue
        group["rows"].append(row_no)
        group["values"].update(values)
        group["ops"].update(ops)
        if "领用地址" in baseline:
            group["baseline"] = baseline
    for group in groups.values():
        rows, values, ops = group["rows"], group["values"], group["ops"]
        if not rows:
            continue
        if len(values) > 1 or len(ops) > 1 or ops - {"保留", "设置", "清空"} or (ops == {"设置"} and not values):
            merge.warnings.append(
                f"06_领用返还：领用单 {group['label']} 第 {'、'.join(map(str, rows))} 行地址或地址操作冲突，保留原地址；其他合法内容继续处理")
            continue
        action = "clear" if ops == {"清空"} else "keep" if ops == {"保留"} else "set" if values else "keep"
        if action == "keep":
            continue
        value = next(iter(values)) if action == "set" else None
        issue = group["issue"]
        if issue is not None and (issue.site_location or "") == (value or ""):
            continue
        if issue is not None:
            old = issue.site_location or ""
            base = group["baseline"].get("领用地址", old)
            merge.record(sheet=V2_SHEET_SITE, row_label=group["label"],
                         entity_id=issue.issue_id, field="领用地址",
                         old=old, new=value or "", base=base,
                         conflict=old != base)
            # 即使代表行是新加明细，单头地址也必须受预检→应用并发保护。
            merge.guards.append(V2RowGuard(
                sheet=V2_SHEET_SITE, entity_id=issue.issue_id,
                row_label=group["label"],
                digest=_v2_row_base_hash({"领用地址": old}, ("领用地址",)),
                fields=("领用地址",), entity_type="site_issue"))
        # 单头只写一次；其他同行依旧走原来的未触碰/三路合并规则。
        patches[rows[0]] = _SiteAddressPatch(action, value)
    return patches


def _v2_collect_site_header_intents(db, project_id, ws, index, merge):
    """保存显式用户意图及所有签名行号，不能用合并后的值冒充用户改过单头。"""
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        raw_id = str(_cell(row, index, "实体ID") or "")
        if _is_example_row(row):
            continue
        number = str(_cell(row, index, "领用单号") or "").strip()
        if not raw_id and (not number or re.fullmatch(r"WBDD-\d{8}-\d+", number)):
            continue  # 自动编号新增行独立成单，不向既有目标投票。
        line = db.get(MaintenanceSiteIssueLine, raw_id) if raw_id else None
        issue = db.get(MaintenanceSiteIssue, line.issue_id) if line else None
        if raw_id and (issue is None or issue.project_id != project_id):
            continue
        baseline = (_parse_v2_row_base_token(_cell(row, index, V2_BASE_COLUMN),
            sheet=V2_SHEET_SITE, entity_id=raw_id, row_no=row_no) if raw_id else {})
        if issue:
            merge.site_issue_rows.setdefault(issue.issue_id, []).append(row_no)
        def add(name, value):
            merge.site_header_intents.append({"issue_id": issue.issue_id if issue else None,
                "target_issue_no": number,
                "row_no": row_no, "field": name, "value": value})
        if issue and number and number != baseline.get("领用单号", ""):
            add("issue_no", issue.issue_no if number == issue.display_no else number)
        if line and (not line.is_active or issue.normalized_status == "void"):
            continue  # D-02：被忽略的作废明细不能通过合单间接改日期/地址。
        raw_date = _cell(row, index, "领用日期")
        if raw_date not in (None, ""):
            value = _v2_date(raw_date, row_no=row_no, label="领用", epoch=ws.parent.epoch)
            if _v2_hash_value(value) != baseline.get("领用日期", ""):
                add("issue_date", value.isoformat())
        operations = {str(_cell(row, index, name) or "").strip()
                      for name in ("地址操作", "领用地址操作")} - {""}
        if "清空" in operations:
            add("site_location", None)
        if operations != {"保留"} and operations != {"清空"}:
            for name in ("领用地址", "地址", "现场位置"):
                value = str(_cell(row, index, name) or "").strip()
                if value and ("设置" in operations or value != baseline.get("领用地址", "")):
                    add("site_location", value)


def prepare_site_rows(
    db: Session, project_id: str, ws, merge: _V2MergeContext, *, has_link_snapshot: bool,
) -> tuple[dict[str, int], dict[int, _SiteAddressPatch]]:
    headers = [str(cell.value or "") for cell in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    link = "关联需求单号"
    if has_link_snapshot and headers.count(link) != 1:
        raise WorkbookError("readonly_field_changed", "06_领用返还请保留唯一的关联需求单号列")
    if V2_BASE_COLUMN not in index:
        raise WorkbookError("template_version_mismatch",
                            "06_领用返还列定义不是当前 V2.7 版本，请重新下载当前项目总表")
    _v2_site_preflight(db, ws, index, merge)
    _v2_collect_site_header_intents(db, project_id, ws, index, merge)
    address_patches = _v2_site_address_patches(db, project_id, ws, index, merge)
    return index, address_patches


def read_site_baseline(
    row, index: dict[str, int], *, row_no: int, existing_line: MaintenanceSiteIssueLine,
    address_patch: _SiteAddressPatch, has_link_snapshot: bool,
) -> dict:
    link = "关联需求单号"
    raw_id = existing_line.issue_line_id
    baseline = _parse_v2_row_base_token(
        _cell(row, index, V2_BASE_COLUMN), sheet="06_领用返还",
        entity_id=raw_id, row_no=row_no)
    # 新整本只忽略服务端对未触碰领用行的重挂。旧模板和实际编辑
    # 该领用行的回传仍需匹配当前关联，防止把旧意图应用到另一张需求单。
    current_link = existing_line.demand_order_no or ""
    if has_link_snapshot:
        if _v2_hash_value(_cell(row, index, link)) != baseline.get(link):
            raise WorkbookError("readonly_field_changed", f"第 {row_no} 行关联需求单号为只读来源，请重新下载")
        if current_link != baseline[link] and (
            address_patch.action != "keep" or _v2_touched_fields(
                row=row, index=index, base_fields=V2_SITE_BASE_FIELDS, baseline=baseline)
        ):
            raise WorkbookError("readonly_field_changed", f"第 {row_no} 行需求关联已变化，请重新下载")
    elif link in index and str(_cell(row, index, link) or "").strip() != current_link:
        raise WorkbookError("readonly_field_changed", f"第 {row_no} 行关联需求单号为只读来源，请重新下载")
    # Compare to the signed export, so legitimate server changes do not
    # invalidate an untouched read-only cell in an older workbook.
    legacy_readonly = {"应返数量": "—", "返还状态": "待确认品类", "返还单号": "—"}
    for field, legacy_value in legacy_readonly.items():
        expected = baseline.get(field, _v2_hash_value(legacy_value))
        if _v2_hash_value(_cell(row, index, field)) != expected:
            raise WorkbookError("readonly_field_changed", f"第 {row_no} 行{field}为只读统计字段，不能修改")
    return baseline
