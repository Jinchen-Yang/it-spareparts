import io
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from PIL import Image
from pydantic import ValidationError

from app.services.model_parts_workbook import (
    ExportRequest,
    ExportScopeChanged,
    make_workbook,
)


def sample():
    models = [{"id": m, "name": "Rack/01"} for m in ["a", "b"]]
    parts = [
        {
            "id": i,
            "pn": pn,
            "name": "样品",
            "category": "内存",
            "specs": ["8 GB"],
        }
        for i, pn in [("1", "00008"), ("2", "=原号"), ("3", "00003")]
    ]
    members = []
    for m, pid, qty in [("a", "1", 4), ("b", "1", 2), ("b", "2", None), ("b", "3", 1)]:
        evidence = [
            {
                "rawPns": ["0008"],
                "position": pos,
                "condition": "双路",
                "source": f"{m} 资料",
                "status": "confirmed",
            }
            for pos in ["前槽", "后槽"]
        ]
        members.append(
            {
                "modelId": m,
                "partId": pid,
                "quantity": qty,
                "note": "=备料",
                "evidence": evidence,
            }
        )
    pending = [
        {
            "id": "pending",
            "modelId": "b",
            "rawPn": "07X",
            "position": "",
            "condition": "",
            "source": "清单",
            "reason": "unknown",
            "candidateIds": [],
        }
    ]
    return {
        "version": 3,
        "revision": 8,
        "models": models,
        "parts": parts,
        "members": members,
        "pending": pending,
    }


def export(catalog=None, **kwargs):
    request = ExportRequest(
        **({"modelIds": ["a", "b"], "expectedRevision": 8} | kwargs)
    )
    img = io.BytesIO()
    Image.new("RGB", (60, 30), "white").save(img, "PNG")

    def thumbs(ids):
        assert request.includeImages
        return {"1": img.getvalue()} if "1" in ids else {}

    raw = make_workbook(catalog or sample(), request, thumbs)
    return load_workbook(io.BytesIO(raw)), raw


def test_multi_pool_keeps_evidence_and_embeds_real_thumbnail_offline():
    book, raw = export(includeImages=True)
    assert book.sheetnames == [
        "备件清单",
        "适用明细",
        "待核对",
        "1-Rack-01",
        "2-Rack-01",
    ]
    assert book["备件清单"].max_row == 4
    assert (book["备件清单"]["A2"].value, book["备件清单"]["A2"].data_type) == (
        "00008",
        "s",
    )
    assert (book["备件清单"]["A3"].value, book["备件清单"]["A3"].data_type) == (
        "=原号",
        "s",
    )
    assert [c.value for c in book["备件清单"][1]] == [
        "PN",
        "品名",
        "分类",
        "规格",
        "适用机型",
        "缩略图",
    ]
    assert book["备件清单"]["F3"].value == "无可用缩略图"
    assert book["适用明细"].max_row == 9 and book["待核对"]["B2"].value == "07X"
    assert [book["适用明细"][s].value for s in ["E2", "E3"]] == ["前槽", "后槽"]
    assert book["适用明细"]["J2"].data_type == "s"
    with ZipFile(io.BytesIO(raw)) as archive:
        assert len([n for n in archive.namelist() if n.startswith("xl/media/")]) == 1
        assert archive.read("xl/media/image1.png").startswith(b"\x89PNG")


def test_single_scope_and_selection_do_not_leak_unselected_pending_or_members():
    book, _ = export(modelIds=["a"])
    assert book["备件清单"].max_row == 2 and book["待核对"].max_row == 1
    book, _ = export(
        partIds=["1"], pendingIds=[], memberKeys=[{"modelId": "b", "partId": "1"}]
    )
    assert book["备件清单"].max_row == 2 and book["待核对"].max_row == 1
    assert book["1-Rack-01"].max_row == 1 and book["2-Rack-01"].max_row == 3
    book, _ = export(partIds=[], pendingIds=["pending"])
    assert book["备件清单"].max_row == 1 and book["待核对"].max_row == 2


