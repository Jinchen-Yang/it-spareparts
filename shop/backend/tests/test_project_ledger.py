"""内存生成脱敏台账，覆盖固定模板、每行一件和不可信 Excel 边界。"""

import io
import re
import warnings
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from app.services import project_ledger
from app.services.import_adapter import InvalidImportFile
from app.services.project_ledger import HEADERS, ProjectLedgerImportAdapter


def workbook_bytes(rows=None, configure=None):
    book = Workbook()
    sheet = book.active
    sheet.title = "备件明细"
    sheet.append(HEADERS)
    for row in rows if rows is not None else [detail()]:
        sheet.append(row)
    if configure:
        configure(book, sheet)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def detail(pn="DEMO-PN", grade="好件", sn=None, received_pn=""):
    return [
        datetime(2026, 10, 11, 9, 30),
        "测试批次",
        "测试类别",
        pn,
        "测试描述",
        grade,
        sn,
        received_pn,
        None,
        None,
        None,
        None,
    ]


def rewrite_xml(content, transform, member="xl/worksheets/sheet1.xml"):
    result = io.BytesIO()
    with ZipFile(io.BytesIO(content)) as source, ZipFile(result, "w", ZIP_DEFLATED) as target:
        for item in source.infolist():
            payload = source.read(item)
            if item.filename == member:
                payload = transform(payload)
            target.writestr(item, payload)
    return result.getvalue()


def parse(content, filename="脱敏台账.xlsx"):
    return parse_result(content, filename).rows


def parse_result(content, filename="脱敏台账.xlsx"):
    return ProjectLedgerImportAdapter().parse(content, filename)


def test_rows_preserve_duplicate_and_blank_sn_and_ignore_summary_and_processing():
    def configure(book, sheet):
        summary = book.create_sheet("台账汇总")
        summary.append(HEADERS)
        summary.append(detail(pn="SUMMARY-IGNORED"))
        sheet["I2"] = "=1+1"
        sheet["J2"] = "测试人员"
        sheet["M2"] = "无名备注不映射"
        sheet.row_dimensions[3].hidden = True

    rows = parse(
        workbook_bytes(
            [
                detail(" demo‑pn ", sn=" SN-A "),
                detail(sn="SN-A"),
                [],
                detail(),
                detail(grade="坏件"),
            ],
            configure,
        )
    )
    assert [row.row_number for row in rows] == [2, 3, 5, 6]
    assert Counter(row.grade for row in rows) == {"good": 3, "bad": 1}
    assert {row.pn for row in rows} == {"DEMO-PN"}
    assert [row.sn for row in rows] == ["SN-A", "SN-A", None, None]
    assert all(row.source_company == row.source_location == "" for row in rows)
    first = rows[0]
    assert first.physical_pn == first.received_pn == ""
    assert first.ordered_pn == "demo‑pn"
    assert first.source_batch == "测试批次" and first.source_category == "测试类别"
    assert first.description == "测试描述"
    assert first.occurred_at.utcoffset() == timedelta(hours=8)
    assert first.occurred_at.hour == 9
    assert "测试人员" not in str(rows) and "无名备注" not in str(rows)


def test_false_dimension_and_trailing_styled_blank_rows_do_not_truncate_or_add_stock():
    def configure(_book, sheet):
        sheet["A5019"].number_format = "yyyy-mm-dd"

    content = workbook_bytes([detail(), detail()], configure)
    content = rewrite_xml(
        content,
        lambda value: re.sub(
            rb'<dimension ref="[^"]+"',
            b'<dimension ref="A1"',
            value,
        ),
    )
    assert [row.row_number for row in parse(content)] == [2, 3]


@pytest.mark.parametrize(
    "column,value,field",
    [
        (6, "待检测", "好/坏"),
        (1, "PRIVATE-DATE", "提货日期"),
        (1, 12345, "提货日期"),
        (4, "=PRIVATE()", "PN"),
        (7, "=PRIVATE()", "SN"),
        (8, "=PRIVATE()", "实物PN"),
        (2, "=PRIVATE()", "批次名称"),
        (3, "=PRIVATE()", "类别"),
        (5, "=PRIVATE()", "描述"),
        (1, "=PRIVATE()", "提货日期"),
        (7, "#VALUE!", "SN"),
    ],
)
def test_bad_fields_reject_entire_result_with_safe_row_and_field(column, value, field):
    def configure(_book, sheet):
        cell = sheet.cell(3, column)
        cell.value = value
        if column == 1:
            cell.number_format = "General"

    with pytest.raises(InvalidImportFile) as error:
        parse(workbook_bytes([detail(), detail()], configure))
    assert f"备件明细第 3 行：{field}" in str(error.value)
    assert "PRIVATE" not in str(error.value) and "#VALUE!" not in str(error.value)


