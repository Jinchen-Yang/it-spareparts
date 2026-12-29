"""在线预览、结构化行读取与多格式文本提取。调用方先核对文件归属。"""

import re
from pathlib import Path

from openpyxl import load_workbook

from app.services.agent_file_cells import _cell_str, _require_xlsx
from app.services.agent_file_store import (
    _IMG_EXT,
    _TEXT_EXT,
    FileError,
    _check_id,
    _data_path,
    _load_meta,
)

_PREVIEW_ROWS = 8
_PREVIEW_COLS = 12
_MAX_READ_ROWS = 200
_DOC_CHAR_CAP = 60_000          # read_document 文本上限，防超长文件撑爆上下文


def inspect_file(file_id: str) -> dict:
    """看 Excel 结构：sheet 列表 + 每 sheet 前几行原样预览。"""
    fid = _check_id(file_id)
    meta = _load_meta(fid)
    _require_xlsx(fid, meta)
    wb = load_workbook(_data_path(fid, "xlsx"), read_only=True, data_only=True)
    sheets = []
    for ws in wb.worksheets[:5]:
        preview = [[_cell_str(c.value) for c in row]
                   for row in ws.iter_rows(min_row=1, max_row=_PREVIEW_ROWS,
                                           max_col=min(ws.max_column or 1, _PREVIEW_COLS))]
        sheets.append({"name": ws.title, "n_rows": ws.max_row or 0,
                       "n_cols": ws.max_column or 0, "preview_rows_1_to_n": preview})
    wb.close()
    return {"file_id": fid, "filename": meta.get("filename"), "sheets": sheets,
            "note": "preview 为前几行原样数据(1-based 行号)；更多行用 read_file_rows"}


def read_rows(file_id: str, sheet: str | None, start_row: int, max_rows: int) -> dict:
    """分页读取 Excel 行（1-based）。"""
    fid = _check_id(file_id)
    meta = _load_meta(fid)
    _require_xlsx(fid, meta)
    wb = load_workbook(_data_path(fid, "xlsx"), read_only=True, data_only=True)
    try:
        ws = wb[sheet] if sheet else wb.worksheets[0]
    except KeyError:
        names = [w.title for w in wb.worksheets]
        wb.close()
        raise FileError(f"sheet 不存在: {sheet!r}，可选: {names}")
    start = max(int(start_row or 1), 1)
    n = min(int(max_rows or 50), _MAX_READ_ROWS)
    rows = [[_cell_str(c.value) for c in row]
            for row in ws.iter_rows(min_row=start, max_row=start + n - 1,
                                    max_col=min(ws.max_column or 1, 30))]
    total = ws.max_row or 0
    wb.close()
    return {"file_id": fid, "sheet": ws.title, "start_row": start,
            "rows": rows, "total_rows": total}


def preview(file_id: str, max_rows: int = 200) -> dict:
    """文件预览（前端在线预览用）：xlsx 返回各 sheet 行数据（截断 max_rows×30列）；
    图片返回 kind=image（前端走下载端点取图）；其余 kind=other（仅可下载）。
    归属校验由 API 层做（与 download 同一把关），本函数只读内容。"""
    fid = _check_id(file_id)
    meta = _load_meta(fid)
    ext = meta.get("ext", "")
    filename = meta.get("filename", f"{fid}.{ext}")
    if ext != "xlsx":
        kind = "image" if ext in _IMG_EXT else "other"
        return {"file_id": fid, "filename": filename, "kind": kind, "ext": ext}
    # 坏/半损 xlsx 可能通过上传校验(只读维度)却在逐格迭代时抛 ParseError/BadZipFile(非 FileError)，
    # 不裹会让预览端点裸冒 500 → 统一转 FileError，端点据此返干净 404（与 save_upload 一致）
    try:
        wb = load_workbook(_data_path(fid, "xlsx"), read_only=True, data_only=True)
        sheets = []
        for ws in wb.worksheets[:10]:
            total = ws.max_row or 0
            rows = [[_cell_str(c.value) for c in row]
                    for row in ws.iter_rows(min_row=1, max_row=min(total, max_rows),
                                            max_col=min(ws.max_column or 1, 30))]
            sheets.append({"name": ws.title, "rows": rows,
                           "total_rows": total, "truncated": total > max_rows})
        wb.close()
    except FileError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise FileError(f"无法解析 xlsx（可能损坏，请重新另存）: {type(exc).__name__}") from exc
    return {"file_id": fid, "filename": filename, "kind": "table", "ext": ext, "sheets": sheets}