def test_groups_follow_each_membership_across_models_and_filtered_exports():
    data = sample()
    data["parts"][0].update(category="DDR4", majorCategory="内存")
    data["parts"][1].update(category="网卡", majorCategory="板卡")
    data["members"][0]["groupName"] = "=A1+1"
    data["members"][1]["groupName"] = "扩展套件"
    data["members"][2]["groupName"] = "扩展套件"
    data["members"][3]["groupName"] = None

    book, _ = export(catalog=data)
    summary = book["备件清单"]
    assert [cell.value for cell in summary[1][-2:]] == ["大类", "自定义组"]
    assert summary.max_row == 4
    assert summary["C2"].value == "DDR4" and summary["G2"].value == "内存"
    assert summary["H2"].value == "1-Rack-01 · =A1+1\n2-Rack-01 · 扩展套件"
    assert summary["G3"].value == "板卡" and summary["H3"].value == "扩展套件"
    assert summary["G4"].value == "内存" and summary["H4"].value is None
    detail = book["适用明细"]
    assert [cell.value for cell in detail[1][-2:]] == ["大类", "自定义组"]
    assert detail["L2"].data_type == "s" and detail["L2"].value == "=A1+1"
    assert detail["L3"].value == "=A1+1" and detail["L4"].value == "扩展套件"
    assert detail["K6"].value == "板卡" and detail["L6"].value == "扩展套件"
    assert book["1-Rack-01"]["L2"].data_type == "s"
    assert book["2-Rack-01"]["L2"].value == "扩展套件"

    filtered, _ = export(catalog=data, memberKeys=[{"modelId": "a", "partId": "1"}])
    group = filtered["备件清单"]["H2"]
    assert (group.data_type, group.value) == ("s", "=A1+1")
    assert filtered["2-Rack-01"].max_row == 1


@pytest.mark.parametrize(
    ("major", "minor", "display"),
    [("", "内存", "内存"), ("主机", "", "主机"), ("", "", "未分类")],
)
def test_grouped_export_compares_raw_categories_before_display_fallback(major, minor, display):
    data = sample()
    data["parts"][0].update(majorCategory=major, category=minor)
    data["members"][0].update(groupName=None, membershipVersion="a" * 64)
    key = {
        "modelId": "a",
        "partId": "1",
        "membershipVersion": "a" * 64,
        "majorCategory": major,
        "category": minor,
        "groupName": None,
    }
    book, _ = export(catalog=data, memberKeys=[key], partIds=["1"])
    assert book["备件清单"]["G2"].value == display
    for field in ("majorCategory", "category"):
        with pytest.raises(ExportScopeChanged):
            export(catalog=data, memberKeys=[{**key, field: "新分类"}])
        with pytest.raises(ValidationError):
            export(catalog=data, memberKeys=[{k: v for k, v in key.items() if k != field}])
        with pytest.raises(ValidationError):
            export(catalog=data, memberKeys=[{**key, field: "甲" * 257}])


def test_filtered_export_validates_every_group_field_and_accepts_null():
    data = sample()
    data["parts"][0]["majorCategory"] = "主机"
    data["members"][0].update(groupName=None, membershipVersion="a" * 64)
    key = {
        "modelId": "a",
        "partId": "1",
        "membershipVersion": "a" * 64,
        "majorCategory": "主机",
        "category": "内存",
        "groupName": None,
    }
    book, _ = export(catalog=data, memberKeys=[key])
    assert book["备件清单"].max_row == 2
    with pytest.raises(ValidationError):
        export(catalog=data, memberKeys=[key], partIds=["1", "2"])
    with pytest.raises(ValidationError):
        export(catalog=data, memberKeys=[key, {"modelId": "b", "partId": "1"}])
    for name, old in [
        ("membershipVersion", "b" * 64),
        ("majorCategory", "外设"),
        ("category", "显存"),
        ("groupName", "自定义"),
    ]:
        with pytest.raises(ExportScopeChanged):
            export(catalog=data, memberKeys=[{**key, name: old}])
    # 字段丢失与显式 null 语义不同，不能在导出时将降级目录当成自动分类。
    del data["members"][0]["groupName"]
    with pytest.raises(ExportScopeChanged):
        export(catalog=data, memberKeys=[key])
    with pytest.raises(ValidationError):
        partial = {k: v for k, v in key.items() if k != "groupName"}
        export(catalog=data, memberKeys=[partial])
    with pytest.raises(ValidationError):
        export(catalog=data, memberKeys=[key, key])