@pytest.mark.parametrize(
    "pn,grade,reason",
    [
        (None, "好件", "missing_pn"),
        (" \t ", "坏件", "missing_pn"),
        ("DEMO-PN", None, "missing_grade"),
        ("DEMO-PN", " \n ", "missing_grade"),
        (None, None, "missing_pn_and_grade"),
        (" \t ", " \n ", "missing_pn_and_grade"),
    ],
)
def test_missing_required_fields_are_reported_once_with_original_row(pn, grade, reason):
    result = parse_result(workbook_bytes([detail(), [], detail(pn=pn, grade=grade), detail()]))
    assert [row.row_number for row in result.rows] == [2, 5]
    assert [row.model_dump() for row in result.skipped_rows] == [
        {"row_number": 4, "reason_code": reason}
    ]


@pytest.mark.parametrize("pn,grade", [(None, "好件"), ("DEMO-PN", None), (None, None)])
def test_missing_row_does_not_consume_or_expose_unused_fields(pn, grade):
    skipped = detail(pn=pn, grade=grade, sn="=PRIVATE()")
    skipped[0] = "PRIVATE-NOT-A-DATE"
    skipped[1] = "=PRIVATE()"
    skipped[2] = "#VALUE!"
    skipped[4] = "=PRIVATE()"
    skipped[7] = 1_000_000_000_000_000 if grade is None else None
    result = parse_result(workbook_bytes([skipped, detail()]))
    assert len(result.rows) == len(result.skipped_rows) == 1
    assert "PRIVATE" not in result.model_dump_json()
    assert "1000000000000000" not in result.model_dump_json()


def test_all_missing_rows_return_an_empty_preview_report():
    result = parse_result(workbook_bytes([detail(pn=None), detail(grade=None)]))
    assert result.rows == []
    assert [row.model_dump() for row in result.skipped_rows] == [
        {"row_number": 2, "reason_code": "missing_pn"},
        {"row_number": 3, "reason_code": "missing_grade"},
    ]


def test_sample_sized_synthetic_ledger_keeps_counts_and_missing_row():
    # 只复现已核对的行数与缺失位置；不使用任何原件 PN、SN、批次或描述。
    source = [
        [
            None,
            "合成批次",
            None,
            "SYNTHETIC-PN",
            None,
            "好件" if index < 2354 else "坏件",
            None if index < 3255 else f"SYNTHETIC-SN-{index}",
        ]
        for index in range(4354)
    ]
    source[4315] = [None, "合成批次", "合成类别"]
    result = parse_result(workbook_bytes(source))
    assert len(result.rows) + len(result.skipped_rows) == 4354
    assert len(result.rows) == 4353
    assert Counter(row.grade for row in result.rows) == {"good": 2354, "bad": 1999}
    assert sum(row.sn is None for row in result.rows) == 3255
    assert [row.model_dump() for row in result.skipped_rows] == [
        {"row_number": 4317, "reason_code": "missing_pn_and_grade"}
    ]
    assert [row.row_number for row in result.rows][-1] == 4355


@pytest.mark.parametrize("value", [None, "", "2026-10-11", "2026/10/11", "2026-10-11 09:30:00"])
def test_explicit_date_formats_and_blank_dates(value):
    row = detail()
    row[0] = value
    result = parse(workbook_bytes([row]))[0]
    if value:
        assert result.occurred_at.utcoffset() == timedelta(hours=8)
    else:
        assert result.occurred_at is None


@pytest.mark.parametrize(
    "value,number_format,expected",
    [
        (12345, "General", "12345"),
        (123, "000000", "000123"),
        (999_999_999_999_999, "General", "999999999999999"),
        ("0012345678901234567890123456789", "General", "0012345678901234567890123456789"),
    ],
)
def test_identifier_numbers_are_converted_only_when_lossless(value, number_format, expected):
    def configure(_book, sheet):
        for column in (4, 7, 8):
            sheet.cell(2, column, value).number_format = number_format

    row = parse(workbook_bytes(configure=configure))[0]
    assert row.pn == row.sn == row.physical_pn == expected


