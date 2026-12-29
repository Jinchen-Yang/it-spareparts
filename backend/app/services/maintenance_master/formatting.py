"""V2 单元格样式、只读列、下拉项和示例行。"""

from __future__ import annotations

from copy import copy

from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from app.services.maintenance_master.layout import V2_EDITABLE, V2_HEADER


def wrap_cell(cell) -> None:
    """修改副本，避免影响共享原有对齐样式的其他单元格。"""
    alignment = copy(cell.alignment)
    alignment.wrap_text = True
    alignment.vertical = "top"
    cell.alignment = alignment


def _v2_finalize(ws, headers: list[str], *, hidden_from: int | None = None,
                 editable: set[int] | None = None,
                 operation_col: int | None = None,
                 operation_choices: tuple[str, ...] = ("UPDATE", "VOID", "CREATE")) -> None:
    """收尾样式：黄底=可编辑（表头+数据区整列），操作列做成下拉只能选不能乱填。"""
    editable = editable or set()
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{ws.cell(ws.max_row or 1, len(headers)).coordinate}"
    for index, header in enumerate(headers, 1):
        cell = ws.cell(1, index)
        if index in editable:
            cell.fill = V2_EDITABLE
            cell.font = Font(bold=True, color="4F3B00")
        else:
            cell.fill = V2_HEADER
            cell.font = Font(bold=True, color="FFFFFF")
        width = min(60, max(12, len(str(header)) * 2 + 2))
        ws.column_dimensions[cell.column_letter].width = width
    if hidden_from is not None:
        for index in range(hidden_from, len(headers) + 1):
            ws.column_dimensions[ws.cell(1, index).column_letter].hidden = True
    # 数据区可编辑列整列黄底（含空白新增行，向下多刷 20 行备用）
    if editable:
        last_row = (ws.max_row or 1) + 20
        for index in editable:
            letter = ws.cell(1, index).column_letter
            for r in range(2, last_row + 1):
                ws[f"{letter}{r}"].fill = V2_EDITABLE
    # 操作列：Excel 数据验证下拉（允许留空），杜绝自由输入拼错
    if operation_col is not None:
        dv = DataValidation(
            type="list",
            formula1='"' + ",".join(operation_choices) + '"',
            allow_blank=True,
            showDropDown=False,  # False=显示下拉箭头（openpyxl 语义反转）
        )
        dv.error = "操作列只能从下拉选择：{}".format("/".join(operation_choices))
        dv.errorTitle = "操作列取值无效"
        ws.add_data_validation(dv)
        letter = ws.cell(1, operation_col).column_letter
        dv.add(f"{letter}2:{letter}{(ws.max_row or 1) + 20}")
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            wrap_cell(cell)
        ws.row_dimensions[row[0].row].height = min(72, max(18, 18 + 12 * sum("\n" in str(c.value or "") for c in row)))


def _v2_header(ws, headers: list[str], editable: set[int] = set()) -> None:
    ws.append(headers)
    for idx in range(1, len(headers) + 1):
        cell = ws.cell(1, idx)
        cell.fill = V2_EDITABLE if idx in editable else V2_HEADER
        cell.font = Font(bold=True, color="FFFFFF" if idx not in editable else "4F3B00")


_EXAMPLE_FONT = Font(color="999999", italic=True)
_EXAMPLE_FILL = PatternFill("solid", fgColor="F5F5F5")


def _v2_append_example_row(ws, headers: list[str], values: dict[str, object]) -> None:
    """每个数据 sheet 底部一行灰色「示例」：告诉用户怎么填，上传时系统忽略。

    标记约定：操作列填「示例」（02/03/04）；无操作列的 sheet（05/06）在备注列
    填「【示例】…」。解析侧 _is_example_row 统一识别跳过。
    """
    row = [values.get(name, "") for name in headers]
    ws.append(row)
    r = ws.max_row
    for c in range(1, len(headers) + 1):
        cell = ws.cell(r, c)
        cell.font = _EXAMPLE_FONT
        cell.fill = _EXAMPLE_FILL


def _is_example_row(row) -> bool:
    """上传侧识别示例行：任一单元格为「示例」或以「【示例】」开头。"""
    for value in row or ():
        text = str(value or "").strip()
        if text == "示例" or text.startswith("【示例】"):
            return True
    return False
