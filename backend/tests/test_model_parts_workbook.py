import io
from zipfile import ZipFile

import pytest
from app.services.model_parts_workbook import (
    ExportRequest,
    ExportScopeChanged,
    make_workbook,
)
from openpyxl import load_workbook
from PIL import Image
from pydantic import ValidationError


def sample():
    models = [{"id": m, "name": "Rack/01"} for m in ["a", "b"]]
    parts = [
        {
            "id": i,
            "pn": pn,
            "name": "样品",
            "category": "内存",
            "specs": ["8 GB"],
            "good": g,
            "bad": 2,
        }
        for i, pn, g in [("1", "00008", 8), ("2", "=原号", None), ("3", "00003", 0)]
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


def export(**kwargs):
    request = ExportRequest(
        **({"modelIds": ["a", "b"], "expectedRevision": 8} | kwargs)
    )
    img = io.BytesIO()
    Image.new("RGB", (60, 30), "white").save(img, "PNG")

    def thumbs(ids):
        assert request.includeImages
        return {"1": img.getvalue()} if "1" in ids else {}

    raw = make_workbook(sample(), request, "2026-12-09T09:00:00+08:00", thumbs)
    return load_workbook(io.BytesIO(raw)), raw


def test_multi_pool_keeps_evidence_and_embeds_real_thumbnail_offline():
    book, raw = export(includeImages=True, plan={"a": 3, "b": 2})
    assert book.sheetnames == [
        "备件清单",
        "适用明细",
        "待核对",
        "缺件清单",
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
    assert book["备件清单"]["F3"].value == "待查" and book["备件清单"]["F4"].value == 0
    assert book["备件清单"]["I3"].value == "无可用缩略图"
    assert book["适用明细"].max_row == 9 and book["待核对"]["B2"].value == "07X"
    assert [book["适用明细"][s].value for s in ["E2", "E3"]] == ["前槽", "后槽"]
    assert book["适用明细"]["J2"].data_type == "s"
    assert [book["缺件清单"][s].value for s in ["D2", "G2", "G3", "G4"]] == [
        16,
        8,
        "待核实",
        2,
    ]
    with ZipFile(io.BytesIO(raw)) as archive:
        assert len([n for n in archive.namelist() if n.startswith("xl/media/")]) == 1
        assert archive.read("xl/media/image1.png").startswith(b"\x89PNG")


def test_single_scope_and_selection_do_not_leak_unselected_pending_or_members():
    book, _ = export(modelIds=["a"], plan={"a": 3})
    assert book["缺件清单"]["G2"].value == 4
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


@pytest.mark.parametrize(
    "options",
    [
        {"plan": {"a": 0, "b": 1}},
        {"plan": {"a": 1}},
        {"plan": {"a": 1, "b": 1}, "partIds": []},
        {"modelIds": ["a", "a"]},
    ],
)
def test_invalid_plan_and_duplicate_models_are_rejected(options):
    with pytest.raises(ValidationError):
        export(**options)
