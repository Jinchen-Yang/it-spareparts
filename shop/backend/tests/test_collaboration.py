"""脱敏工作簿 + 真实 PG：覆盖、预览、库存重归属与撤销必须共同成立。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from test_project_ledger import detail, workbook_bytes

from app.collaboration_models import WorkbookCellOverride, WorkbookCollaboration, WorkbookEdit
from app.collaboration_schemas import CellChange
from app.inventory_models import WorkbookArchive, WorkbookArchiveRow
from app.main import create_app
from app.models import PN, SKU, AgentJob, Image, ImportBatch, ImportRow, StockTxn, now_utc
from app.services.alias_merges import process_one_merge
from app.services.cloud_images import FakeCloudImages
from app.services.collaboration import confirm_edit
from app.services.storage import MemoryStorage


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage):
    return create_app(
        postgres_settings,
        database=postgres_database,
        storage=storage,
        cloud_images=FakeCloudImages(storage),
    )


def imported(client, rows=None, *, apply=True, configure=None):
    def extra(book, sheet):
        sheet["M2"] = "无表头保留"
        sheet["I2"] = "=1+1"
        summary = book.create_sheet("台账")
        summary.append(["PN", "描述", "合同附记"])
        summary.append(["B", "合成汇总", "合成合同"])
        if configure:
            configure(book, sheet)

    content = workbook_bytes(
        rows
        or [
            detail("A", received_pn="B"),
            detail("C", received_pn="B"),
            detail("B", received_pn="A"),
        ],
        extra,
    )
    response = client.post("/api/imports/preview?filename=synthetic.xlsx", content=content)
    assert response.status_code == 201, response.text
    batch = response.json()
    if apply:
        response = client.post(f"/api/imports/{batch['id']}/confirm")
        assert response.status_code == 200, response.text
    archive = client.get("/api/collaboration/workbooks").json()["items"][0]
    return archive, batch, content


def sheet(client, archive, name="备件明细", **params):
    response = client.get(
        f"/api/collaboration/workbooks/{archive['id']}/rows", params={"sheet_name": name, **params}
    )
    assert response.status_code == 200, response.text
    return response.json()


def preview(client, archive, updates, *, revision=0):
    rows = {
        (item["sheet_name"], item["row_number"]): item["id"]
        for name in {item[0] for item in updates}
        for item in sheet(client, archive, name)["items"]
    }
    result = client.post(
        f"/api/collaboration/workbooks/{archive['id']}/previews",
        json={
            "expected_revision": revision,
            "reason": "逐件核对后修正",
            "changes": [
                {"row_id": rows[name, row], "column": column, "value": value}
                for name, row, column, value in updates
            ],
        },
    )
    return result


def apply(client, response):
    assert response.status_code == 200, response.text
    result = client.post(f"/api/collaboration/previews/{response.json()['preview_id']}/confirm")
    assert result.status_code == 200, result.text
    return result.json()


def quantities(database):
    with database.sessions() as session:
        return {
            (pn, grade): qty
            for pn, grade, qty in session.execute(
                select(PN.pn_norm, SKU.grade, SKU.qty_on_hand).join(SKU)
            )
        }


def test_original_all_fields_headers_formulas_and_skipped_rows_are_separate_from_inventory(
    login_client,
    postgres_database,
):
    client = login_client()
    archive, batch, content = imported(
        client, [detail("A", received_pn="B"), detail(None, grade=None)]
    )
    original = sheet(client, archive, page_size=1)
    assert original["total"] == 3 and len(original["items"]) == 1
    assert original["columns"][-1] == {
        "column": 13,
        "letter": "M",
        "label": "无表头 M",
        "original_label": "",
    }
    result = preview(
        client,
        archive,
        [
            ("备件明细", 1, 8, "修改显示表头"),
            ("备件明细", 2, 13, "新的无头备注"),
            ("备件明细", 2, 9, "=外部链接仅作文字"),
            ("台账", 2, 3, "新附记"),
            ("备件明细", 3, 8, "NEW-SKIPPED"),
            ("备件明细", 3, 6, "好件"),
        ],
    )
    assert not result.json()["stock_changes"]
    assert any("未入库" in notice for notice in result.json()["notices"])
    apply(client, result)
    data = sheet(client, archive)
    assert data["workbook"]["revision"] == 1
    assert data["columns"][7]["label"] == "修改显示表头"
    assert data["items"][2]["inventory_status"] == "skipped"
    formula = data["items"][1]["cells"][8]
    assert formula["formula"] == "=1+1" and formula["value"] == "=外部链接仅作文字"
    with postgres_database.sessions() as session:
        assert session.get(WorkbookArchive, UUID(archive["id"])).content == content
        original_row = session.scalar(
            select(WorkbookArchiveRow).where(
                WorkbookArchiveRow.sheet_name == "备件明细", WorkbookArchiveRow.row_number == 2
            )
        )
        assert (
            next(cell["value"] for cell in original_row.cells if cell["column"] == 13)
            == "无表头保留"
        )
        assert session.scalar(select(func.count()).select_from(ImportRow)) == 1
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 1
        assert session.scalar(select(PN).where(PN.pn_norm == "NEW-SKIPPED")) is None
        assert session.scalar(select(func.count()).select_from(WorkbookCellOverride)) == 6


def test_direction_grade_multiple_edits_repeat_confirm_and_revert_latest_owner(
    login_client, postgres_database
):
    client = login_client()
    archive, batch, _ = imported(client)
    first = preview(client, archive, [("备件明细", 2, 8, "A"), ("备件明细", 2, 6, "坏件")])
    assert {
        (item["pn"], item["grade"], item["delta"]) for item in first.json()["stock_changes"]
    } == {("B", "good", -1), ("A", "bad", 1)}
    assert quantities(postgres_database)["B", "good"] == 2  # 预览不动库存。
    assert apply(client, first)["applied_revision"] == 1
    assert apply(client, first)["applied_revision"] == 1
    second = preview(
        client,
        archive,
        [("备件明细", 2, 8, "NEW-YH9"), ("备件明细", 3, 8, "A"), ("备件明细", 4, 8, "B")],
        revision=1,
    )
    apply(client, second)
    assert sum(quantities(postgres_database).values()) == 3
    assert quantities(postgres_database)["NEW-YH9", "bad"] == 1
    with postgres_database.sessions() as session:
        moves = session.scalars(
            select(StockTxn).where(StockTxn.kind.in_(["reassign_in", "reassign_out"]))
        ).all()
        assert len(moves) == 8 and len({row.external_reference for row in moves}) == 8
        row = session.scalar(select(ImportRow).where(ImportRow.row_number == 2))
        assert row.ordered_pn == "A" and row.received_pn == "NEW-YH9" and row.grade == "bad"
        assert session.get(ImportBatch, UUID(batch["id"])).original_summary == batch["summary"]
    for _ in range(2):
        response = client.post(
            f"/api/imports/{batch['id']}/revert", json={"reason": "撤销核对批次"}
        )
        assert response.status_code == 200, response.text
    assert sum(quantities(postgres_database).values()) == 0
    assert client.get(f"/api/collaboration/workbooks/{archive['id']}/history").json()["total"] == 2


@pytest.mark.parametrize("column,value", [(8, ""), (6, ""), (6, "未知")])
def test_valid_row_cannot_silently_drop_inventory(login_client, postgres_database, column, value):
    client = login_client()
    archive, _, _ = imported(client, [detail("", received_pn="B")])
    response = preview(client, archive, [("备件明细", 2, column, value)])
    assert response.status_code == 422
    assert sum(quantities(postgres_database).values()) == 1


def test_empty_received_retains_raw_empty_and_falls_back_to_ordered(
    login_client, postgres_database
):
    client = login_client()
    archive, _, _ = imported(client, [detail("A", received_pn="B")])
    apply(client, preview(client, archive, [("备件明细", 2, 8, "")]))
    with postgres_database.sessions() as session:
        row = session.scalar(select(ImportRow))
        assert row.received_pn == "" and row.pn_norm == "A" and row.ordered_pn == "A"
        assert session.scalar(select(PN).where(PN.pn_norm == "A")).ordered_pns == ["A"]
    assert quantities(postgres_database)["A", "good"] == 1


def test_alias_points_to_confirmed_root_and_preview_stale_after_merge(
    login_client, postgres_database, storage
):
    client = login_client()
    archive, _, _ = imported(client, [detail("A", received_pn="B"), detail("C")])
    proposal = preview(client, archive, [("备件明细", 2, 8, "C")])
    with postgres_database.sessions.begin() as session:
        for job in session.scalars(select(AgentJob)):
            job.status = "done"
        ids = {pn.pn_norm: str(pn.id) for pn in session.scalars(select(PN))}
    pair = {"source_pn_id": ids["B"], "target_pn_id": ids["C"]}
    response = client.post("/api/alias-merges/preview", json=pair)
    assert response.status_code == 200, response.text
    response = client.post(
        "/api/alias-merges",
        json={
            **pair,
            "version_token": response.json()["version_token"],
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    assert process_one_merge(postgres_database.sessions, storage, FakeCloudImages(storage))
    assert (
        client.post(
            f"/api/collaboration/previews/{proposal.json()['preview_id']}/confirm"
        ).status_code
        == 409
    )
    # 实收原文仍为 B，人工 alias 明确指向 C；只换好坏件，不猜订单链。
    apply(client, preview(client, archive, [("备件明细", 2, 6, "坏件")]))
    assert quantities(postgres_database)["C", "bad"] == 1
    assert sheet(client, archive)["items"][1]["matched_pn"]["pn_norm"] == "C"


def test_stock_adjust_after_preview_rejects_every_cell_atomically(login_client, postgres_database):
    client = login_client()
    archive, _, _ = imported(client, [detail("A", received_pn="B")])
    proposal = preview(client, archive, [("备件明细", 2, 8, "NEW"), ("台账", 2, 3, "不可部分保存")])
    with postgres_database.sessions.begin() as session:
        sku = session.scalar(select(SKU).where(SKU.grade == "good"))
        sku.stock_revision += 1
    response = client.post(f"/api/collaboration/previews/{proposal.json()['preview_id']}/confirm")
    assert response.status_code == 409
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(WorkbookCellOverride)) == 0
        assert session.scalar(select(PN).where(PN.pn_norm == "NEW")) is None
    assert sum(quantities(postgres_database).values()) == 1


def test_pending_and_reverted_edits_do_not_reenter_inventory(login_client, postgres_database):
    client = login_client()
    archive, batch, _ = imported(client, [detail("A")], apply=False)
    apply(client, preview(client, archive, [("备件明细", 2, 8, "B"), ("备件明细", 2, 6, "坏件")]))
    assert quantities(postgres_database) == {}
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 200
    assert quantities(postgres_database)["B", "bad"] == 1
    assert (
        client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "撤销"}).status_code
        == 200
    )
    result = preview(client, archive, [("备件明细", 2, 8, "AFTER-REVERT")], revision=1)
    assert any("已撤销" in item for item in result.json()["notices"])
    apply(client, result)
    assert sum(quantities(postgres_database).values()) == 0
    with postgres_database.sessions() as session:
        assert session.scalar(select(PN).where(PN.pn_norm == "AFTER-REVERT")) is None


def test_concurrent_edit_and_duplicate_confirmation_are_serialized(
    login_client, postgres_database, users
):
    client = login_client()
    archive, _, _ = imported(client, [detail("A", received_pn="B")])
    proposals = [
        preview(client, archive, [("备件明细", 2, 8, name)]).json()["preview_id"]
        for name in ("NEW1", "NEW2")
    ]
    barrier = Barrier(2)

    def execute(identifier):
        with postgres_database.sessions() as session:
            barrier.wait()
            try:
                return confirm_edit(session, UUID(identifier), users["admin"].id)["status"]
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(execute, proposals))
    assert sorted(map(str, outcomes)) == ["409", "applied"]
    winner = proposals[outcomes.index("applied")]
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(execute, [winner, winner])) == ["applied", "applied"]
    assert sum(quantities(postgres_database).values()) == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 3
        assert session.scalar(select(WorkbookCollaboration.revision)) == 1


def test_padded_numeric_pn_gallery_and_all_fields_private(login_client, postgres_database, storage):
    client = login_client()

    def configure(book, sheet):
        sheet["H2"] = 42
        sheet["H2"].number_format = "000000"

    archive, _, _ = imported(client, [detail("A")], configure=configure)
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN))
        session.add(
            Image(
                pn_id=pn.id,
                file_no=1,
                filename="sample.png",
                oss_key="img/synthetic",
                thumb_key="img/thumb",
                width=8,
                height=8,
                bytes=20,
                content_type="image/png",
                sha256="a" * 64,
                source="upload",
                status="gallery",
                sort_order=0,
                is_defect=False,
                thumbnail_status="ready",
            )
        )
    row = sheet(client, archive)["items"][1]
    assert row["matched_pn"]["pn_norm"] == "000042"
    assert row["matched_pn"]["image_url"] and row["matched_pn"]["thumbnail_url"]
    staff = login_client("staff")
    for url in (
        "/api/collaboration/workbooks",
        f"/api/collaboration/workbooks/{archive['id']}/rows",
        f"/api/collaboration/workbooks/{archive['id']}/history",
    ):
        assert staff.get(url).status_code == 403
    assert (
        staff.post(
            f"/api/collaboration/workbooks/{archive['id']}/previews",
            json={
                "expected_revision": 0,
                "reason": "不允许",
                "changes": [{"row_id": row["id"], "column": 2, "value": "x"}],
            },
        ).status_code
        == 403
    )


def test_preview_expiry_scope_unknown_columns_and_no_changes(login_client, postgres_database):
    client = login_client()
    archive, _, _ = imported(client)
    proposal = preview(client, archive, [("备件明细", 2, 13, "新备注")])
    identifier = UUID(proposal.json()["preview_id"])
    with postgres_database.sessions.begin() as session:
        session.get(WorkbookEdit, identifier).expires_at = now_utc() - timedelta(seconds=1)
    assert client.post(f"/api/collaboration/previews/{identifier}/confirm").status_code == 409
    assert preview(client, archive, [("备件明细", 2, 14, "额外列")]).status_code == 422
    assert preview(client, archive, [("备件明细", 2, 13, "无表头保留")]).status_code == 422
    response = client.post(
        f"/api/collaboration/workbooks/{archive['id']}/previews",
        json={
            "expected_revision": 0,
            "reason": "错误原行",
            "changes": [{"row_id": str(uuid4()), "column": 1, "value": "x"}],
        },
    )
    assert response.status_code == 422


def test_numeric_boolean_change_retains_scalar_types_without_inventory_change(
    login_client,
    postgres_database,
):
    client = login_client()

    def configure(book, _sheet):
        book["台账"]["B2"], book["台账"]["C2"] = 1, 0

    archive, _, _ = imported(client, configure=configure)
    proposal = preview(client, archive, [("台账", 2, 2, True), ("台账", 2, 3, False)])
    assert proposal.status_code == 200, proposal.text
    assert not proposal.json()["stock_changes"]
    apply(client, proposal)
    cells = sheet(client, archive, "台账")["items"][1]["cells"]
    assert cells[1]["value"] is True and cells[2]["value"] is False
    assert cells[1]["original_value"] == 1 and cells[2]["original_value"] == 0
    assert cells[1]["data_type"] == cells[2]["data_type"] == "b"
    assert sum(quantities(postgres_database).values()) == 3


@pytest.mark.parametrize("value", [{"sql": "DELETE FROM pn"}, [1], "x\x00y", 10**400, float("nan")])
def test_unsupported_values_rejected_before_database(value):
    with pytest.raises(ValidationError):
        CellChange(row_id=uuid4(), column=1, value=value)
