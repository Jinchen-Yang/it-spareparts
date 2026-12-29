"""V2 备件、费用及实收回款工作表。"""

from __future__ import annotations

from openpyxl.comments import Comment
from sqlalchemy import select

from app.models.maintenance import MaintenanceManualCostOverride
from app.models.maintenance_project_operations import MaintenanceCollectionSnapshot
from app.services import maintenance_expense_collection_workbook as ec
from app.services.excel_text_safety import excel_safe
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import _project_expenses
from app.services.maintenance_master.formatting import (
    _v2_append_example_row,
    _v2_finalize,
    _v2_header,
)
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_EXPENSE_BASE_FIELDS,
    V2_EXPENSE_HEADERS,
    V2_PART_BASE_FIELDS,
    V2_PART_EDITABLE,
    V2_PART_HASH_COLUMNS,
    V2_PART_HEADERS,
    V2_RECEIPT_BASE_FIELDS,
    V2_RECEIPT_HEADERS,
    V2_SHEET_EXPENSE,
    V2_SHEET_RECEIPTS,
)
from app.services.maintenance_quantity_summary import project_part_actuals
from app.services.maintenance_workbook_part_actuals import (
    V2_PART_ACTUAL_COLUMNS,
    V2_PART_ACTUAL_HASH,
    V2_SHEET_PARTS,
    part_actual_values,
)
from app.services.maintenance_workbook_v2_values import (
    _v2_hash,
    _v2_row_base_hash,
    _v2_row_base_token,
)


def _v2_part_row_values(line, order, override) -> dict[str, object]:
    """03 一行的全部展示值（按表头名）。build/parse 共用，保证哈希口径一致。"""
    has_cost = line.unit_cost_ex_tax is not None
    return {
        "操作": "",
        "维保单号": order.order_no or "",
        "制单日期": order.order_date,
        "XSDD": order.linked_sales_order_no or "",
        "需求类型": order.demand_type or "",
        "仓库": order.warehouse or "",
        "销售人员": order.salesperson or "",
        "业务类型": order.business_type or "",
        "PN": line.pn_std or line.pn_raw or "",
        "描述": line.description or "",
        "需求数量": line.qty,
        "SN": line.serial_numbers or "",
        "退货数量": line.return_qty,
        "成本来源": line.cost_source or "",
        "置信度": line.confidence or "none",
        "系统未税单位成本": line.unit_cost_ex_tax,
        "系统含税单位成本": line.unit_cost_inc_tax,
        "人工未税单位成本": override.unit_cost_ex_tax if override else None,
        "人工成本原因": override.reason if override else None,
        "成本缺失类型": (
            "out_of_scope" if line.cost_source is None and not has_cost
            else ("none" if not has_cost else "")
        ),
        "可补价": "是" if line.cost_source in (None, "none") and not has_cost else "否",
        "实体ID": line.id,
        "备件主键": line.part_id,
        "只读哈希": "",  # 占位，下方按锁定列回填
        "备注": line.line_note or "",
        # D-26 / D-0051：跟需求单走的只读参考，不是项目地址或行级可写字段。
        "收货地址（只读）": excel_safe(order.receiver_address or ""),
        # 三来源口径（v1.36）：workbook_manual→工作簿；page_manual→页面人工登记
        # （新建手工需求行，不得谎报 WBDD）；其余（wbdd）→ WBDD 原口径。
        "来源": (
            "工作簿" if line.edited_source == "workbook_manual"
            else "页面人工登记" if line.edited_source == "page_manual"
            else "WBDD"
        ),
    }


