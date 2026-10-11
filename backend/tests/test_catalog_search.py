"""真实 PostgreSQL 上验证实收商品检索、方向明细和来源隐私边界。"""

from collections import Counter

from sqlalchemy import select
from test_project_ledger import detail, workbook_bytes

from app.models import PN, SKU
from app.services.catalog import refresh_search_text
from app.services.catalog_search import _wildcard_match, matched_orders


def _create(client, pn, **fields):
    response = client.post("/api/pn", json={"pn_display": pn, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def _suggest(client, q):
    response = client.get("/api/pn/suggest", params={"q": q})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _list(client, q):
    response = client.get("/api/pn", params={"q": q})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _import(client, rows, name="received.xlsx", configure=None):
    response = client.post(
        "/api/imports/preview", params={"filename": name}, content=workbook_bytes(rows, configure)
    )
    assert response.status_code == 201, response.text
    batch = response.json()
    response = client.post(f"/api/imports/{batch['id']}/confirm")
    assert response.status_code == 200, response.text
    return batch


def test_exact_received_ranks_before_ordered_then_prefix_and_contains(
    login_client, postgres_database
):
    client = login_client()
    for name in ["Q", "QA", "XQX", "OTHER"]:
        _create(client, name)
    with postgres_database.sessions.begin() as db:
        pn = db.scalar(select(PN).where(PN.pn_norm == "OTHER"))
        pn.ordered_pns = ["Q"]
        refresh_search_text(pn)
    for fetch in (_suggest, _list):
        items = fetch(client, "q")
        assert [item["pn_norm"] for item in items] == ["Q", "OTHER", "QA", "XQX"]
        assert items[1]["matched_ordered_pns"] == ["Q"]
        assert not items[0]["matched_ordered_pns"]


def test_ordered_one_to_many_returns_distinct_received_products(login_client, postgres_database):
    client = login_client()
    _import(
        client,
        [
            detail("ORDER-A", received_pn="REAL-B"),
            detail("ORDER-A", received_pn="REAL-C"),
            detail("ORDER-A", received_pn="REAL-B"),
        ],
    )
    results = _suggest(client, "order-a")
    assert {item["pn_norm"] for item in results} == {"REAL-B", "REAL-C"}
    assert all(item["matched_ordered_pns"] == ["ORDER-A"] for item in results)
    quantities = {
        item["pn_norm"]: sum(sku["qty_on_hand"] for sku in item["skus"]) for item in results
    }
    assert quantities == {"REAL-B": 2, "REAL-C": 1}
    assert len(_list(client, "ORDER-A")) == 2
    with postgres_database.sessions() as db:
        assert all(pn.merged_into_id is None for pn in db.scalars(select(PN)))


def test_multifield_description_specs_and_short_chinese_search(login_client):
    client = login_client()
    _create(
        client,
        "DISK-1",
        brand="H3C",
        manufacturer="Seagate",
        category_major="硬盘",
        summary="企业级机械盘",
        specs={"容量": "1.2TB", "接口": "SAS", "转速": "10K"},
    )
    _create(
        client,
        "MEM-2",
        brand="Samsung",
        category_major="内存",
        summary="服务器内存条",
        specs={"容量": "32GB", "代际": "DDR4", "频率": "2666"},
    )
    for query, expected in [
        ("H3C SAS 1.2TB", "DISK-1"),
        ("机械", "DISK-1"),
        ("盘", "DISK-1"),
        ("Samsung 32GB DDR4", "MEM-2"),
        ("内存", "MEM-2"),
        ("频率 2666", "MEM-2"),
    ]:
        assert [item["pn_norm"] for item in _suggest(client, query)] == [expected]
        assert [item["pn_norm"] for item in _list(client, query)] == [expected]
    assert _suggest(client, "H3C DDR4") == []


def test_wildcards_and_sql_wildcard_characters_are_literals(login_client):
    client = login_client()
    for name in ["ABC-12", "ABC-X2", "A_C-12", "A%C-12", "ABBC-12", "AB-C-12"]:
        _create(client, name)
    assert {item["pn_norm"] for item in _suggest(client, "ABC-?2")} == {"ABC-12", "ABC-X2"}
    assert {item["pn_norm"] for item in _suggest(client, "AB*C-12")} == {
        "ABC-12",
        "ABBC-12",
        "AB-C-12",
    }
    assert [item["pn_norm"] for item in _suggest(client, "A_C")] == ["A_C-12"]
    assert [item["pn_norm"] for item in _suggest(client, "A%C")] == ["A%C-12"]
    assert _suggest(client, "*") == []
    assert _suggest(client, "") == []


def test_auxiliary_highlight_uses_terms_and_wildcards_have_bounded_work():
    pn = PN(ordered_pns=["ORDER-A", "ORDER-B"])
    assert matched_orders(pn, "ORDER-A DDR4") == ["ORDER-A"]
    assert matched_orders(pn, "ORD?R-* 32GB") == ["ORDER-A", "ORDER-B"]
    assert matched_orders(pn, "*") == []
    assert not _wildcard_match("A" * 256, "*A" * 128 + "B*")
    assert _wildcard_match("PN[ABC]", "*PN[ABC]*")


def test_inactive_records_not_returned_and_suggestion_limit(login_client, postgres_database):
    client = login_client()
    for index in range(12):
        _create(client, f"LIMIT-{index:02}")
    with postgres_database.sessions.begin() as db:
        db.scalar(select(PN).where(PN.pn_norm == "LIMIT-00")).catalog_active = False
    assert len(_suggest(client, "LIMIT")) == 8
    assert len(_list(client, "LIMIT")) == 11
    assert _suggest(client, "LIMIT-00") == _list(client, "LIMIT-00") == []
    response = client.get("/api/pn/suggest", params={"q": "LIMIT", "limit": 2})
    assert len(response.json()["items"]) == 2


def test_incremental_edit_keeps_concurrent_parameters_and_sku_text(login_client, postgres_database):
    client = login_client()
    created = _create(client, "EDIT-DELTA")
    with postgres_database.sessions.begin() as db:
        pn = db.get(PN, created["id"])
        pn.ai_catalog = {"specs": {"容量": "16GB", "频率": "3200MHz"}}
        from app.services.catalog import refresh_catalog

        refresh_catalog(db, pn)
        pn.skus[0].title = "AI 新标题"
        grade = pn.skus[0].grade
    result = client.patch(
        f"/api/pn/{created['id']}",
        json={
            "specs_patch": {"容量": "32GB", "不存在": None},
            "skus": [{"grade": grade, "description": "人工文案"}],
        },
    )
    assert result.status_code == 200, result.text
    assert result.json()["specs"] == {"容量": "32GB", "频率": "3200MHz"}
    sku = next(item for item in result.json()["skus"] if item["grade"] == grade)
    assert (sku["title"], sku["description"]) == ("AI 新标题", "人工文案")
    assert (
        client.patch(f"/api/pn/{created['id']}", json={"specs": {}, "specs_patch": {}}).status_code
        == 422
    )


def test_order_only_record_requires_actual_product_and_can_be_reactivated(
    login_client, postgres_database
):
    client = login_client()
    old = _create(client, "OLD-ORDER")
    _import(client, [detail("OLD-ORDER", received_pn="REAL-ITEM")])
    with postgres_database.sessions.begin() as db:
        db.get(PN, old["id"]).catalog_active = False
    response = client.get("/api/pn/lookup", params={"raw": "OLD-ORDER"})
    assert response.status_code == 409
    assert response.json()["detail"]["candidates"][0]["pn_display"] == "REAL-ITEM"
    assert client.patch(f"/api/pn/{old['id']}", json={"summary": "wrong"}).status_code == 409
    restored = _create(client, "OLD-ORDER", summary="实际收到的商品")
    assert restored["id"] == old["id"]
    assert restored["catalog_active"]


def test_explicit_manual_delta_locks_even_if_concurrent_source_reached_same_value(
    login_client, postgres_database
):
    client = login_client()
    created = _create(client, "SAME-VALUE")
    with postgres_database.sessions.begin() as db:
        pn = db.get(PN, created["id"])
        pn.ai_catalog = {"brand": "同值品牌"}
        from app.services.catalog import refresh_catalog

        refresh_catalog(db, pn)
        pn.skus[0].title = "同值标题"
        grade = pn.skus[0].grade
    response = client.patch(
        f"/api/pn/{created['id']}",
        json={
            "brand": "同值品牌",
            "skus": [{"grade": grade, "title": "同值标题"}],
        },
    )
    assert response.status_code == 200
    with postgres_database.sessions() as db:
        pn = db.get(PN, created["id"])
        assert pn.manual_catalog["brand"] == "同值品牌"
        assert pn.ai_field_revisions[f"{grade}_title"] > 0


def test_receipts_keep_direction_grade_batch_and_adjustments_separate(login_client):
    client = login_client()
    first = _import(
        client,
        [
            detail("A", received_pn="B"),
            detail("C", received_pn="B"),
            detail("B", received_pn="A"),
            detail("B"),
        ],
    )
    _import(client, [detail("A", grade="坏件", received_pn="B")], "second.xlsx")
    b = next(item for item in _suggest(client, "B") if item["pn_norm"] == "B")
    good = next(sku for sku in b["skus"] if sku["grade"] == "good")
    adjusted = client.post(
        f"/api/sku/{good['id']}/adjust",
        json={
            "quantity": 5,
            "expected_revision": good["stock_revision"],
            "reason": "实物盘点多两件",
        },
    )
    assert adjusted.status_code == 200, adjusted.text
    response = client.get(f"/api/pn/{b['id']}/receipts")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total_quantity"] == 4
    assert Counter(
        (item["ordered_pn"], item["received_pn"], item["grade"], item["quantity"])
        for item in data["items"]
    ) == Counter(
        [("A", "B", "good", 1), ("C", "B", "good", 1), ("B", "", "good", 1), ("A", "B", "bad", 1)]
    )
    assert len({item["batch_id"] for item in data["items"]}) == 2
    assert [(item["qty"], item["grade"]) for item in data["adjustments"]] == [(2, "good")]
    assert (
        client.post(f"/api/imports/{first['id']}/revert", json={"reason": "撤销一批"}).status_code
        == 200
    )
    after = client.get(f"/api/pn/{b['id']}/receipts").json()
    assert after["total_quantity"] == 1
    assert len(after["adjustments"]) == 1


def test_sources_and_search_never_include_private_workbook_columns(login_client, postgres_database):
    client = login_client("staff")
    row = detail("PUBLIC-ORDER", received_pn="PUBLIC-REAL", sn="PRIVATE-SERIAL")
    row[1], row[2], row[4], row[9] = (
        "PRIVATE-BATCH",
        "PRIVATE-ORIGIN",
        "硬盘-SAS-1.2TB-10K",
        "PRIVATE-INSPECTOR",
    )

    def configure(book, sheet):
        book.create_sheet("台账").append(["PRIVATE-CONTRACT", "PRIVATE-PHONE"])
        sheet["M2"] = "PRIVATE-UNNAMED"

    _import(client, [row], configure=configure)
    pn = _suggest(client, "PUBLIC-REAL")[0]
    response = client.get(f"/api/pn/{pn['id']}/sources")
    assert response.status_code == 200, response.text
    assert response.json()["excel_descriptions"][0]["description"] == row[4]
    for secret in [
        "PRIVATE-SERIAL",
        "PRIVATE-BATCH",
        "PRIVATE-ORIGIN",
        "PRIVATE-INSPECTOR",
        "PRIVATE-CONTRACT",
        "PRIVATE-PHONE",
        "PRIVATE-UNNAMED",
    ]:
        assert secret not in response.text
        assert _suggest(client, secret) == _list(client, secret) == []
    with postgres_database.sessions() as db:
        actual = db.scalar(select(PN).where(PN.pn_norm == "PUBLIC-REAL"))
        assert "PRIVATE-" not in actual.search_text
        assert (
            db.scalar(select(SKU.qty_on_hand).where(SKU.pn_id == actual.id, SKU.grade == "good"))
            == 1
        )
