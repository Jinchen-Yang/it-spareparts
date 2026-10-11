"""业务方回收台账的固定模板；每个明细行代表一件，不推断缺失字段。"""

import io
import math
import re
import warnings
from datetime import date, datetime
from pathlib import PurePosixPath
from threading import Lock
from time import monotonic
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
from zoneinfo import ZoneInfo

from defusedxml.ElementTree import iterparse
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from pydantic import ValidationError

from app.inventory_schemas import (
    MAX_FILE_BYTES,
    MAX_IMPORT_ROWS,
    ImportParseResult,
    NormalizedImportRow,
    SkippedImportRow,
)
from app.services.import_adapter import InvalidImportFile

SHEET_NAME = "备件明细"
HEADERS = (
    "提货日期",
    "批次名称",
    "类别",
    "PN",
    "描述",
    "好/坏",
    "SN",
    "实物PN",
    "第一次\n处理方式",
    "检测人",
    "检测结果",
    "第二次\n处理方式",
)
MAX_ZIP_MEMBERS = 256
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_XML_ELEMENTS = 1_000_000
MAX_CELLS = 120_000
MAX_SHEET_ROWS = 10_000
MAX_SHEET_COLUMNS = 64
MAX_TEXT_LENGTH = 20_000
PARSE_SECONDS = 10
SHANGHAI = ZoneInfo("Asia/Shanghai")
CELL_REFERENCE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
PARSE_LOCK = Lock()
XML_RELATIONSHIPS = {
    "worksheet",
    "chartsheet",
    "officeDocument",
    "sharedStrings",
    "styles",
    "theme",
    "externalLink",
}


def _invalid(message: str = "Excel 文件损坏或结构不受支持，请使用回收台账模板") -> None:
    raise InvalidImportFile(message)


def _check_deadline(deadline: float) -> None:
    if monotonic() > deadline:
        _invalid("Excel 文件解析超时，请精简文件后重试")


def _coordinate(reference: str) -> tuple[int, int]:
    match = CELL_REFERENCE.fullmatch(reference)
    if match is None:
        _invalid()
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - ord("A") + 1
    row = int(match[2])
    if column > MAX_SHEET_COLUMNS or row > MAX_SHEET_ROWS:
        _invalid("Excel 工作表超出支持范围（最多 10000 行、64 列）")
    return row, column


def _preflight(content: bytes, deadline: float) -> dict[str, list[str]]:
    """先限制 ZIP/XML 规模和稀疏坐标，再允许 openpyxl 创建对象。"""
    merged: dict[str, list[str]] = {}
    elements = cells = expanded_bytes = 0
    with ZipFile(io.BytesIO(content)) as archive:
        members = archive.infolist()
        if len(members) > MAX_ZIP_MEMBERS:
            _invalid("Excel 文件内部成员过多，请精简文件")
        names = [member.filename for member in members]
        if len(set(names)) != len(names):
            _invalid()
        if "xl/workbook.xml" not in names or "[Content_Types].xml" not in names:
            _invalid("仅支持 .xlsx 格式的回收台账")
        if sum(member.file_size for member in members) > MAX_UNCOMPRESSED_BYTES:
            _invalid("Excel 解压后内容过大，请精简文件")
        for member in members:
            _check_deadline(deadline)
            path = PurePosixPath(member.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in member.filename
                or member.flag_bits & 1
                or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or member.file_size > MAX_MEMBER_BYTES
            ):
                _invalid("Excel 文件内部结构或大小不受支持")
            # 实际读出的字节也限额；压缩成员不落盘，不解析外部资源。
            with archive.open(member) as stream:
                payload = stream.read(MAX_MEMBER_BYTES + 1)
            expanded_bytes += len(payload)
            if len(payload) > MAX_MEMBER_BYTES or expanded_bytes > MAX_UNCOMPRESSED_BYTES:
                _invalid("Excel 解压后内容过大，请精简文件")
            if not member.filename.lower().endswith((".xml", ".rels")):
                continue
            row_number = previous_row = previous_column = depth = string_length = 0
            string_depth: int | None = None
            parents: list[str] = []
            root_tag = ""
            for event, element in iterparse(
                io.BytesIO(payload),
                events=("start", "end"),
                forbid_dtd=True,
                forbid_entities=True,
                forbid_external=True,
            ):
                tag = element.tag.rsplit("}", 1)[-1]
                if event == "start":
                    depth += 1
                    elements += 1
                    parent = parents[-1] if parents else ""
                    parents.append(tag)
                    if depth == 1:
                        root_tag = tag
                    if tag == "Relationship" and (
                        element.get("Type", "").rsplit("/", 1)[-1] in XML_RELATIONSHIPS
                        and element.get("TargetMode") != "External"
                        and not element.get("Target", "").lower().endswith(".xml")
                    ):
                        _invalid("Excel XML 关联目标格式不受支持")
                    content_type = element.get("ContentType", "").lower()
                    if (
                        tag in ("Override", "Default")
                        and content_type.startswith("application/")
                        and content_type.endswith(("+xml", "/xml"))
                    ):
                        target = element.get("PartName") or "part." + element.get("Extension", "")
                        if not target.lower().endswith((".xml", ".rels")):
                            _invalid("Excel XML 内容类型与文件名不匹配")
                    if elements % 256 == 0:
                        _check_deadline(deadline)
                    if depth > 64 or elements > MAX_XML_ELEMENTS:
                        _invalid("Excel XML 结构过大或过于复杂，请精简文件")
                    if tag in ("si", "is"):
                        string_depth, string_length = depth, 0
                    # openpyxl 按关系读取任意路径，并会消费错误根标签下的行；逐元素校验。
                    if tag == "row":
                        if root_tag != "worksheet" or parent != "sheetData":
                            _invalid("Excel 行结构无效")
                        raw_number = element.get("r", "")
                        if not raw_number.isascii() or not raw_number.isdecimal():
                            _invalid()
                        row_number = int(raw_number)
                        if not previous_row < row_number <= MAX_SHEET_ROWS:
                            _invalid("Excel 工作表行号重复、乱序或超过 10000 行")
                        previous_row, previous_column = row_number, 0
                    elif root_tag == "worksheet" and tag == "c":
                        if parent != "row":
                            _invalid("Excel 单元格结构无效")
                        cells += 1
                        current_row, column = _coordinate(element.get("r", ""))
                        if current_row != row_number or column <= previous_column:
                            _invalid("Excel 单元格坐标重复或乱序")
                        previous_column = column
                        if cells > MAX_CELLS:
                            _invalid("Excel 单元格过多，请清除多余格式后重试")
                    elif root_tag == "worksheet" and tag == "mergeCell":
                        reference = element.get("ref", "")
                        for endpoint in reference.split(":"):
                            _coordinate(endpoint)
                        merged.setdefault(member.filename, []).append(reference)
                else:
                    for value in (element.text, element.tail):
                        if value and len(value) > MAX_TEXT_LENGTH:
                            _invalid("Excel 单元格文本过长")
                    if string_depth is not None and tag == "t":
                        string_length += len(element.text or "")
                        if string_length > MAX_TEXT_LENGTH:
                            _invalid("Excel 单元格文本过长")
                    if depth == string_depth:
                        string_depth = None
                    element.clear()
                    depth -= 1
                    parents.pop()
    return merged


