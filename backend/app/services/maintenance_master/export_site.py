"""V2 领用单工作表及兼容版字段签发。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_master.formatting import (
    _v2_append_example_row,
    _v2_finalize,
    _v2_header,
)
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_SHEET_SITE,
    V2_SITE_BASE_FIELDS,
)
from app.services.maintenance_master.site_rows import (
    _v2_site_identity_values,
    _v2_site_row_values,
)
from app.services.maintenance_workbook_part_actuals import V2_SHEET_PARTS
from app.services.maintenance_workbook_v2_values import _v2_row_base_hash, _v2_row_base_token


def build_site_sheet(
    wb, db: Session, project_id: str, *, headers: list[str], guard_fields: tuple[str, ...],
) -> dict[str, str]:
    ws = wb.create_sheet(V2_SHEET_SITE)
    editable = {1, 2, 3, 4, 5, 6, 7, 14, 15}
    _v2_header(ws, headers, editable=editable)
    # D-01：作废不进导出。行看 is_active，单看单头状态——面板整单作废之前
    # （d2d819b 以前）只置单头 void 不动明细，那些行也不能漏进 06 表。
    rows = db.execute(select(MaintenanceSiteIssueLine, MaintenanceSiteIssue).join(
        MaintenanceSiteIssue, MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id
    ).where(MaintenanceSiteIssue.project_id == project_id,
            MaintenanceSiteIssue.normalized_status != "void",
            MaintenanceSiteIssueLine.is_active.is_(True)
    ).order_by(MaintenanceSiteIssue.issue_date, MaintenanceSiteIssueLine.line_no)).all()
    from app.services.maintenance_site_return_requirements import line_details
    details = line_details(db, [line for line, _ in rows], project=db.get(MaintenanceProject, project_id))
    base_hashes: dict[str, str] = {}
    signed_fields = (*guard_fields, "应返数量", "返还状态", "返还单号")
    if V2_SHEET_PARTS in wb.sheetnames:
        # 仅整本含 03 时，允许在 06 关联更正后回传无关明细。独立 06 沿用原约束。
        signed_fields += ("关联需求单号",)
    for line, issue in rows:
        values = _v2_site_row_values(line, issue, details.get(line.issue_line_id))
        values[V2_BASE_COLUMN] = _v2_row_base_token(
            sheet="06_领用返还", entity_id=line.issue_line_id,
            values={name: values.get(name) for name in signed_fields})
        base_hashes[str(line.issue_line_id)] = _v2_row_base_hash(
            _v2_site_identity_values(line, issue, details.get(line.issue_line_id)),
            V2_SITE_BASE_FIELDS)
        ws.append([values[name] for name in headers])
        # 用户输入的地址永远作为文本导出，避免以 = 开头的地点被当公式。
        if "领用地址" in headers:
            ws.cell(ws.max_row, headers.index("领用地址") + 1).data_type = "s"
    _v2_append_example_row(ws, headers, {
        "领用单号": "",
        "领用日期": "2026-09-01",
        "PN": (rows[0][0].pn if rows else "（标准PN）"),
        "SN": "SN-001",
        "领用数量": 1,
        "是否应返还": "是",
        "备注": "【示例】真正的新领用：实体ID和领用单号留空自动编号，完整日期/PN/数量必填；已有相同 WBDD+PN+SN 请保留实体ID在原行修改，不要追加空实体ID副本",
    })
    _v2_finalize(ws, headers, hidden_from=11,
                 editable=editable, operation_col=(15 if len(headers) >= 15 else None),
                 operation_choices=("保留", "设置", "清空"))
    ws.column_dimensions["M"].hidden = False
    ws.column_dimensions["M"].width = 26
    for column, width in (("N", 42), ("O", 16)):
        ws.column_dimensions[column].hidden = False
        ws.column_dimensions[column].width = width
    return base_hashes
