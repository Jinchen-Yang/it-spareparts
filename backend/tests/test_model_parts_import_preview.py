import csv
import io

import pytest
from app.services.model_parts_import_preview import workbook_preview
from openpyxl import Workbook


def xlsx(rows, second=False, number_format=None):
    book = Workbook()
    ws = book.active
    for row in rows:
        ws.append(row)
    if number_format:
        ws["B2"].number_format = number_format
    if second:
        book.create_sheet("另一机型").append(["PN"])
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def test_preview_preserves_pn_padding_source_and_review_decision():
    result = workbook_preview(
        xlsx(
            [
                ["来源", "PN", "核对结果"],
                ["维保\n记录", 7, "不纳入"],
                ["手工", "0008", "确认纳入"],
            ],
            number_format="0000",
        )
    )
    assert list(csv.reader(io.StringIO(result), delimiter="\t")) == [
        ["PN", "来源", "核对结果"],
        ["0007", "维保\n记录", "不纳入"],
        ["0008", "手工", "确认纳入"],
    ]


@pytest.mark.parametrize(
    "rows,second,reason",
    [
        ([["不存在的字段"], ["a"]], False, "表头"),
        ([["PN"]], False, "只有表头"),
        ([["PN"]], True, "多个"),
        ([["PN"], ["=1+1"]], False, "公式"),
        ([["PN"], [1234567890123456]], False, "文本"),
        ([["PN"]] + [["P"]] * 1001, False, "1000"),
    ],
)
def test_preview_rejects_ambiguous_or_lossy_sources(rows, second, reason):
    with pytest.raises(ValueError, match=reason):
        workbook_preview(xlsx(rows, second=second))


def test_rejects_non_xlsx():
    with pytest.raises(ValueError, match="xlsx"):
        workbook_preview(b"broken")


def test_wide_sheet_cannot_discard_review_decisions():
    with pytest.raises(ValueError, match="128 列"):
        workbook_preview(
            xlsx([["PN", *[""] * 127, "核对结果"], ["0042", *[""] * 127, "不采纳"]])
        )