def _field_error(row: int, field: str, message: str) -> None:
    _invalid(f"{SHEET_NAME}第 {row} 行：{field}{message}")


def _blank(cell) -> bool:
    return cell.value is None or isinstance(cell.value, str) and not cell.value.strip()


def _text(cell, row: int, field: str, maximum: int = 256, identifier: bool = False) -> str:
    if cell.data_type in ("f", "e"):
        _field_error(row, field, "不能使用公式或错误值")
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, str):
        result = value.strip()
    elif identifier:
        # Excel 数值超过 15 位已有精度丢失风险；不把浮点数猜回原始编号。
        if type(value) is not int or not 0 <= value <= 999_999_999_999_999:
            _field_error(row, field, "须为文本或不超过 15 位的非负整数")
        number_format = cell.number_format
        if number_format == "General":
            result = str(value)
        elif re.fullmatch(r"0{1,256}", number_format):
            result = str(value).zfill(len(number_format))
        else:
            _field_error(row, field, "的数字格式不受支持，请改为文本")
    elif type(value) is int or type(value) is float and math.isfinite(value):
        result = str(value)
    else:
        _field_error(row, field, "须为文本")
    if len(result) > maximum:
        _field_error(row, field, f"不能超过 {maximum} 个字符")
    return result


def _occurred_at(cell, row: int) -> datetime | None:
    if _blank(cell):
        return None
    if cell.data_type in ("f", "e"):
        _field_error(row, "提货日期", "不能使用公式或错误值")
    value = cell.value
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, datetime.min.time())
    elif isinstance(value, str):
        result = None
        for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
            try:
                result = datetime.strptime(value.strip(), pattern)
                break
            except ValueError:
                pass
        if result is None:
            _field_error(row, "提货日期", "格式无效，请使用 Excel 日期或年月日")
    else:
        _field_error(row, "提货日期", "格式无效，请使用 Excel 日期或年月日")
    return result.replace(tzinfo=SHANGHAI) if result.tzinfo is None else result.astimezone(SHANGHAI)


def _header(value) -> str:
    return re.sub(r"\s+", "", value) if isinstance(value, str) else ""


