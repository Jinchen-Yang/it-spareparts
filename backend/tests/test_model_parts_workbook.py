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