def test_legacy_text_with_illegal_xml_characters_keeps_readable_content():
    data = sample()
    data["models"][0]["name"] = "Rack\uffff"
    data["parts"][0]["majorCategory"] = "主\ufffe机"
    data["members"][0]["note"] = "备注\uffff"
    book, _ = export(catalog=data)
    assert book["1-Rack"]["J2"].value == "备注"
    assert book["备件清单"]["G2"].value == "主机"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expectedRevision": 3},
        {"modelIds": ["typo"]},
        {"modelIds": ["a"], "partIds": ["2"]},
        {"modelIds": ["a"], "pendingIds": ["pending"]},
        {"memberKeys": [{"modelId": "a", "partId": "2"}]},
    ],
)
def test_stale_or_inconsistent_selection_is_rejected(kwargs):
    with pytest.raises(ExportScopeChanged):
        export(**kwargs)


def line(part="1", slot="前槽", price=3501, **options):
    return {
        "partId": part,
        "position": slot,
        "condition": "双路",
        "quantity": 2,
        "unitPriceCents": price,
        **options,
    }


def test_composition_exports_only_selected_pns_and_evidence_and_preserves_zero():
    chosen = [line(), line("2", "后槽", 0)]
    book, raw = export(modelIds=["b"], composition=chosen, includeImages=True)
    assert book.sheetnames == ["整机配置"]
    ws = book.active
    assert ws.max_row == 5
    assert [ws[c].value for c in ("B2", "C2", "D2", "F2", "G2", "H2", "I2")] == [
        "前槽",
        "双路",
        "00008",
        2,
        35.01,
        70.02,
        "b 资料",
    ]
    assert ws["D3"].value == "=原号" and ws["D3"].data_type == "s"
    assert ws["G3"].value == ws["H3"].value == 0
    assert ws["H4"].value == ws["H5"].value == 70.02
    assert ws["H5"].number_format == "#,##0.00"
    with ZipFile(io.BytesIO(raw)) as archive:
        assert archive.read("xl/media/image1.png").startswith(b"\x89PNG")


def test_composition_distinguishes_missing_price_and_known_subtotal():
    chosen = [line(price=None), line("2", "后槽")]
    book, _ = export(modelIds=["b"], composition=chosen)
    ws = book.active
    assert (ws["G2"].value, ws["H2"].value) == ("待询价", "待核实")
    assert ws["G4"].value == "已知小计（元）" and ws["H4"].value == 70.02
    assert ws["H5"].value == "待核实（1 项待询价）"


def test_composition_large_values_keep_every_cent():
    chosen = [
        line(price=9_999_999_999, quantity=999_999),
        line("2", "后槽", 1, quantity=1),
    ]
    book, _ = export(modelIds=["b"], composition=chosen)
    ws = book.active
    assert ws["H2"].value == "99999899990000.01"
    assert ws["H4"].value == ws["H5"].value == "99999899990000.02"


def test_composition_must_match_one_confirmed_tuple_in_the_selected_model():
    data = sample()
    # 该机型中后槽配置有独立依据，前槽只有待核记录。他机确认不能代替本机依据。
    data["members"][0]["evidence"][0]["status"] = "needs_review"
    data["members"][0]["evidence"][1]["condition"] = "单路"
    for item in (line(), line(condition="单路"), line(slot="后槽"), line(part="2")):
        with pytest.raises(ExportScopeChanged):
            export(catalog=data, modelIds=["a"], composition=[item])
    with pytest.raises(ExportScopeChanged):
        export(modelIds=["a"], composition=[line()], expectedRevision=7)


@pytest.mark.parametrize(
    "options",
    [
        {"composition": []},
        {"composition": [line()], "modelIds": ["a", "b"]},
        {"composition": [line()], "pendingIds": []},
        {"composition": [line()], "partIds": []},
        {"composition": [line()], "memberKeys": []},
        {"composition": [line(), line(part="2")]},
        {"composition": [line(slot=" ")]},
        {"composition": [line(quantity=0)]},
        {"composition": [line(quantity=1_000_001)]},
        {"composition": [line(price=-1)]},
        {"composition": [line(price=1.1)]},
        {"composition": [line(price=True)]},
        {"composition": [line(price=10_000_000_000)]},
        {"composition": [{k: v for k, v in line().items() if k != "unitPriceCents"}]},
        {"modelIds": ["a", "a"]},
        {"plan": {"a": 2}},
    ],
)
def test_invalid_export_request_is_rejected(options):
    with pytest.raises(ValidationError):
        export(**({"modelIds": ["a"]} | options))