@pytest.mark.parametrize(
    "value,number_format",
    [
        (1_000_000_000_000_000, "General"),
        (1.25, "General"),
        (True, "General"),
        (-1, "General"),
        (123, "0.00E+00"),
        (123, "0.00"),
        (datetime(2026, 10, 11), "yyyy-mm-dd"),
    ],
)
def test_unsafe_numeric_identifiers_are_rejected(value, number_format):
    def configure(_book, sheet):
        sheet.cell(2, 4, value).number_format = number_format

    with pytest.raises(InvalidImportFile, match="第 2 行：PN"):
        parse(workbook_bytes(configure=configure))


def test_scientific_xml_number_is_not_guessed_back_to_integer():
    content = workbook_bytes([detail(pn=123)])
    content = rewrite_xml(content, lambda value: value.replace(b"<v>123</v>", b"<v>1.23E2</v>"))
    with pytest.raises(InvalidImportFile, match="PN"):
        parse(content)


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda book, sheet: setattr(sheet, "title", "其他工作表"), "未找到备件明细"),
        (lambda book, sheet: setattr(sheet["D1"], "value", "料号"), "表头不匹配"),
        (lambda book, sheet: setattr(sheet["M1"], "value", "未知列"), "表头不匹配"),
        (lambda book, sheet: setattr(sheet["M1"], "value", "维保订单号"), "维保订单号"),
        (lambda book, sheet: book.create_sheet("维保").append(["维保订单号"]), "维保订单号"),
        (lambda book, sheet: sheet.merge_cells("A2:B2"), "合并单元格"),
    ],
)
def test_wrong_or_excluded_template_is_explicitly_rejected(change, message):
    with pytest.raises(InvalidImportFile, match=message):
        parse(workbook_bytes(configure=change))


def test_blank_rows_only_and_repeat_headers_cannot_become_stock():
    with pytest.raises(InvalidImportFile, match="没有有效实物行"):
        parse(workbook_bytes([[], [None, "  "]]))
    with pytest.raises(InvalidImportFile, match="好/坏"):
        parse(workbook_bytes([detail(), HEADERS]))
    result = parse_result(workbook_bytes([[None] * 9 + ["测试人员"], [None] * 12 + ["测试备注"]]))
    assert result.rows == []
    assert [row.model_dump() for row in result.skipped_rows] == [
        {"row_number": 2, "reason_code": "missing_pn_and_grade"},
        {"row_number": 3, "reason_code": "missing_pn_and_grade"},
    ]


@pytest.mark.parametrize("count,success", [(5000, True), (5001, False)])
@pytest.mark.parametrize("kind", ["valid", "mixed", "missing"])
def test_nonblank_row_limit_includes_skipped_rows(count, success, kind):
    source = [
        [None, "测试批次", None, "DEMO", None, "好件"]
        if kind == "valid" or kind == "mixed" and index % 2 == 0
        else [None, "测试批次"]
        for index in range(count)
    ]
    content = workbook_bytes(source)
    if success:
        result = parse_result(content)
        assert len(result.rows) + len(result.skipped_rows) == count
    else:
        with pytest.raises(InvalidImportFile, match="5000"):
            parse(content)


@pytest.mark.parametrize(
    "filename,content",
    [
        ("file.xls", b"not-xlsx"),
        ("file.xlsx", b"not-xlsx"),
        ("file.xlsx", b""),
    ],
)
def test_wrong_or_corrupt_files_are_safe(filename, content):
    with pytest.raises(InvalidImportFile) as error:
        parse(content, filename)
    assert "not-xlsx" not in str(error.value)


@pytest.mark.parametrize(
    "transform",
    [
        lambda value: value.replace(b'r="D2"', b'r="XFD2"'),
        lambda value: value.replace(b'<row r="2"', b'<row r="1048576"'),
        lambda value: value.replace(b'r="D2"', b'r="C2"'),
        lambda value: value.replace(b'<row r="2"', b'<row r="1"'),
        lambda value: value.replace(b'r="D2"', b'r="D3"'),
    ],
)
def test_sparse_duplicate_and_out_of_order_coordinates_reject_before_openpyxl(
    transform, monkeypatch
):
    content = rewrite_xml(workbook_bytes(), transform)
    monkeypatch.setattr(project_ledger, "load_workbook", lambda *a, **kw: pytest.fail("未完成预检"))
    with pytest.raises(InvalidImportFile):
        parse(content)


