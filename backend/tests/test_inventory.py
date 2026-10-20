"""使用规范行 stub 测试真实 PostgreSQL 数量账，不猜真实 Excel 列名。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import UUID

import httpx
import pytest
from catalog_test_helpers import edit_pn
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select

from app.inventory_schemas import NormalizedImportRow
from app.models import SKU, ImportBatch, ImportRow, StockTxn
from app.services.import_adapter import UnconfiguredImportAdapter, get_import_adapter
from app.services.inventory import adjust_stock, apply_opening, confirm_import
from app.services.price_reference import HttpPriceReferenceProvider


@pytest.mark.parametrize("upstream_status", [409, 302, 401, 404, 422, 429, 500, 503])
def test_price_ref_preserves_ambiguous_pn_and_maps_other_upstream_errors(
    upstream_status, login_client, test_app
):
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text

    def handler(request):
        assert request.method == "GET"
        assert request.url.params["pn"] == "DEMO-PN"
        return httpx.Response(upstream_status, text="上游私有错误详情")

    test_app.state.price_provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(handler),
    )
    for caller in (admin, login_client("staff")):
        result = caller.get(f"/api/pn/{created.json()['id']}/price-ref")
        expected_status = 409 if upstream_status == 409 else 503
        assert result.status_code == expected_status, result.text
        assert result.json() == {
            "detail": (
                "该 PN 在主数据库中对应多个型号，无法给出参考价"
                if upstream_status == 409
                else "参考价只读数据源未配置或暂不可用；参考价不等于定价"
            )
        }
        assert result.headers["Cache-Control"] == "no-store, private"


class FixtureAdapter:
    version = "recorded-test-v1"
    configured = True

    def __init__(self, rows=None):
        self.rows = rows or [
            dict(row_number=2, pn="demo‑pn", grade="good", sn="SN-A"),
            dict(row_number=3, pn="DEMO-PN", grade="good", sn="SN-A"),
            dict(row_number=4, pn="DEMO-PN", grade="good"),
            dict(row_number=5, pn="DEMO-PN", grade="bad", source_company="样例来源"),
        ]

    def parse(self, content, filename):
        return self.rows


def preview(client, test_app, rows=None, content=b"recorded excel bytes"):
    test_app.dependency_overrides[get_import_adapter] = lambda: FixtureAdapter(rows)
    response = client.post(
        "/api/imports/preview?filename=sample.xlsx",
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def sku_for(client, grade="good"):
    response = client.get("/api/pn/lookup?raw=DEMO-PN")
    assert response.status_code == 200, response.text
    return next(s for s in response.json()["skus"] if s["grade"] == grade)


def test_unconfigured_excel_cannot_preview_or_write(login_client, postgres_database, test_app):
    test_app.dependency_overrides[get_import_adapter] = UnconfiguredImportAdapter
    client = login_client("staff")
    assert client.get("/api/imports/config").json()["configured"] is False
    response = client.post("/api/imports/preview?filename=sample.xlsx", content=b"anything")
    assert response.status_code == 503
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ImportBatch)) == 0
        assert db.scalar(select(func.count()).select_from(StockTxn)) == 0


def test_import_each_row_counts_including_empty_or_repeated_sn(
    login_client, test_app, postgres_database
):
    client = login_client("staff")
    batch = preview(client, test_app)
    assert [{key: row[key] for key in ("pn", "grade", "quantity")} for row in batch["summary"]] == [
        dict(pn="DEMO-PN", grade="bad", quantity=1),
        dict(pn="DEMO-PN", grade="good", quantity=3),
    ]
    assert "SN-A" not in str(batch)
    assert client.get("/api/pn/lookup?raw=DEMO-PN").status_code == 404
    for _ in range(2):
        result = client.post(f"/api/imports/{batch['id']}/confirm")
        assert result.status_code == 200, result.text
    sku = sku_for(client)
    assert sku["qty_on_hand"] == 3
    assert sku_for(client, "bad")["qty_on_hand"] == 1
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(StockTxn)) == 4
        rows = db.scalars(select(ImportRow)).all()
        assert sum(row.sn == "SN-A" for row in rows) == 2
        assert all(row.sku_id for row in rows)
    ledger = client.get(f"/api/sku/{sku['id']}/ledger").json()
    assert ledger["total"] == 3
    assert all("sn" not in row and "origin" not in row for row in ledger["items"])
    assert "SN-A" not in client.get("/api/exports/products.csv").text
    assert (
        client.post(
            "/api/imports/preview?filename=renamed.xlsx", content=b"recorded excel bytes"
        ).status_code
        == 409
    )


def test_revert_atomic_if_one_sku_insufficient_and_idempotent(
    login_client, test_app, postgres_database
):
    client = login_client()
    batch = preview(client, test_app)
    client.post(f"/api/imports/{batch['id']}/confirm")
    sku = sku_for(client)
    response = client.post(
        f"/api/sku/{sku['id']}/adjust",
        json=dict(quantity=2, expected_revision=sku["stock_revision"], reason="盘点少一件"),
    )
    assert response.status_code == 200, response.text
    response = client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "撤销误导入"})
    assert response.status_code == 409
    assert sku_for(client)["qty_on_hand"] == 2
    assert sku_for(client, "bad")["qty_on_hand"] == 1
    sku = sku_for(client)
    client.post(
        f"/api/sku/{sku['id']}/adjust",
        json=dict(quantity=3, expected_revision=sku["stock_revision"], reason="补核盘点"),
    )
    for _ in range(2):
        assert (
            client.post(
                f"/api/imports/{batch['id']}/revert", json={"reason": "撤销误导入"}
            ).status_code
            == 200
        )
    assert sku_for(client)["qty_on_hand"] == 0
    assert sku_for(client, "bad")["qty_on_hand"] == 0
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 409
    with postgres_database.sessions() as db:
        assert (
            db.scalar(select(func.count()).select_from(StockTxn).where(StockTxn.kind == "revert"))
            == 2
        )


def test_count_requires_reason_revision_and_allows_any_staff(login_client, test_app):
    client = login_client("staff")
    batch = preview(client, test_app)
    client.post(f"/api/imports/{batch['id']}/confirm")
    sku = sku_for(client)
    endpoint = f"/api/sku/{sku['id']}/adjust"
    original = dict(quantity=10, expected_revision=sku["stock_revision"], reason="复核实物")
    assert client.post(endpoint, json=original).status_code == 200
    assert client.post(endpoint, json=original).status_code == 409
    for updates in [dict(reason=" "), dict(quantity=-1), dict(quantity=True), dict(sn="X")]:
        assert client.post(endpoint, json=original | updates).status_code == 422


def test_concurrent_confirmation_increments_once(login_client, test_app, postgres_database, users):
    client = login_client()
    batch = preview(client, test_app)
    barrier = Barrier(2)

    def apply():
        with postgres_database.sessions() as db:
            barrier.wait()
            return confirm_import(db, batch_id=UUID(batch["id"]), actor_id=users["admin"].id).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: apply(), range(2)))
    assert results == ["applied", "applied"]
    assert sku_for(client)["qty_on_hand"] == 3


def test_concurrent_adjustment_only_one_revision_wins(
    login_client, test_app, postgres_database, users
):
    client = login_client()
    batch = preview(client, test_app)
    client.post(f"/api/imports/{batch['id']}/confirm")
    sku = sku_for(client)
    barrier = Barrier(2)

    def change():
        with postgres_database.sessions() as db:
            barrier.wait()
            try:
                adjust_stock(
                    db,
                    sku_id=UUID(sku["id"]),
                    quantity=4,
                    expected_revision=sku["stock_revision"],
                    reason="复核",
                    actor_id=users["staff"].id,
                )
                return 200
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: change(), range(2))) == [200, 409]
    assert sku_for(client)["qty_on_hand"] == 4


def test_opening_zero_and_duplicate_are_audited_without_overwrite(
    login_client, postgres_database, users
):
    client = login_client()
    pn = client.post("/api/pn", json={"pn_display": "DEMO-PN"}).json()
    sku = next(s for s in pn["skus"] if s["grade"] == "bad")

    def opening(quantity, source):
        with postgres_database.sessions() as db:
            txn = apply_opening(
                db,
                sku_id=UUID(sku["id"]),
                quantity=quantity,
                external_reference=source,
                actor_id=users["admin"].id,
                reason="旧系统迁移期初",
            )
            db.commit()
            return txn.id

    assert opening(0, "legacy:0") == opening(0, "legacy:0")
    assert opening(7, "legacy:1") == opening(7, "legacy:1")
    assert sku_for(client, "bad")["qty_on_hand"] == 7
    with pytest.raises(HTTPException):
        opening(8, "legacy:1")
    with pytest.raises(ValueError):
        opening(-1, "legacy:2")


@pytest.mark.parametrize(
    "extra",
    [
        dict(qty=5),
        dict(row_number=True),
        dict(pn=" "),
        dict(occurred_at=datetime(2026, 10, 11)),
        dict(grade="repair"),
    ],
)
def test_normalized_contract_rejects_unmapped_or_invalid_fields(extra):
    with pytest.raises(ValidationError):
        NormalizedImportRow.model_validate(dict(row_number=2, pn="demo-pn") | extra)


def test_normalized_contract_blank_sn_and_aware_time():
    row = NormalizedImportRow(row_number=2, pn="demo‑pn", sn="  ", occurred_at=datetime.now(UTC))
    assert row.pn == "DEMO-PN" and row.sn is None and row.grade == "bad"


def test_duplicate_row_numbers_fail_without_partial_preview(
    login_client, test_app, postgres_database
):
    client = login_client()
    test_app.dependency_overrides[get_import_adapter] = lambda: FixtureAdapter(
        [dict(row_number=1, pn="A"), dict(row_number=1, pn="A")]
    )
    result = client.post("/api/imports/preview?filename=file.xlsx", content=b"rows")
    assert result.status_code == 422
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ImportBatch)) == 0


def test_exports_formula_escape_filters_and_no_sn(login_client, postgres_database):
    client = login_client()
    pn = client.post("/api/pn", json={"pn_display": "=FORMULA"}).json()
    response = client.get("/api/exports/pending-pn.csv")
    assert response.status_code == 200
    assert "'=FORMULA" in response.text
    edit_pn(client, f"/api/pn/{pn['id']}", json={"brand": "测试"})
    assert "FORMULA" in client.get("/api/exports/pending-pn.csv").text
    edit_pn(
        client,
        f"/api/pn/{pn['id']}",
        json={
            "category_major": "其他备件",
            "summary": "完整商品资料",
            "skus": [
                {"grade": grade, "title": "标题", "description": "描述"}
                for grade in ("good", "bad")
            ],
        },
    )
    assert "FORMULA" not in client.get("/api/exports/pending-pn.csv").text
    assert "SN" not in response.text
    assert client.get(f"/api/pn/{pn['id']}/price-ref").status_code == 503


def test_auth_and_csrf_still_required(client, login_client):
    assert client.get("/api/imports/config").status_code == 401
    assert client.get("/api/exports/stock.csv").status_code == 401
    client = login_client()
    client.headers.pop("X-CSRF-Token")
    assert (
        client.post("/api/imports/preview?filename=test.xlsx", content=b"test").status_code == 403
    )


def test_two_batches_same_pn_concurrent_create_and_apply(
    login_client, test_app, postgres_database, users
):
    client = login_client()
    batches = [preview(client, test_app, content=f"file-{n}".encode()) for n in range(2)]
    barrier = Barrier(2)

    def apply(batch):
        with postgres_database.sessions() as db:
            barrier.wait()
            return confirm_import(db, batch_id=UUID(batch["id"]), actor_id=users["admin"].id).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(apply, batches)) == ["applied", "applied"]
    assert sku_for(client)["qty_on_hand"] == 6
    assert sku_for(client, "bad")["qty_on_hand"] == 2


def test_two_reverts_competing_for_same_balance_cannot_go_negative(
    login_client, test_app, postgres_database, users
):
    from app.services.inventory import revert_import

    client = login_client()
    batches = [preview(client, test_app, content=f"file-{n}".encode()) for n in range(2)]
    for batch in batches:
        client.post(f"/api/imports/{batch['id']}/confirm")
    sku = sku_for(client)
    client.post(
        f"/api/sku/{sku['id']}/adjust",
        json=dict(quantity=3, expected_revision=sku["stock_revision"], reason="实物盘点只剩三件"),
    )
    barrier = Barrier(2)

    def revert(batch):
        with postgres_database.sessions() as db:
            barrier.wait()
            try:
                revert_import(
                    db, batch_id=UUID(batch["id"]), actor_id=users["admin"].id, reason="撤销导入"
                )
                return 200
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(revert, batches)) == [200, 409]
    assert sku_for(client)["qty_on_hand"] == 0
    assert sku_for(client, "bad")["qty_on_hand"] == 1


def test_opening_participates_in_callers_transaction(login_client, postgres_database, users):
    client = login_client()
    client.post("/api/pn", json={"pn_display": "DEMO-PN"})
    sku = sku_for(client, "bad")
    with postgres_database.sessions() as db:
        apply_opening(
            db,
            sku_id=UUID(sku["id"]),
            quantity=7,
            external_reference="legacy:abort",
            actor_id=users["admin"].id,
            reason="期初",
        )
        db.rollback()
    assert sku_for(client, "bad")["qty_on_hand"] == 0
    with postgres_database.sessions() as db:
        assert (
            db.scalar(select(StockTxn).where(StockTxn.external_reference == "legacy:abort")) is None
        )


def test_product_export_uses_common_main_image_even_for_bad_grade(
    login_client, postgres_database, test_app
):
    from app.models import Image
    from app.services.gallery import get_storage
    from app.services.storage import MemoryStorage

    storage = MemoryStorage()
    test_app.dependency_overrides[get_storage] = lambda: storage
    client = login_client()
    pn = client.post("/api/pn", json={"pn_display": "MAIN-PN"}).json()
    with postgres_database.sessions() as database:
        for order, name, defect in [(0, "defect.jpg", True), (1, "common.jpg", False)]:
            database.add(
                Image(
                    pn_id=UUID(pn["id"]),
                    oss_key=name,
                    file_no=order + 1,
                    filename=name,
                    width=1,
                    height=1,
                    bytes=1,
                    content_type="image/jpeg",
                    sha256=str(order) * 64,
                    source="upload",
                    status="gallery",
                    sort_order=order,
                    is_defect=defect,
                )
            )
        database.commit()
    exported = client.get("/api/exports/products.csv")
    assert exported.status_code == 200, exported.text
    assert exported.text.count("common.jpg") == 2
    assert "defect.jpg" not in exported.text


def test_new_pn_hook_runs_once_for_new_pn_in_confirm_transaction(
    login_client, test_app, postgres_database, users
):
    client = login_client()
    client.post("/api/pn", json={"pn_display": "EXISTING"})
    batch = preview(
        client,
        test_app,
        rows=[
            dict(row_number=1, pn="EXISTING"),
            dict(row_number=2, pn="NEW-PN"),
            dict(row_number=3, pn="NEW-PN"),
        ],
    )
    calls = []

    def on_created(database, pn):
        assert database.scalar(select(func.count()).select_from(SKU).where(SKU.pn_id == pn.id)) == 2
        calls.append(pn.pn_norm)

    for _ in range(2):
        with postgres_database.sessions() as database:
            confirm_import(
                database,
                batch_id=UUID(batch["id"]),
                actor_id=users["admin"].id,
                on_pn_created=on_created,
            )
    assert calls == ["NEW-PN"]


def test_new_pn_hook_failure_rolls_back_entire_confirm(
    login_client, test_app, postgres_database, users
):
    client = login_client()
    batch = preview(client, test_app)

    def fail(_database, _pn):
        raise RuntimeError("模拟后台任务入队失败")

    with pytest.raises(RuntimeError), postgres_database.sessions() as database:
        confirm_import(
            database, batch_id=UUID(batch["id"]), actor_id=users["admin"].id, on_pn_created=fail
        )
    assert client.get(f"/api/imports/{batch['id']}").json()["status"] == "previewed"
    assert client.get("/api/pn/lookup?raw=DEMO-PN").status_code == 404
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(StockTxn)) == 0


def test_stock_export_does_not_load_photo_rows(login_client, postgres_database):
    from sqlalchemy import event

    client = login_client()
    client.post("/api/pn", json={"pn_display": "EXPORT-BOUNDED"})
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(postgres_database.engine, "before_cursor_execute", capture)
    try:
        for kind in ["stock", "pending-pn"]:
            assert client.get(f"/api/exports/{kind}.csv").status_code == 200
        assert not any("FROM image" in sql for sql in statements)
        statements.clear()
        assert client.get("/api/exports/products.csv").status_code == 200
        photo_queries = [sql for sql in statements if "FROM image" in sql]
        assert len(photo_queries) == 1 and "row_number() OVER" in photo_queries[0]
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", capture)


@pytest.mark.parametrize("different_skus", [False, True])
def test_concurrent_opening_external_reference_is_exactly_once(
    login_client, postgres_database, users, different_skus
):
    client = login_client()
    a = client.post("/api/pn", json={"pn_display": "OPENING-A"}).json()
    b = client.post("/api/pn", json={"pn_display": "OPENING-B"}).json()
    sku_a = next(sku for sku in a["skus"] if sku["grade"] == "bad")["id"]
    sku_b = next(sku for sku in b["skus"] if sku["grade"] == "bad")["id"]
    ids = [sku_a, sku_b if different_skus else sku_a]
    barrier = Barrier(2)

    def opening(sku_id):
        with postgres_database.sessions() as database:
            barrier.wait()
            try:
                txn = apply_opening(
                    database,
                    sku_id=UUID(sku_id),
                    quantity=4,
                    external_reference="legacy:concurrent:account",
                    actor_id=users["admin"].id,
                    reason="旧系统期初",
                )
                database.commit()
                return str(txn.id)
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(opening, ids))
    if different_skus:
        assert sum(value == 409 for value in result) == 1
    else:
        assert result[0] == result[1] and result[0] != 409
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.sum(SKU.qty_on_hand))) == 4
        assert (
            database.scalar(
                select(func.count()).select_from(StockTxn).where(StockTxn.kind == "opening")
            )
            == 1
        )


def test_confirm_api_never_queues_research_and_keeps_source_notes(
    login_client, test_app, postgres_database
):
    from app.models import PN, AgentJob

    client = login_client()
    existing = client.post("/api/pn", json={"pn_display": "EXISTING", "brand": "人工品牌"}).json()
    batch = preview(
        client,
        test_app,
        rows=[
            dict(row_number=1, pn="EXISTING", description="回收记录"),
            dict(row_number=2, pn="NEW-PN", description="仅为源表附记"),
            dict(row_number=3, pn="NEW-PN"),
        ],
    )
    with postgres_database.sessions() as database:
        before = database.scalar(select(func.count()).select_from(AgentJob))
    for _ in range(2):
        response = client.post(f"/api/imports/{batch['id']}/confirm")
        assert response.status_code == 200, response.text
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(AgentJob)) == before
        pn = database.scalar(select(PN).where(PN.pn_norm == "NEW-PN"))
        job = database.scalar(select(AgentJob).where(AgentJob.pn_id == pn.id))
        assert job is None
        assert len(pn.skus) == 2 and sum(sku.qty_on_hand for sku in pn.skus) == 2
        assert pn.summary == "仅为源表附记" and all(sku.description == "" for sku in pn.skus)
        assert database.get(PN, UUID(existing["id"])).ai_field_revisions["brand"] > 0
        notes = database.scalars(select(ImportRow.description)).all()
        assert "仅为源表附记" in notes


def test_research_outage_does_not_block_confirm_quantity_and_new_pn(
    login_client, test_app, postgres_database, monkeypatch
):
    from app.agents import jobs
    from app.models import AgentJob

    client = login_client()
    batch = preview(client, test_app)

    def unavailable(session, pn):
        raise HTTPException(503, "模拟补全入队失败")

    monkeypatch.setattr(jobs, "enqueue_research", unavailable)
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 200
    assert client.get(f"/api/imports/{batch['id']}").json()["status"] == "applied"
    assert client.get("/api/pn/lookup?raw=DEMO-PN").status_code == 200
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(StockTxn)) > 0
        assert database.scalar(select(func.count()).select_from(AgentJob)) == 0
