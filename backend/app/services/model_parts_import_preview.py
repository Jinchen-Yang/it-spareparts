"""将单份机型原始清单送入既有的逐行匹配预览，保持原号与源表核对结论。"""

import csv
import io
import re
import unicodedata
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.services.import_safety import UploadSafetyError, validate_xlsx_zip

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 1000
MAX_COLS = 128
PN_HEADERS = {"pn", "备件pn", "料号", "备件料号", "原文编号"}


def _header(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _text(cell, pn_column):
    value = cell.value
    if value is None:
        return ""
    if cell.data_type in {"e", "f"}:
        raise ValueError(f"{cell.coordinate} 请将公式或错误值改为确定的单元格值")
    if not pn_column or isinstance(value, str):
        return str(value)
    if type(value) is int and 0 <= value < 10**15:
        if cell.number_format == "General" or cell.number_format == "@":
            return str(value)
        if re.fullmatch(r"0{1,128}", cell.number_format):
            return str(value).zfill(len(cell.number_format))
    raise ValueError(f"{cell.coordinate} 的 PN 请用文本保存，以保留原号和前导零")


def _parse(data):
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 32 * 1024 * 1024:
            raise ValueError("工作簿解压后超过 32 MB，请仅上传机型清单")
    book = load_workbook(
        io.BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        matches = []
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            sheet.reset_dimensions()
            for number, cells in enumerate(sheet.iter_rows(max_row=10), 1):
                if any(c.value is not None for c in cells[MAX_COLS:]):
                    raise ValueError(
                        f"{sheet.title} 的清单超过 {MAX_COLS} 列，请仅保留导入列和核对结果"
                    )
                names = [_header(c.value) for c in cells]
                columns = [i for i, name in enumerate(names) if name in PN_HEADERS]
                if columns:
                    # 适用明细含规范 PN 与原文编号时，优先使用单值的规范 PN。
                    prefer = next(
                        (i for i in columns if names[i] != "原文编号"), columns[0]
                    )
                    matches.append((sheet, number, prefer))
                    break
        if len(matches) != 1:
            if matches:
                raise ValueError(
                    "有多个包含 PN 的页签，请将本次导入的清单单独保存后预览"
                )
            raise ValueError("前十行没有找到 PN 或料号表头，请使用带表头的清单")
        sheet, header_row, pn_index = matches[0]
        output = io.StringIO()
        writer = csv.writer(output, delimiter="\t", lineterminator="\n")
        count = 0
        for number, cells in enumerate(
            sheet.iter_rows(min_row=header_row, max_col=MAX_COLS), header_row
        ):
            if number - header_row > 10000:
                raise ValueError("清单含过多空行，请删除多余空行后重试")
            if not any(c.value is not None for c in cells):
                continue
            row = [_text(cell, i == pn_index) for i, cell in enumerate(cells)]
            while row and row[-1] == "":
                row.pop()
            if number != header_row:
                count += 1
                if count > MAX_ROWS:
                    raise ValueError("每批最多导入 1000 条，请拆分后预览")
            chosen = row.pop(pn_index) if pn_index < len(row) else ""
            writer.writerow([chosen, *row])
        if not count:
            raise ValueError("清单只有表头，没有可预览的数据")
        return output.getvalue()
    finally:
        book.close()


def workbook_preview(data: bytes) -> str:
    try:
        validate_xlsx_zip(data, max_bytes=MAX_BYTES)
        return _parse(data)
    except UploadSafetyError as exc:
        raise ValueError(str(exc)) from exc
    except (
        BadZipFile,
        InvalidFileException,
        KeyError,
        IndexError,
        SyntaxError,
        OSError,
    ) as exc:
        raise ValueError("无法读取 Excel 工作簿，请重新另存为 .xlsx 后上传") from exc