def _v2_build_parts(wb, db, project_id: str, lines) -> None:
    ws = wb.create_sheet(V2_SHEET_PARTS)
    _v2_header(ws, V2_PART_HEADERS, editable=V2_PART_EDITABLE)
    for name, source in (
        ("领用数量", "已确认或更正的有效领用。"),
        ("退回数量", "已返旧件、未使用退回和未分类实收之和，与成本退货数量分开计算。"),
    ):
        ws.cell(1, V2_PART_HEADERS.index(name) + 1).comment = Comment(
            source + "仅统计已关联记录。同单同 PN 的合计只显示在首行，回传时请勿修改。", "ITSP")
    line_ids = [line.id for line, _order, _pid in lines]
    overrides = {
        item.line_id: item for item in db.scalars(select(MaintenanceManualCostOverride).where(
            MaintenanceManualCostOverride.line_id.in_(line_ids),
            MaintenanceManualCostOverride.active.is_(True),
        ))
    } if line_ids else {}
    # 同一需求单、备件可拆成多条 SN 明细。只在首行展示合计，不按 SN 猜测分摊。
    actuals = project_part_actuals(db, project_id).groups if line_ids else {}
    seen = set()
    base_hashes: dict[str, str] = {}
    for line, order, _pid in lines:
        values = _v2_part_row_values(line, order, overrides.get(line.id))
        values.update(part_actual_values(
            raw_order_id=order.raw_order_id, part_id=line.part_id, actuals=actuals, seen=seen,
        ))
        if len(str(values["收货地址（只读）"])) > 32767:
            raise WorkbookError("text_too_long", "需求单收货地址超过Excel单元格上限，请核对原件后再下载")
        digest = _v2_hash([values[name] for name in V2_PART_HASH_COLUMNS])
        values["只读哈希"] = digest
        values[V2_BASE_COLUMN] = _v2_row_base_token(
            sheet="03_备件明细", entity_id=line.id,
            values={**{name: values.get(name) for name in V2_PART_BASE_FIELDS},
                    V2_PART_ACTUAL_HASH: _v2_hash([values[name] for name in V2_PART_ACTUAL_COLUMNS]),
                    "收货地址参考哈希": _v2_hash([values["收货地址（只读）"]])})
        base_hashes[str(line.id)] = _v2_row_base_hash(values, V2_PART_BASE_FIELDS)
        ws.append([values[name] for name in V2_PART_HEADERS])
        ws.cell(ws.max_row, V2_PART_HEADERS.index("收货地址（只读）") + 1).data_type = "s"
    # 空白新增行（无实体ID）：用户填操作=CREATE 的新明细
    for _ in range(5):
        ws.append([""] * len(V2_PART_HEADERS))
    sample_line = lines[0] if lines else None
    _v2_append_example_row(ws, V2_PART_HEADERS, {
        "操作": "示例",
        "维保单号": (sample_line[1].order_no if sample_line else "（本项目已有需求单号）"),
        "PN": ((sample_line[0].pn_std or sample_line[0].pn_raw or "") if sample_line
               else "（标准PN）"),
        "描述": "新增一行备件",
        "需求数量": "2",  # 文本示例，整列求和不计入需求
        "退货数量": 0,
        "人工未税单位成本": 88.5,
        "人工成本原因": "采购价依据",
        "备注": "新增示例：操作选 CREATE，必须挂本项目已有单号",
    })
    _v2_finalize(ws, V2_PART_HEADERS,
                 editable=V2_PART_EDITABLE, operation_col=1)
    for name in ("实体ID", "备件主键", "只读哈希", V2_BASE_COLUMN):
        col = V2_PART_HEADERS.index(name) + 1
        ws.column_dimensions[ws.cell(1, col).column_letter].hidden = True
    ws.column_dimensions[ws.cell(1, V2_PART_HEADERS.index("收货地址（只读）") + 1).column_letter].width = 54
    return base_hashes


def _v2_expense_row_values(expense, project_display: str) -> dict[str, object]:
    """04 一行的展示值（按表头名）。build/parse 共用，保证基线口径一致。"""
    return {
        "操作": "",
        "费用单号": expense.bxd_no or "",
        "明细序号": expense.line_no,
        "报销日期": expense.expense_date,
        "报销人员": expense.person or "",
        "报销类别": expense.expense_type or "",
        "费用分类": expense.fee_category or "",
        "支出事由": expense.reason or "",
        "维保销售订单（归集键）": expense.linked_sales_order_no or "",
        "项目名称": project_display,
        "销售人员": "—",
        "流程状态": expense.data_status or "",
        "原始报销金额": expense.amount,
        "金额口径": expense.tax_basis or "ex",
        "未税金额": expense.amount_ex_tax,
        "含税金额（系统）": expense.amount_inc_tax,
        "备注": expense.remark or "",
        "实体ID": expense.raw_line_id,
    }


