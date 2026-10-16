"""PN 归一、原子建档、查询和人工修订的业务契约。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from catalog_test_helpers import edit_pn
from sqlalchemy import func, select

from app.models import PN, SKU

pytestmark = pytest.mark.postgres


def create_pn(client, pn_display="H3C-001", **fields):
    response = client.post("/api/pn", json={"pn_display": pn_display, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def test_any_employee_can_create_pn_and_two_empty_skus(login_client, postgres_database, users):
    client = login_client("staff")
    created = create_pn(client, " h3c–001 ")
    assert created["pn_norm"] == "H3C-001"
    assert created["source"] == "self"
    assert created["created_by"] == str(users["staff"].id)
    assert created["fill_status"] == "pending"
    assert created["confidence"] is None
    assert created["has_image"] is False
    assert created["specs"] == {}
    for field in ("brand", "category_major", "category_minor", "summary"):
        assert created[field] == ""
    assert {sku["grade"] for sku in created["skus"]} == {"good", "bad"}
    for sku in created["skus"]:
        assert sku["pn_id"] == created["id"]
        assert sku["qty_on_hand"] == 0
        assert sku["desc_status"] == "pending"
        assert sku["desc_confidence"] is None
        assert isinstance(sku["title"], str)
        assert sku["description"] == ""
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 1
        assert session.scalar(select(func.count()).select_from(SKU)) == 2
    assert client.get(f"/api/pn/{created['id']}").json() == created
    # 新建 PN 好坏件库存均为 0，默认有库存视图不含它，全部视图仍完整展示。
    assert client.get("/api/pn").json()["total"] == 0
    listing = client.get("/api/pn", params={"stock": "all"}).json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == created["id"]


def test_lookup_matches_normalized_whole_value_and_preserves_internal_spaces(login_client):
    client = login_client()
    plain = create_pn(client, "AB12")
    spaced = create_pn(client, "ab  12")
    longer = create_pn(client, "AB123")
    assert client.get("/api/pn/lookup", params={"raw": " ab12 "}).json()["id"] == plain["id"]
    assert (
        client.get("/api/pn/lookup", params={"raw": " AB\u00a0\t12 "}).json()["id"]
        == (spaced["id"])
    )
    assert client.get("/api/pn/lookup", params={"raw": "ab123"}).json()["id"] == longer["id"]
    assert client.get("/api/pn/lookup", params={"raw": "AB1"}).status_code == 404
    assert client.get(f"/api/pn/{uuid4()}").status_code == 404


def test_duplicate_pn_conflicts_without_orphan_or_extra_skus(login_client, postgres_database):
    client = login_client()
    created = create_pn(client, "Ab–12")
    response = client.post("/api/pn", json={"pn_display": " ab-12 "})
    assert response.status_code == 409
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 1
        assert session.scalar(select(func.count()).select_from(SKU)) == 2
    # 零库存新 PN 只出现在全部视图，重复创建不改库存。
    assert client.get("/api/pn", params={"stock": "all"}).json()["items"][0]["id"] == created["id"]


def test_concurrent_duplicate_pn_creates_one_complete_product(login_client, postgres_database):
    clients = [login_client(), login_client("staff")]
    barrier = Barrier(2)

    def create(client, raw):
        barrier.wait(timeout=10)
        return client.post("/api/pn", json={"pn_display": raw})

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(create, clients[0], " concurrent–PN "),
            pool.submit(create, clients[1], "CONCURRENT-PN"),
        ]
        responses = [future.result(timeout=15) for future in futures]
    assert sorted(response.status_code for response in responses) == [201, 409]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 1
        assert session.scalar(select(func.count()).select_from(SKU)) == 2
        assert set(session.scalars(select(SKU.grade))) == {"good", "bad"}


@pytest.mark.parametrize(
    "extra",
    [
        {"qty_on_hand": 20},
        {"source": "itsp"},
        {"created_by": str(uuid4())},
        {"pn_norm": "OVERRIDE"},
        {"fill_status": "confirmed"},
        {"unknown": "value"},
        {"skus": [{"grade": "good", "qty_on_hand": 20}]},
    ],
)
def test_create_cannot_override_server_controlled_fields(login_client, postgres_database, extra):
    response = login_client().post("/api/pn", json={"pn_display": "LOCKED-1", **extra})
    assert response.status_code == 422
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 0
        assert session.scalar(select(func.count()).select_from(SKU)) == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"qty_on_hand": 20},
        {"source": "itsp"},
        {"created_by": str(uuid4())},
        {"pn_display": "RENAMED"},
        {"unknown": "value"},
        {"skus": [{"grade": "good", "title": "合法标题", "description": "", "qty_on_hand": 20}]},
        {
            "skus": [
                {"grade": "good", "title": "A", "description": ""},
                {"grade": "good", "title": "B", "description": ""},
            ]
        },
        {},
        {"brand": None},
    ],
)
def test_patch_rejects_uncontrolled_or_invalid_fields_atomically(login_client, payload):
    client = login_client()
    created = create_pn(client)
    assert edit_pn(client, f"/api/pn/{created['id']}", json=payload).status_code == 422
    assert client.get(f"/api/pn/{created['id']}").json() == created


def test_manual_changes_confirm_pn_and_only_edited_sku(login_client):
    client = login_client("staff")
    created = create_pn(client)
    payload = {
        "brand": "新华三",
        "category_major": "网络设备",
        "category_minor": "交换机",
        "summary": "人工确认型号和规格",
        "specs": {"ports": 24},
        "skus": [{"grade": "bad", "title": "故障件", "description": "接口损坏"}],
    }
    response = edit_pn(client, f"/api/pn/{created['id']}", json=payload)
    assert response.status_code == 200
    changed = response.json()
    assert changed["fill_status"] == "confirmed"
    for key in ("brand", "category_major", "category_minor", "summary", "specs"):
        assert changed[key] == payload[key]
    skus = {sku["grade"]: sku for sku in changed["skus"]}
    assert skus["bad"]["title"] == "故障件"
    assert skus["bad"]["description"] == "接口损坏"
    assert skus["bad"]["desc_status"] == "confirmed"
    assert skus["good"]["desc_status"] == "pending"
    assert all(sku["qty_on_hand"] == 0 for sku in skus.values())
    assert changed["source"] == created["source"]
    assert changed["created_by"] == created["created_by"]
    assert client.get(f"/api/pn/{created['id']}").json() == changed


def test_product_filters_pagination_and_stock_scope(login_client, postgres_database):
    client = login_client()
    first = create_pn(client, "NET-001", brand="新华三", category_major="网络设备")
    second = create_pn(client, "NET-002", brand="Cisco", category_major="网络设备")
    third = create_pn(client, "RAM-001", category_major="内存", summary="服务器配件")
    gone = create_pn(client, "GONE-1")
    edit_pn(client, f"/api/pn/{first['id']}", json={"summary": "人工确认"})
    with postgres_database.sessions.begin() as session:
        # first 好件有库存；second 仅坏件有库存（好坏在手合计口径）；third/gone 零库存。
        good = select(SKU).where(SKU.pn_id == UUID(first["id"]), SKU.grade == "good")
        session.scalars(good).one().qty_on_hand = 2
        bad = select(SKU).where(SKU.pn_id == UUID(second["id"]), SKU.grade == "bad")
        session.scalars(bad).one().qty_on_hand = 1
        session.get(PN, UUID(second["id"])).has_image = True
        session.get(PN, UUID(gone["id"])).catalog_active = False
    # D-36：默认只看有库存（好坏件在手合计大于 0），零库存需显式 stock=all；
    # 停用的辅助档案在两种范围下都不返回。
    default = client.get("/api/pn").json()
    assert (default["total"], default["page"], default["page_size"]) == (2, 1, 20)
    assert {item["id"] for item in default["items"]} == {first["id"], second["id"]}
    assert client.get("/api/pn", params={"q": "服务器"}).json()["total"] == 0
    beyond = client.get("/api/pn", params={"page": 50}).json()
    assert (beyond["total"], beyond["items"]) == (2, [])
    assert client.get("/api/pn", params={"stock": "everything"}).status_code == 422
    # 零库存仍可被联想与精确查找命中，详情路由也不按库存隐藏。
    assert client.get("/api/pn/suggest", params={"q": "RAM-001"}).json()["items"][0]["id"] == (
        third["id"]
    )
    assert client.get("/api/pn/lookup", params={"raw": "RAM-001"}).json()["id"] == third["id"]
    assert client.get(f"/api/pn/{third['id']}").json()["id"] == third["id"]
    for query, ids in (
        ({"q": "NET-"}, {first["id"], second["id"]}),
        ({"q": "新华三"}, {first["id"]}),
        ({"q": "服务器"}, {third["id"]}),
        ({"category": "网络设备"}, {first["id"], second["id"]}),
        ({"missing_image": "true"}, {first["id"], third["id"]}),
        ({"missing_image": "false"}, {second["id"]}),
        ({"fill_status": "confirmed"}, {first["id"]}),
        (
            {"category": "网络设备", "missing_image": "true", "fill_status": "confirmed"},
            {first["id"]},
        ),
    ):
        response = client.get("/api/pn", params={**query, "stock": "all"})
        assert response.status_code == 200
        assert response.json()["total"] == len(ids)
        assert {item["id"] for item in response.json()["items"]} == ids
    pages = [
        client.get("/api/pn", params={"page": page, "page_size": 2, "stock": "all"}).json()
        for page in (1, 2, 3)
    ]
    assert [len(page["items"]) for page in pages] == [2, 1, 0]
    assert [page["total"] for page in pages] == [3, 3, 3]
    assert len({item["id"] for page in pages for item in page["items"]}) == 3


@pytest.mark.parametrize("path", ["/api/users", "/api/pn"])
@pytest.mark.parametrize("query", [{"page": 0}, {"page_size": 0}, {"page_size": 101}])
def test_pagination_limits_are_validated(login_client, path, query):
    assert login_client().get(path, params=query).status_code == 422


def test_pn_creation_rolls_back_when_sku_storage_fails(login_client, postgres_database):
    from sqlalchemy import text

    client = login_client()
    # 模拟数据库拒绝坏件写入，验证 PN 和两个 SKU 的事务边界。
    with postgres_database.engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE sku ADD CONSTRAINT test_reject_bad CHECK (grade != 'bad')")
        )
    response = client.post("/api/pn", json={"pn_display": "ROLLBACK-1"})
    assert response.status_code >= 400
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 0
        assert session.scalar(select(func.count()).select_from(SKU)) == 0