@pytest.mark.parametrize("utf16", [False, True])
def test_xml_dtd_and_entities_are_rejected_without_resolution(utf16):
    unsafe = (
        '<?xml version="1.0" encoding="ENCODING"?>'
        '<!DOCTYPE worksheet [<!ENTITY secret SYSTEM "file:///PRIVATE">]>'
        "<worksheet>&secret;</worksheet>"
    ).replace("ENCODING", "UTF-16" if utf16 else "UTF-8")
    content = rewrite_xml(
        workbook_bytes(), lambda value: unsafe.encode("utf-16" if utf16 else "utf-8")
    )
    with pytest.raises(InvalidImportFile) as error:
        parse(content)
    assert "PRIVATE" not in str(error.value)


def test_rich_text_cannot_bypass_per_cell_length_limit():
    rich = b"<is>" + b"<r><t>" + b"x" * 11000 + b"</t></r>"
    rich += b"<r><t>" + b"y" * 11000 + b"</t></r></is>"
    content = rewrite_xml(
        workbook_bytes(),
        lambda value: re.sub(
            rb'(<c r="D2"[^>]*>)<is>.*?</is>',
            lambda match: match[1] + rich,
            value,
        ),
    )
    with pytest.raises(InvalidImportFile, match="文本过长"):
        parse(content)


@pytest.mark.parametrize(
    "limit,value",
    [
        ("MAX_ZIP_MEMBERS", 1),
        ("MAX_UNCOMPRESSED_BYTES", 100),
        ("MAX_MEMBER_BYTES", 100),
        ("MAX_XML_ELEMENTS", 10),
        ("MAX_CELLS", 1),
        ("PARSE_SECONDS", -1),
    ],
)
def test_resource_limits_are_enforced_before_large_allocations(limit, value, monkeypatch):
    content = workbook_bytes()
    monkeypatch.setattr(project_ledger, limit, value)
    with pytest.raises(InvalidImportFile):
        parse(content)


def test_duplicate_zip_members_are_rejected():
    stream = io.BytesIO(workbook_bytes())
    with pytest.warns(UserWarning), ZipFile(stream, "a", ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"<duplicate/>")
    with pytest.raises(InvalidImportFile):
        parse(stream.getvalue())


def test_formula_cached_value_still_rejected():
    content = workbook_bytes([detail(pn="=PRIVATE()")])
    content = rewrite_xml(content, lambda value: value.replace(b"<v></v>", b"<v>12345</v>"))
    with pytest.raises(InvalidImportFile, match="PN不能使用公式") as error:
        parse(content)
    assert "PRIVATE" not in str(error.value) and "12345" not in str(error.value)


def relocate_sheet(content, extension="xml"):
    old_path = "xl/worksheets/sheet1.xml"
    new_path = "xl/payload." + extension
    result = io.BytesIO()
    with ZipFile(io.BytesIO(content)) as source, ZipFile(result, "w", ZIP_DEFLATED) as target:
        for item in source.infolist():
            payload = source.read(item)
            if item.filename in ("xl/_rels/workbook.xml.rels", "[Content_Types].xml"):
                payload = payload.replace(old_path.encode(), new_path.encode())
            target.writestr(new_path if item.filename == old_path else item.filename, payload)
    return result.getvalue()


def test_relocated_worksheet_cannot_bypass_coordinate_preflight():
    content = workbook_bytes([detail(), detail()])
    assert len(parse(relocate_sheet(content))) == 2
    invalid = rewrite_xml(content, lambda value: value.replace(b'<row r="3"', b'<row r="2"'))
    with pytest.raises(InvalidImportFile, match="行号重复"):
        parse(relocate_sheet(invalid))


def test_binary_worksheet_target_cannot_bypass_xml_preflight():
    with pytest.raises(InvalidImportFile, match="XML"):
        parse(relocate_sheet(workbook_bytes(), "bin"))


def test_invalid_worksheet_root_cannot_hide_duplicate_rows():
    content = rewrite_xml(
        workbook_bytes([detail(), detail()]),
        lambda value: value.replace(
            b"<worksheet ",
            b"<unexpected ",
        ).replace(b"</worksheet>", b"</unexpected>"),
    )
    with pytest.raises(InvalidImportFile, match="行结构"):
        parse(content)


def test_svg_image_declaration_and_calculation_chain_remain_supported():
    content = rewrite_xml(
        workbook_bytes(),
        lambda value: value.replace(
            b"</Types>",
            b'<Default Extension="svg" ContentType="image/svg+xml"/>'
            b'<Override PartName="/xl/calcChain.xml" '
            b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml"/>'
            b"</Types>",
        ),
        member="[Content_Types].xml",
    )
    stream = io.BytesIO(content)
    with ZipFile(stream, "a", ZIP_DEFLATED) as archive:
        archive.writestr("xl/media/image.svg", '<svg xmlns="http://www.w3.org/2000/svg"/>')
        archive.writestr(
            "xl/calcChain.xml",
            '<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<c r="D2" i="1"/></calcChain>',
        )
    assert len(parse(stream.getvalue())) == 1


