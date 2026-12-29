"""模板回填和报表导出。所有结果使用独立编号和元数据，保留原始上传件。"""

from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image

from app.services.agent_file_cells import _cell_str, _col_index, _require_xlsx
from app.services.agent_file_store import (
    FileError,
    _check_id,
    _data_path,
    _load_meta,
    _new_file,
    _save_meta,
)

_MAX_WRITE_CELLS = 3000


def _grayscale_u16(source: Image.Image) -> Image.Image:
    """将 I/F 灰度图裁剪到 PNG 的无符号 16 位范围，小数向零截断。"""
    if source.mode == "I":
        return source.convert("I;16")

    import numpy as np

    # 整图只分配最终的 16 位输出，浮点临时数组限制在一个分块内。
    pixels = np.empty((source.height, source.width), dtype="<u2")
    tile = 1024
    for top in range(0, source.height, tile):
        bottom = min(top + tile, source.height)
        for left in range(0, source.width, tile):
            right = min(left + tile, source.width)
            with source.crop((left, top, right, bottom)) as block:
                # fmax 让 NaN 和负无穷归零；正无穷和超大浮点数在转整数前封顶。
                values = np.fmax(np.asarray(block), 0)
            np.minimum(values, 65535, out=values)
            pixels[top:bottom, left:right] = values
    return Image.fromarray(pixels)


def write_excel(base_file_id: str | None, sheet: str | None,
                cells: list[dict], output_name: str | None,
                operated_by: str | None) -> dict:
    """按模型指令写单元格，产出新文件（不动原件）。用于**回填客户模板**（保留原格式）。"""
    if not cells:
        raise FileError("cells 不能为空")
    if len(cells) > _MAX_WRITE_CELLS:
        raise FileError(f"单次最多写 {_MAX_WRITE_CELLS} 个单元格")

    base_name = ""
    if base_file_id:
        base = _check_id(base_file_id)
        bmeta = _load_meta(base)
        _require_xlsx(base, bmeta)
        wb = load_workbook(_data_path(base, "xlsx"))  # 保留原格式/公式
        base_name = bmeta.get("filename", "")
    else:
        wb = Workbook()

    ws = (wb[sheet] if sheet in wb.sheetnames else wb.create_sheet(sheet)) if sheet else wb.worksheets[0]

    written = 0
    for c in cells:
        try:
            row, col = int(c["row"]), _col_index(c["col"])
        except (KeyError, TypeError, ValueError) as exc:
            raise FileError(f"cells 项格式错: {c!r}（需 row/col/value）") from exc
        if row < 1 or row > 1_048_576:
            raise FileError(f"行号超界: {row}")
        ws.cell(row=row, column=col, value=c.get("value"))
        written += 1

    name = output_name or (f"回填_{base_name}" if base_name else "结果.xlsx")
    file_id, meta = _new_file({"base_file_id": base_file_id}, operated_by, name)
    # Pillow 13 不再支持 I 模式直接存 PNG，整数/浮点灰度图先裁剪为 16 位。
    for worksheet in wb.worksheets:
        for image in worksheet._images:
            if image.format in {"gif", "jpeg", "png"}:
                continue
            with Image.open(BytesIO(image.ref.getvalue())) as source:
                if source.mode not in {"I", "F"}:
                    continue
                converted = BytesIO()
                with _grayscale_u16(source) as grayscale:
                    grayscale.save(converted, format="PNG")
            converted.seek(0)
            image.ref = converted
            image.format = "png"
    wb.save(_data_path(file_id, "xlsx"))
    wb.close()
    _save_meta(file_id, meta)
    return {"file_id": file_id, "filename": meta["filename"], "cells_written": written,
            "download_url": f"/api/agent/files/{file_id}"}


_HEADER_FILL = PatternFill("solid", fgColor="4F46E5")
_HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
_TITLE_FONT = Font(bold=True, size=14, color="111827")
_ZEBRA_FILL = PatternFill("solid", fgColor="F5F6FF")
_WARN_FILL = PatternFill("solid", fgColor="FFF3E0")    # 需确认=橙
_BAD_FILL = PatternFill("solid", fgColor="FDECEA")     # 未找到=红
_THIN = Side(style="thin", color="E5E7EB")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_WARN_KW = ("需确认", "待确认", "确认")
_BAD_KW = ("未找到", "无库存", "不存在", "未匹配")


def write_report(title: str | None, headers: list[str], rows: list[list],
                 output_name: str | None, operated_by: str | None,
                 money_cols: list[int] | None = None) -> dict:
    """生成**美化报表**（BOM/报价单等）：表头配色、边框、自适应列宽、金额格式、
    冻结表头、斑马纹、状态行条件配色。headers=列名；rows=与列对齐的二维数组；
    money_cols=金额列的 0-based 下标（数字格式+右对齐）。"""
    if not headers:
        raise FileError("headers 不能为空")
    if len(rows) > 5000:
        raise FileError("报表最多 5000 行")
    money = set(money_cols or [])
    ncol = len(headers)

    wb = Workbook()
    ws = wb.worksheets[0]
    ws.title = "报表"
    r0 = 1
    if title:
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
        tc = ws.cell(row=1, column=1, value=title)
        tc.font = _TITLE_FONT
        tc.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[1].height = 26
        r0 = 2

    # 表头
    for j, h in enumerate(headers, start=1):
        c = ws.cell(row=r0, column=j, value=str(h))
        c.fill, c.font, c.border = _HEADER_FILL, _HEADER_FONT, _BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[r0].height = 22

    widths = [len(str(h)) for h in headers]
    for i, row in enumerate(rows):
        rr = r0 + 1 + i
        rowtext = " ".join(str(v) for v in row if v is not None)
        hit_bad = any(k in rowtext for k in _BAD_KW)
        hit_warn = not hit_bad and any(k in rowtext for k in _WARN_KW)
        base_fill = _BAD_FILL if hit_bad else _WARN_FILL if hit_warn else (_ZEBRA_FILL if i % 2 else None)
        for j in range(ncol):
            val = row[j] if j < len(row) else None
            c = ws.cell(row=rr, column=j + 1, value=val)
            c.border = _BORDER
            if base_fill:
                c.fill = base_fill
            if j in money and isinstance(val, (int, float)):
                c.number_format = '#,##0.00'
                c.alignment = Alignment(horizontal="right")
            else:
                c.alignment = Alignment(vertical="center", wrap_text=isinstance(val, str) and len(str(val)) > 20)
            widths[j] = max(widths[j], min(len(_cell_str(val)), 50))

    for j, w in enumerate(widths, start=1):
        # 中文偏宽：粗略 ×1.6 + 余量；上限防超宽
        ws.column_dimensions[get_column_letter(j)].width = min(max(w * 1.6 + 2, 8), 60)
    ws.freeze_panes = ws.cell(row=r0 + 1, column=1)

    name = output_name or (title or "报表")
    file_id, meta = _new_file({"report": True}, operated_by, name)
    wb.save(_data_path(file_id, "xlsx"))
    wb.close()
    _save_meta(file_id, meta)
    return {"file_id": file_id, "filename": meta["filename"], "rows_written": len(rows),
            "download_url": f"/api/agent/files/{file_id}"}
