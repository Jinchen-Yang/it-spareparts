"""D-36: Excel imports queue only the stable PN identities they create."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue
from time import monotonic, sleep

import pytest
from sqlalchemy import event, func, select, text

from app.db import SessionLocal
from app.etl import loader, pipeline
from app.models.catalog_delivery import CatalogDelivery
from app.models.dimensions import DimPart, PartAlias
from app.models.system import SysImportBatch
from app.services import catalog_delivery, master_edit
from tests import factories as f
from tests.test_sales_reconciliation_import import (
    LINE_ID, LINE_NO, _row, _second_line, _write_xlsx,
)


def test_excel_import_enqueues_only_new_pn_in_same_transaction(db, tmp_path):
    legacy = DimPart(pn_std="LEGACY-PN")
    db.add(legacy)
    db.commit()
    path = _write_xlsx(tmp_path / "catalog.xlsx", [
        _row(), _second_line(),  # 两行使用同一新 PN，投递只需一条。
        _row(**{LINE_ID: "LINE-3", LINE_NO: 3, "订单明细.产品名称": "LEGACY-PN"}),
    ])
    batch = pipeline.run_import(db, path, "catalog.xlsx")
    assert batch.status == "success"
    assert batch.report_json["new_parts"] == 2  # 报表计参与建档的型号，包含已有 PN。
    deliveries = select(DimPart.pn_std, CatalogDelivery.state).join(CatalogDelivery)
    assert db.execute(deliveries).all() == [("TEST-PN-1", "pending")]
    assert catalog_delivery.claim_one() is None
    db.rollback()
    assert db.scalars(select(DimPart.pn_std)).all() == ["LEGACY-PN"]
    assert db.execute(deliveries).all() == []

    pipeline.run_import(db, path, "catalog.xlsx")
    db.commit()
    claim = catalog_delivery.claim_one()
    assert claim is not None and catalog_delivery.acknowledge(claim, "applied")
    replay = pipeline.run_import(db, path, "catalog.xlsx", mode="upsert")
    assert replay.report_json["new_parts"] == 2
    db.commit()
    assert db.execute(deliveries).all() == [("TEST-PN-1", "succeeded")]
    assert db.scalar(select(CatalogDelivery.delivery_id)) == claim.delivery_id


@pytest.mark.parametrize("file_type", ["purchase", "inventory"])
def test_redirected_and_merged_pns_keep_legacy_delivery_history(db, file_type):
    target = DimPart(pn_std="TARGET")
    db.add(target)
    db.flush()
    db.add_all([
        DimPart(pn_std="MERGED", status="merged", merged_into_id=target.id),
        PartAlias(pn_raw="ALIAS", pn_std="TARGET", part_id=target.id, source="manual", status="active"),
    ])
    batch = SysImportBatch(filename="synthetic.xlsx", file_type=file_type, file_hash="synthetic")
    db.add(batch)
    db.flush()

    pns = ["MERGED", "ALIAS", "NEW"]
    if file_type == "inventory":
        source = f.inventory_result([f.inventory_row(f"I{i}", pn) for i, pn in enumerate(pns)])
    else:
        source = f.purchase_result({"O": f.purchase_head("O")}, [
            f.purchase_line("O", f"L{i}", pn) for i, pn in enumerate(pns)
        ])
    result = loader.load(db, source, batch.id, date(2026, 6, 1))
    db.commit()
    assert result["new_parts"] == 2
    assert db.scalars(select(DimPart.pn_std).join(CatalogDelivery)).all() == ["NEW"]


@pytest.mark.parametrize("commit_manual", [True, False])
def test_concurrent_manual_creation_and_import_queue_the_winning_identity(db, commit_manual):
    pn = "RACING-CATALOG-PN"
    manual = master_edit.create_part_in_transaction(
        db, pn_std=pn, description="人工描述", force=True,
    )
    started = Queue()

    def import_part():
        with SessionLocal() as other, other.begin():
            other.execute(text("SET LOCAL lock_timeout = '10s'"))
            started.put(other.scalar(text("SELECT pg_backend_pid()")))
            source = [{"pn_std": pn, "description": "导入描述", "unit": "件"}]
            return loader._upsert_parts(other, loader._merge_part_attrs(source, False), False)[pn]

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(import_part)
        try:
            pid = started.get(timeout=5)
            deadline = monotonic() + 5
            while not db.scalar(text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                                {"pid": pid}):
                assert monotonic() < deadline, "未观察到并发建档等待"
                sleep(0.01)
            if commit_manual:
                db.commit()
            else:
                db.rollback()
            imported_id = future.result(timeout=10)
        finally:
            db.rollback()

    [(part, queued_id)] = db.execute(select(DimPart, CatalogDelivery.part_id).join(CatalogDelivery))
    assert part.id == queued_id == imported_id
    assert (part.id == manual["id"]) == commit_manual
    assert part.description == ("人工描述" if commit_manual else "导入描述")
    assert part.unit == "件"


def test_new_pns_are_enqueued_in_batches(db):
    source = [{"pn_std": f"BULK-{i}"} for i in range(loader._CHUNK + 1)]
    attrs = loader._merge_part_attrs(source, False)
    inserts = []
    connection = db.connection()

    def count_queue_inserts(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO catalog_delivery "):
            inserts.append(1)

    event.listen(connection, "before_cursor_execute", count_queue_inserts)
    try:
        ids = loader._upsert_parts(db, attrs, False)
    finally:
        event.remove(connection, "before_cursor_execute", count_queue_inserts)
    assert set(ids) == set(attrs)
    assert db.scalar(select(func.count()).select_from(CatalogDelivery)) == len(attrs)
    assert len(inserts) == 2


def test_rename_after_insert_conflict_requests_retry_and_follows_alias(db):
    from app.services import part_rename

    legacy = DimPart(pn_std="OLD-PN")
    db.add(legacy)
    db.commit()
    part_id = legacy.id
    source = [{"pn_std": "OLD-PN", "pn_raw": "OLD-PN"}]
    connection = db.connection()

    def rename_after_conflict(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO dim_part "):
            with SessionLocal() as editor:
                editor.execute(text("SET LOCAL lock_timeout = '3s'"))
                part_rename.rename_part(editor, part_id, "NEW-NAME", "规范名称", "test")

    event.listen(connection, "after_cursor_execute", rename_after_conflict)
    try:
        with pytest.raises(loader.ImportConcurrencyConflict):
            loader._resolve_line_parts(db, source, False)
    finally:
        event.remove(connection, "after_cursor_execute", rename_after_conflict)
        db.rollback()

    resolution, _ = loader._resolve_line_parts(db, source, False)
    assert resolution["OLD-PN"] == (part_id, "NEW-NAME")
    assert db.scalar(select(func.count()).select_from(CatalogDelivery)) == 0