class ProjectLedgerImportAdapter:
    version = "project-ledger-v3"
    configured = True
    message = (
        "已支持回收台账 .xlsx 的“备件明细”工作表；按实物PN优先、PN列回退及好件/坏件逐行入库。"
        "缺 PN 或好/坏的行会跳过，并在预览中列出行号和原因。"
        "台账汇总不计入，含维保订单号的表暂不支持。"
    )

    def parse(self, content: bytes, filename: str) -> ImportParseResult:
        # Python 3.12 的 warning filters 是全局状态；串行持有上下文，避免并发恢复错过滤器。
        if not PARSE_LOCK.acquire(timeout=max(PARSE_SECONDS, 0)):
            _invalid("Excel 解析繁忙，请稍后重试")
        try:
            with warnings.catch_warnings():
                # openpyxl 日期/格式警告可能携带原始单元格值，必须在发往 stderr 前拦截。
                warnings.filterwarnings("error", category=UserWarning, module=r"openpyxl(\.|$)")
                return self._parse(content, filename)
        finally:
            PARSE_LOCK.release()

    def _parse(self, content: bytes, filename: str) -> ImportParseResult:
        if PurePosixPath(filename).suffix.lower() != ".xlsx":
            _invalid("仅支持 .xlsx 格式的回收台账")
        if not content or len(content) > MAX_FILE_BYTES:
            _invalid("导入文件不能为空且不能超过 10 MiB")
        deadline = monotonic() + PARSE_SECONDS
        workbook = None
        try:
            merged = _preflight(content, deadline)
            workbook = load_workbook(
                io.BytesIO(content),
                read_only=True,
                data_only=False,
                keep_links=False,
            )
            _check_deadline(deadline)
            # 在全部表头检查明确排除项；其他工作表永不贡献库存。
            for worksheet in workbook.worksheets:
                worksheet.reset_dimensions()
                header = next(worksheet.iter_rows(min_row=1, max_row=1, max_col=64), ())
                if any("维保订单号" in _header(cell.value) for cell in header):
                    _invalid("含维保订单号的表暂不支持，请使用回收台账的备件明细")
            if SHEET_NAME not in workbook.sheetnames:
                _invalid("未找到备件明细工作表，请使用回收台账模板")
            worksheet = workbook[SHEET_NAME]
            for reference in merged.get(worksheet._worksheet_path.lstrip("/"), []):
                min_column, _, _, _ = range_boundaries(reference)
                if min_column <= 8:
                    _invalid("备件明细的导入字段不能含合并单元格，请展开后重试")
            iterator = worksheet.iter_rows(max_col=MAX_SHEET_COLUMNS)
            header = next(iterator, ())
            if tuple(_header(cell.value) for cell in header[:12]) != tuple(
                _header(value) for value in HEADERS
            ) or any(not _blank(cell) for cell in header[12:]):
                _invalid("备件明细第 1 行表头不匹配，请使用回收台账模板")
            rows = []
            skipped_rows = []
            for row_number, cells in enumerate(iterator, start=2):
                _check_deadline(deadline)
                # 处理/检测/尾部无名备注不映射，但有内容的行不能被当成空白行。
                if all(_blank(cell) for cell in cells):
                    continue
                if len(rows) + len(skipped_rows) >= MAX_IMPORT_ROWS:
                    _invalid("非空实物明细不能超过 5000 行（含跳过行）")
                missing_pn, missing_grade = (
                    (_blank(cells[3]) and _blank(cells[7])),
                    _blank(cells[5]),
                )
                if missing_pn or missing_grade:
                    reason = (
                        "missing_pn_and_grade"
                        if missing_pn and missing_grade
                        else "missing_pn"
                        if missing_pn
                        else "missing_grade"
                    )
                    skipped_rows.append(SkippedImportRow(row_number=row_number, reason_code=reason))
                    # 缺失行不入库，其他附记不再消费；全文件 ZIP/XML 和警告保护仍照常执行。
                    continue
                ordered_pn = _text(cells[3], row_number, "PN", identifier=True)
                received_pn = _text(cells[7], row_number, "实物PN", identifier=True)
                grade = _text(cells[5], row_number, "好/坏")
                if grade not in ("好件", "坏件"):
                    _field_error(row_number, "好/坏", "只能填写好件或坏件")
                try:
                    rows.append(
                        NormalizedImportRow(
                            row_number=row_number,
                            pn=received_pn or ordered_pn,
                            ordered_pn=ordered_pn,
                            received_pn=received_pn,
                            grade={"好件": "good", "坏件": "bad"}[grade],
                            sn=_text(cells[6], row_number, "SN", identifier=True) or None,
                            physical_pn=received_pn,
                            source_batch=_text(cells[1], row_number, "批次名称"),
                            source_category=_text(cells[2], row_number, "类别"),
                            description=_text(cells[4], row_number, "描述", MAX_TEXT_LENGTH),
                            occurred_at=_occurred_at(cells[0], row_number),
                        )
                    )
                except ValidationError:
                    _field_error(row_number, "导入字段", "格式无效，请检查后重试")
            if not rows and not skipped_rows:
                _invalid("备件明细没有有效实物行")
            return ImportParseResult(rows=rows, skipped_rows=skipped_rows)
        except InvalidImportFile:
            raise
        except Exception:
            # 第三方解析异常可能含 XML/单元格原文；不将其交给 API 或日志。
            raise InvalidImportFile("Excel 文件损坏或结构不受支持，请使用回收台账模板") from None
        finally:
            if workbook is not None:
                workbook.close()