@pytest.mark.parametrize(
    "column,row,other_sheet",
    [
        (4, 2, False),
        (7, 2, False),
        (9, 2, False),
        (4, 1, False),
        (1, 1, True),
    ],
)
def test_openpyxl_cell_warnings_never_leak_values(column, row, other_sheet, capsys):
    private_number = 12345678901

    def configure(book, sheet):
        if other_sheet:
            sheet = book.create_sheet("台账汇总")
        sheet.cell(row, column, private_number).number_format = "yyyy-mm-dd"

    content = workbook_bytes(configure=configure)
    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always")
        with pytest.raises(InvalidImportFile) as error:
            parse(content)
    assert not emitted
    assert str(private_number) not in str(error.value)
    assert str(private_number) not in capsys.readouterr().err


def test_missing_row_still_obeys_global_openpyxl_warning_protection(capsys):
    private_number = 12345678901

    def configure(_book, sheet):
        sheet.cell(2, 7, private_number).number_format = "yyyy-mm-dd"

    content = workbook_bytes([detail(pn=None)], configure)
    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always")
        with pytest.raises(InvalidImportFile) as error:
            parse_result(content)
    assert not emitted
    assert str(private_number) not in str(error.value)
    assert str(private_number) not in capsys.readouterr().err


def test_load_warning_is_safe_and_warning_filters_are_restored(monkeypatch):
    def warning(*args, **kwargs):
        warnings.warn_explicit(
            "PRIVATE-VALUE",
            UserWarning,
            filename="reader.py",
            lineno=1,
            module="openpyxl.reader.excel",
        )

    monkeypatch.setattr(project_ledger, "load_workbook", warning)
    original_filters = list(warnings.filters)
    with warnings.catch_warnings(record=True) as emitted:
        with pytest.raises(InvalidImportFile) as error:
            parse(workbook_bytes())
        assert not emitted
    assert warnings.filters == original_filters
    assert "PRIVATE" not in str(error.value)


def test_concurrent_parsers_keep_warning_filter_private():
    def configure(_book, sheet):
        sheet.cell(2, 7, 12345678901).number_format = "yyyy-mm-dd"

    bad = workbook_bytes(configure=configure)
    good = workbook_bytes()

    def attempt(content):
        try:
            return len(parse(content))
        except InvalidImportFile:
            return "invalid"

    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [bad, good] * 4))
        assert not emitted
    assert results == ["invalid", 1] * 4


def test_shared_adapter_concurrent_reports_do_not_mix_or_reuse_rows():
    adapter = ProjectLedgerImportAdapter()
    first = workbook_bytes([detail(), detail(pn=None)])
    second = workbook_bytes([[], detail(grade=None), detail()])
    clean = workbook_bytes([detail()])

    def attempt(content):
        return adapter.parse(content, "脱敏台账.xlsx")

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(attempt, [first, second, clean] * 3))
    expected = [
        ([2], [{"row_number": 3, "reason_code": "missing_pn"}]),
        ([4], [{"row_number": 3, "reason_code": "missing_grade"}]),
        ([2], []),
    ] * 3
    assert [
        ([row.row_number for row in result.rows], [row.model_dump() for row in result.skipped_rows])
        for result in results
    ] == expected


def test_parser_lock_has_bounded_wait(monkeypatch):
    content = workbook_bytes()
    monkeypatch.setattr(project_ledger, "PARSE_SECONDS", 0.01)
    with project_ledger.PARSE_LOCK, pytest.raises(InvalidImportFile, match="解析繁忙"):
        parse(content)


def test_receipt_direction_uses_received_then_ordered_without_transitive_merge():
    rows = parse(
        workbook_bytes(
            [
                detail("A", received_pn="B"),
                detail("C", received_pn="B"),
                detail("B", received_pn="A"),
                detail("D"),
                detail(None, received_pn="E"),
            ]
        )
    )
    assert [(row.ordered_pn, row.received_pn, row.pn) for row in rows] == [
        ("A", "B", "B"),
        ("C", "B", "B"),
        ("B", "A", "A"),
        ("D", "", "D"),
        ("", "E", "E"),
    ]
