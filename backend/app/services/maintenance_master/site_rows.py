"""领用明细行的数据投影和已作废记录提示。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.business_time import BUSINESS_TZ
from app.models.maintenance_project_operations import MaintenanceProjectOperationAudit
from app.services.maintenance_master.merge import _V2MergeContext


def _v2_site_row_values(line, issue, details=None) -> dict[str, object]:
    """06 一行的展示值（按表头名）。build/parse 共用。"""
    requirement = (details or {}).get("return_requirement")
    state = requirement["requirement_status"] if requirement else (
        "exempt" if line.no_return is True else "required" if line.no_return is False else "pending_category")
    return {
        "领用单号": issue.display_no_effective,
        "领用日期": issue.issue_date,
        "PN": line.pn,
        "SN": line.serial_number or "",
        "领用数量": line.quantity,
        "是否应返还": (
            "" if line.no_return is None else ("否" if line.no_return else "是")
        ),
        "备注": line.remark or "",
        "应返数量": (Decimal(requirement["required_quantity"]) if requirement and state != "pending_category"
                      else line.quantity if state == "required" else 0 if state == "exempt" else "—"),
        "返还状态": {"required": "应返；收货见项目返还台账", "exempt": "免返；收货记录保留",
                     "pending_category": "按规则判断（品类待确认）"}[state],
        "返还单号": "按项目/需求单汇总，不逐行分配",
        "实体ID": line.issue_line_id,
        "关联需求单号": line.demand_order_no or "",
        "领用地址": issue.site_location or "",
        "地址操作": "",
    }


def _v2_site_identity_values(line, issue, details=None) -> dict[str, object]:
    """06 一行的**身份口径**值：领用单号恒取 issue_no（hash 身份）。

    决策 0006：导出单元格展示可读号，但 replay 比对、99_元数据 base_hashes
    与删行守卫必须钉在不可变身份上——否则旧版（hash 号）导出的在途文件一上传
    就会因展示列变化被误判「服务端该行已变」。display_no 分配后永不变更，
    身份口径下新旧文件同一把尺子。
    """
    values = _v2_site_row_values(line, issue, details)
    values["领用单号"] = issue.issue_no
    return values


def _v2_site_void_audit(
    db: Session, *, project_id: str, issue, line=None,
) -> tuple[str, datetime | None]:
    """06 行/单的作废人与作废时间。

    优先取行级作废审计（工作簿删行、03 级联），再取整单作废审计（面板作废），
    都没有时退回单头 ``voided_at``（旧数据）。只为回执文案服务，不做判定。
    """
    candidates: list[tuple[str, str]] = []
    if line is not None:
        candidates.append(("site_issue_line", str(line.issue_line_id)))
    candidates.append(("site_issue", str(issue.issue_id)))
    for entity_type, entity_id in candidates:
        audit = db.scalar(
            select(MaintenanceProjectOperationAudit)
            .where(
                MaintenanceProjectOperationAudit.project_id == project_id,
                MaintenanceProjectOperationAudit.entity_type == entity_type,
                MaintenanceProjectOperationAudit.entity_id == entity_id,
                MaintenanceProjectOperationAudit.action.in_(("void", "VOID")),
            )
            .order_by(MaintenanceProjectOperationAudit.operated_at.desc())
            .limit(1)
        )
        if audit is not None:
            return audit.operated_by, audit.operated_at
    return "系统", issue.voided_at


def _v2_note_voided_site_row(
    db: Session, merge: "_V2MergeContext", *, project_id: str, row_no: int,
    issue, line=None, issue_no: str | None = None, entity_id,
) -> None:
    """D-02 作废优先：06 某行落在已作废的行/单上 → 行级回执，不进写集合。"""
    voided_by, voided_at = _v2_site_void_audit(
        db, project_id=project_id, issue=issue, line=line)
    when = (
        voided_at.astimezone(BUSINESS_TZ).strftime("%Y-%m-%d %H:%M")
        if voided_at else "此前"
    )
    # 回执面向用户：拿到的是 hash 身份号时换可读展示号（决策 0006）。
    label = issue_no
    if label is None or label == issue.issue_no:
        label = issue.display_no_effective
    merge.record_voided_row(
        sheet="06_领用返还", row_no=row_no, row_label=label,
        entity_id=entity_id, voided_by=voided_by, voided_at=voided_at,
        message=(
            f"06_领用返还第 {row_no} 行：领用单 {label} 已被 {voided_by} 于 {when} "
            "作废，修改未生效；作废行不复活，如需重新领用请换单号重录"),
    )