def _read_docx(path: Path) -> str:
    from docx import Document
    doc = Document(str(path))
    parts: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for ti, table in enumerate(doc.tables):
        parts.append(f"[表格{ti + 1}]")
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _read_pdf(path: Path) -> tuple[str, bool]:
    """返回 (文本, 是否疑似扫描件)。文字层为空/极少 → 扫描件，转视觉。"""
    import pdfplumber
    parts: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for pi, page in enumerate(pdf.pages[:30]):
            txt = page.extract_text() or ""
            parts.append(f"[第{pi + 1}页]\n{txt}" if txt.strip() else f"[第{pi + 1}页](无文字层)")
            for table in page.extract_tables() or []:
                for row in table:
                    cells = [(c or "").strip() for c in row]
                    if any(cells):
                        parts.append(" | ".join(cells))
    text = "\n".join(parts)
    scanned = len(re.sub(r"\s", "", text.replace("无文字层", ""))) < 20
    return text, scanned


def _read_image_or_scanned(path: Path, hint: str) -> str:
    """图片/扫描件 → Qwen-VL 识别（无 key 优雅降级）。"""
    from app.agent import provider
    try:
        return provider.vision_extract([path], hint)
    except provider.VisionNotConfigured:
        return ("【未配置视觉模型】该文件是图片/扫描件，需配置 VISION_API_KEY（通义 Qwen-VL）"
                "后才能识别。文字版 Word/Excel/PDF/txt 不受影响。")


def read_document(file_id: str) -> dict:
    """通用读取：把任意支持格式抽成文本喂给模型（拆件/解析由模型完成）。"""
    fid = _check_id(file_id)
    meta = _load_meta(fid)
    ext = meta.get("ext", "")
    vision_used = False
    if ext in _TEXT_EXT:
        text = _data_path(fid, ext).read_bytes().decode("utf-8", errors="replace")
    elif ext == "xlsx":
        wb = load_workbook(_data_path(fid, "xlsx"), read_only=True, data_only=True)
        chunks = []
        for ws in wb.worksheets:
            chunks.append(f"[工作表 {ws.title}]")
            for row in ws.iter_rows(max_row=min(ws.max_row or 0, 300), max_col=min(ws.max_column or 1, 30)):
                cells = [_cell_str(c.value) for c in row]
                if any(cells):
                    chunks.append(" | ".join(cells))
        wb.close()
        text = "\n".join(chunks)
    elif ext == "docx":
        text = _read_docx(_data_path(fid, "docx"))
    elif ext == "pdf":
        text, scanned = _read_pdf(_data_path(fid, "pdf"))
        if scanned:
            vision_used = True
            text = _read_image_or_scanned(_data_path(fid, "pdf"),
                                          "这是一份扫描件，请逐字识别其中的全部文本、表格、型号与参数。")
    elif ext in _IMG_EXT:
        vision_used = True
        text = _read_image_or_scanned(
            _data_path(fid, ext),
            "请识别图片中的全部文字、表格、设备型号、品牌与参数配置，按原结构输出。")
    else:
        raise FileError(f"不支持读取 .{ext}")

    truncated = len(text) > _DOC_CHAR_CAP
    return {"file_id": fid, "filename": meta.get("filename"), "ext": ext,
            "vision_used": vision_used, "truncated": truncated,
            "content": text[:_DOC_CHAR_CAP]}
