"""完整留档、方向归属和重归属撤销：仅使用合成工作簿。"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from catalog_test_helpers import edit_pn
from sqlalchemy import func, select
from test_project_ledger import detail, rewrite_xml, workbook_bytes

from app.inventory_models import WorkbookArchive, WorkbookArchiveRow
from app.inventory_schemas import NormalizedImportRow
from app.models import PN, SKU, AgentJob, ImportBatch, ImportRow, StockTxn
from app.services.inventory import confirm_import, preview_import, revert_import
from app.services.project_ledger import ProjectLedgerImportAdapter
from app.services.receipt_backfill import backfill_receipts
from app.services.workbook_archive import parse_workbook_archive


def directions():
    return [
        detail("A", received_pn="B"),
        detail("C", received_pn="B"),
        detail("B", received_pn="A"),
        detail("D"),
    ]


def test_archive_all_sheets_unknown_columns_formula_cached_value_and_format():
    def configure(book, sheet):
        sheet["M2"] = "未命名原字段"
        sheet["I2"] = "=1+1"
        sheet["D2"] = 42
        sheet["D2"].number_format = "00000"
        book.create_sheet("台账").append(["PRIVATE-CONTRACT", "原始汇总"])
        sheet.append([None] * 9 + ["跳过行原信息"])

    content = workbook_bytes([detail()], configure)
    content = rewrite_xml(content, lambda x: x.replace(b"<f>1+1</f><v />", b"<f>1+1</f><v>2</v>"))
    sheets, rows = parse_workbook_archive(content, "test.xlsx")
    assert [sheet["name"] for sheet in sheets] == ["备件明细", "台账"]
    values = {
        (row["sheet_name"], cell["coordinate"]): cell for row in rows for cell in row["cells"]
    }
    assert values["备件明细", "M2"]["header"] is None
    assert values["备件明细", "I2"]["formula"] == "=1+1"
    assert values["备件明细", "I2"]["cached_value"] == 2
    assert values["备件明细", "D2"]["number_format"] == "00000"
    assert values["备件明细", "D2"]["value"] == 42
    assert values["备件明细", "J3"]["value"] == "跳过行原信息"
    assert values["台账", "A1"]["value"] == "PRIVATE-CONTRACT"


def test_valid_business_error_keeps_private_archive_and_corrupt_file_does_not(
    login_client, postgres_database
):
    staff, admin = login_client("staff"), login_client()
    content = workbook_bytes([detail(grade="无效好坏件")])
    for _ in range(2):
        result = staff.post("/api/imports/preview?filename=invalid.xlsx", content=content)
        assert result.status_code == 422
    assert staff.get("/api/import-archives").status_code == 403
    archives = admin.get("/api/import-archives").json()
    assert archives["total"] == 1
    archive = archives["items"][0]
    assert archive["status"] == "rejected" and archive["batch_id"] is None
    raw = admin.get(f"/api/import-archives/{archive['id']}/raw-rows").json()
    assert raw["total"] == 2 and "cells" in raw["items"][0]
    assert (
        staff.post("/api/imports/preview?filename=corrupt.xlsx", content=b"not zip").status_code
        == 422
    )
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ImportBatch)) == 0
        assert db.scalar(select(func.count()).select_from(WorkbookArchive)) == 1
        assert db.scalar(select(WorkbookArchive.content)) == content


def test_received_direction_preview_confirm_and_archive(login_client, postgres_database):
    client = login_client()
    result = client.post(
        "/api/imports/preview?filename=receipt.xlsx", content=workbook_bytes(directions())
    )
    assert result.status_code == 201, result.text
    batch = result.json()
    b_summary = next(row for row in batch["summary"] if row["pn"] == "B")
    assert b_summary["quantity"] == 2 and b_summary["ordered_pns"] == ["A", "C"]
    assert b_summary["description"] == "测试描述"
    assert next(row for row in batch["summary"] if row["pn"] == "D")["missing_received_count"] == 1
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 200
    raw = client.get(f"/api/imports/{batch['id']}/raw-rows", params={"page_size": 2}).json()
    assert raw["total"] == 5 and len(raw["items"]) == 2
    with postgres_database.sessions() as db:
        assert dict(
            db.execute(
                select(PN.pn_norm, SKU.qty_on_hand).join(SKU).where(SKU.grade == "good")
            ).all()
        ) == {"A": 1, "B": 2, "D": 1}
        assert (
            db.scalar(select(func.count()).select_from(PN).where(PN.merged_into_id.is_not(None)))
            == 0
        )
        assert {row.pn_norm for row in db.scalars(select(ImportRow))} == {"A", "B", "D"}
        assert db.scalar(select(func.count()).select_from(WorkbookArchiveRow)) == 5


class LegacyAdapter:
    version = "fixture-v1"
    configured = True

    def parse(self, content, filename):
        rows = ProjectLedgerImportAdapter().parse(content, filename).rows
        return [
            NormalizedImportRow.model_validate(
                {**row.model_dump(), "pn": row.ordered_pn, "ordered_pn": "", "received_pn": ""}
            )
            for row in rows
        ]


def make_legacy(db, content, actor_id):
    batch = preview_import(
        db, content=content, filename="legacy.xlsx", actor_id=actor_id, adapter=LegacyAdapter()
    )
    confirm_import(db, batch_id=batch.id, actor_id=actor_id)
    batch.adapter_version = "project-ledger-v2"
    db.commit()
    return batch


def test_backfill_preserves_original_in_counts_idempotency_and_revert(postgres_database, users):
    content = workbook_bytes(directions())
    actor = users["admin"].id
    with postgres_database.sessions() as db:
        batch = make_legacy(db, content, actor)
        before = {txn.id: (txn.sku_id, txn.qty) for txn in db.scalars(select(StockTxn))}
        c_pn = db.scalar(select(PN).where(PN.pn_norm == "C"))
        old_job = AgentJob(kind="research", pn_id=c_pn.id)
        db.add(old_job)
        db.commit()
        report = backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor)
        assert report["changed_rows"] == 3
        assert db.get(ImportBatch, batch.id).receipt_backfilled_at is None
        report = backfill_receipts(
            db, batch_id=batch.id, content=content, actor_id=actor, apply=True
        )
        db.commit()
        assert report["inactive_pns"] == 1
        assert old_job.status == "cancelled"
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 4
        assert dict(
            db.execute(
                select(PN.pn_norm, SKU.qty_on_hand).join(SKU).where(SKU.grade == "good")
            ).all()
        ) == {"A": 1, "B": 2, "C": 0, "D": 1}
        assert db.scalar(select(PN.catalog_active).where(PN.pn_norm == "C")) is False
        assert {
            txn.id: (txn.sku_id, txn.qty)
            for txn in db.scalars(select(StockTxn).where(StockTxn.kind == "in"))
        } == before
        assert Counter(txn.kind for txn in db.scalars(select(StockTxn))) == {
            "in": 4,
            "reassign_out": 3,
            "reassign_in": 3,
        }
        assert (
            backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor, apply=True)[
                "already_applied"
            ]
            is True
        )
        assert db.scalar(select(func.count()).select_from(StockTxn)) == 10
        assert batch.original_summary != batch.summary
        revert_import(db, batch_id=batch.id, actor_id=actor, reason="验证重归属后整批撤销")
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 0
        assert db.scalar(select(func.sum(StockTxn.qty))) == 0
        # 历史订单编号以后真正实收时恢复为独立商品。
        revived = preview_import(
            db,
            content=workbook_bytes([detail("E", received_pn="C")]),
            filename="new.xlsx",
            actor_id=actor,
            adapter=ProjectLedgerImportAdapter(),
        )
        from app.agents.jobs import enqueue_research

        confirm_import(db, batch_id=revived.id, actor_id=actor, on_pn_created=enqueue_research)
        assert (
            db.scalar(
                select(func.count())
                .select_from(AgentJob)
                .where(AgentJob.pn_id == c_pn.id, AgentJob.status == "queued")
            )
            == 1
        )
        assert db.scalar(select(PN.catalog_active).where(PN.pn_norm == "C")) is True


def test_backfill_mismatch_or_insufficient_stock_rolls_back(postgres_database, users):
    content = workbook_bytes(directions())
    actor = users["admin"].id
    with postgres_database.sessions() as db:
        batch = make_legacy(db, content, actor)
        with pytest.raises(ValueError, match="指纹"):
            backfill_receipts(
                db, batch_id=batch.id, content=content + b"x", actor_id=actor, apply=True
            )
        row = db.scalar(select(ImportRow).where(ImportRow.pn_norm == "C"))
        row.description = "改变"
        db.commit()
        with pytest.raises(ValueError, match="不一致"):
            backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor, apply=True)
        db.rollback()
        row.description = "测试描述"
        db.get(SKU, row.sku_id).qty_on_hand = 0
        db.commit()
        with pytest.raises(ValueError, match="源库存不足"):
            backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor, apply=True)
        db.rollback()
        assert db.scalar(select(func.count()).select_from(StockTxn)) == 4
        assert db.scalar(select(func.count()).select_from(WorkbookArchive)) == 0
        assert db.get(ImportBatch, batch.id).receipt_backfilled_at is None


def test_concurrent_backfill_is_applied_once(postgres_database, users):
    content, actor = workbook_bytes(directions()), users["admin"].id
    with postgres_database.sessions() as db:
        batch_id = make_legacy(db, content, actor).id
    barrier = Barrier(2)

    def apply():
        with postgres_database.sessions() as db:
            barrier.wait()
            result = backfill_receipts(
                db, batch_id=batch_id, content=content, actor_id=actor, apply=True
            )
            db.commit()
            return result["already_applied"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: apply(), range(2))) == [False, True]
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 4
        assert db.scalar(select(func.count()).select_from(StockTxn)) == 10


def test_archive_blocks_destructive_schema_downgrade(postgres_database, users):
    from alembic import command
    from sqlalchemy.exc import DBAPIError
    from test_import_skip_migration import migration_config

    with postgres_database.sessions() as db:
        preview_import(
            db,
            content=workbook_bytes(directions()),
            filename="kept.xlsx",
            actor_id=users["admin"].id,
            adapter=ProjectLedgerImportAdapter(),
        )
    with postgres_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match="不能降级删除审计数据"):
            command.downgrade(migration_config(connection), "0009_import_skipped_rows")
        connection.rollback()
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(WorkbookArchive)) == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_backfill_multiple_batches_and_independent_reversal(postgres_database, users, reverse):
    actor = users["admin"].id
    first_content = workbook_bytes(
        [detail("A", received_pn="B"), detail("C", received_pn="B"), detail("D")]
    )
    second_content = workbook_bytes(
        [detail("B", received_pn="A"), detail("E", grade="坏件", received_pn="C")]
    )
    with postgres_database.sessions() as db:
        batches = [
            (make_legacy(db, first_content, actor), first_content),
            (make_legacy(db, second_content, actor), second_content),
        ]
        for batch, content in reversed(batches) if reverse else batches:
            backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor, apply=True)
            db.commit()
        assert dict(
            db.execute(
                select(PN.pn_norm, SKU.qty_on_hand).join(SKU).where(SKU.grade == "good")
            ).all()
        ) == {"A": 1, "B": 2, "C": 0, "D": 1, "E": 0}
        assert (
            db.scalar(select(SKU.qty_on_hand).join(PN).where(PN.pn_norm == "C", SKU.grade == "bad"))
            == 1
        )
        assert {pn.pn_norm for pn in db.scalars(select(PN).where(PN.catalog_active.is_(True)))} == {
            "A",
            "B",
            "C",
            "D",
        }
        assert db.scalar(select(func.count()).select_from(WorkbookArchive)) == 2
        assert all(row.sn is None for row in db.scalars(select(ImportRow)))
        revert_import(db, batch_id=batches[0][0].id, actor_id=actor, reason="仅撤销第一批")
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 2
        revert_import(db, batch_id=batches[1][0].id, actor_id=actor, reason="再撤销第二批")
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 0


def test_backfill_rejects_corrupted_original_transaction(postgres_database, users):
    actor, content = users["admin"].id, workbook_bytes(directions())
    with postgres_database.sessions() as db:
        batch = make_legacy(db, content, actor)
        db.scalar(select(StockTxn).where(StockTxn.batch_id == batch.id)).qty = 2
        db.commit()
        with pytest.raises(ValueError, match="入库流水与明细不一致"):
            backfill_receipts(db, batch_id=batch.id, content=content, actor_id=actor, apply=True)
        db.rollback()
        assert db.get(ImportBatch, batch.id).receipt_backfilled_at is None


def test_only_valid_receipt_reactivates_inactive_pn(login_client, postgres_database):
    from uuid import UUID

    client = login_client()
    created = client.post("/api/pn", json={"pn_display": "RECEIVED-AGAIN"}).json()
    pn_id = created["id"]
    sku = next(item for item in created["skus"] if item["grade"] == "good")
    with postgres_database.sessions.begin() as db:
        db.get(PN, UUID(pn_id)).catalog_active = False
    assert (
        edit_pn(client, f"/api/pn/{pn_id}", json={"summary": "普通编辑不能恢复"}).status_code == 409
    )
    assert (
        client.post(
            f"/api/sku/{sku['id']}/adjust",
            json={
                "quantity": 1,
                "expected_revision": sku["stock_revision"],
                "reason": "普通盘点不能恢复",
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/uploads/sign",
            json={
                "pn_id": pn_id,
                "filename": "inactive.png",
                "bytes": 1,
                "content_type": "image/png",
            },
        ).status_code
        == 409
    )
    with postgres_database.sessions() as db:
        assert db.get(PN, UUID(pn_id)).catalog_active is False
    content = workbook_bytes([detail("ORDER-NEW", received_pn="RECEIVED-AGAIN")])
    preview = client.post("/api/imports/preview?filename=reactivate.xlsx", content=content)
    assert preview.status_code == 201, preview.text
    confirmed = client.post(f"/api/imports/{preview.json()['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    with postgres_database.sessions() as db:
        assert db.get(PN, UUID(pn_id)).catalog_active is True
        assert db.get(SKU, UUID(sku["id"])).qty_on_hand == 1