def _v2_build_expense(wb, db, project_id: str, contracts, project=None) -> dict[str, str]:
    ws = wb.create_sheet(V2_SHEET_EXPENSE)
    # 金额口径 is source provenance and cannot be edited independently.  The
    # user edits the explicit ex-tax column; apply preserves the source basis.
    _v2_header(ws, V2_EXPENSE_HEADERS, editable={1, 4, 5, 6, 7, 8, 9, 12, 15, 17})
    expenses = _project_expenses(db, project_id)
    base_hashes: dict[str, str] = {}
    project_display = (
        project.display_name if getattr(project, "display_name", None) else project_id
    )
    for expense in expenses:
        reason = expense.reason or ""
        if len(reason) > ec.EXCEL_CELL_MAX_CHARS:
            # Excel 单元格硬上限：超长导出会被静默截断/修复，未编辑回传即覆盖
            # 业务事实（与 04 独立导出同一 WorkbookError 口径）。
            raise WorkbookError(
                "cell_text_too_long",
                f"报销行 {expense.raw_line_id} 的支出事由长度 {len(reason)} "
                f"超过 Excel 单元格上限 {ec.EXCEL_CELL_MAX_CHARS}，"
                "无法生成可回传工作簿",
            )
        values = _v2_expense_row_values(expense, project_display)
        values[V2_BASE_COLUMN] = _v2_row_base_token(
            sheet="04_费用报销", entity_id=expense.raw_line_id,
            values={name: values.get(name) for name in V2_EXPENSE_BASE_FIELDS})
        base_hashes[str(expense.raw_line_id)] = _v2_row_base_hash(
            values, V2_EXPENSE_BASE_FIELDS)
        ws.append([values[name] for name in V2_EXPENSE_HEADERS])
    _v2_append_example_row(ws, V2_EXPENSE_HEADERS, {
        "操作": "示例",
        "费用单号": "BXD-20260901-0001",
        "明细序号": 1,
        "报销日期": "2026-09-01",
        "报销人员": "张三",
        "报销类别": "维保费用",
        "费用分类": "交通费",
        "支出事由": "现场交通",
        "维保销售订单（归集键）": "（填本项目XSDD合同号）",
        "原始报销金额": 226,
        "未税金额": 200,
        "备注": "手工新增示例：实体ID留空，费用单号+明细序号必填",
    })
    _v2_finalize(ws, V2_EXPENSE_HEADERS, hidden_from=18,
                 editable={1, 4, 5, 6, 7, 8, 9, 12, 15, 17}, operation_col=1)
    return base_hashes


def _v2_receipt_row_values(snapshot, contract_no: str) -> dict[str, object]:
    """05 一行的展示值（按表头名）。build/parse 共用。"""
    month = snapshot.report_month
    month_text = (
        month.isoformat()[:7] if hasattr(month, "isoformat") else str(month or "")
    )
    return {
        "合同编号": contract_no,
        "报告月份": month_text,
        "累计实收金额（含税）": snapshot.cumulative_amount,
        "状态": snapshot.status,
        "回款凭证号": snapshot.receipt_reference or "",
        "备注": snapshot.remark or "",
        "实体ID": snapshot.collection_id,
    }


def _v2_build_receipts(wb, db, project_id: str, contracts) -> dict[str, str]:
    ws = wb.create_sheet(V2_SHEET_RECEIPTS)
    _v2_header(ws, V2_RECEIPT_HEADERS)
    contract_by_id = {c.project_contract_id: c.contract_no for c in contracts}
    rows = list(db.scalars(select(MaintenanceCollectionSnapshot).where(
        MaintenanceCollectionSnapshot.project_id == project_id,
        MaintenanceCollectionSnapshot.status == "confirmed",
    ).order_by(MaintenanceCollectionSnapshot.report_month)))
    base_hashes: dict[str, str] = {}
    for row in rows:
        contract_no = contract_by_id.get(row.project_contract_id, "")
        values = _v2_receipt_row_values(row, contract_no)
        values[V2_BASE_COLUMN] = _v2_row_base_token(
            sheet="05_实收回款", entity_id=row.collection_id,
            values={name: values.get(name) for name in V2_RECEIPT_BASE_FIELDS})
        base_hashes[str(row.collection_id)] = _v2_row_base_hash(
            values, V2_RECEIPT_BASE_FIELDS)
        ws.append([values[name] for name in V2_RECEIPT_HEADERS])
    _v2_append_example_row(ws, V2_RECEIPT_HEADERS, {
        "合同编号": next(iter(contract_by_id.values()), "") or "（本项目合同号）",
        "报告月份": "2026-09",
        "累计实收金额（含税）": 50000,
        "状态": "confirmed",
        "回款凭证号": "PJ-202609-001",
        "备注": "【示例】实收=每月累计快照：同一合同同月重复上传即覆盖更新，凭证号选填",
    })
    _v2_finalize(ws, V2_RECEIPT_HEADERS, hidden_from=7)
    return base_hashes
