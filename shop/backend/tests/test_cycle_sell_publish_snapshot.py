"""上架地基：端口扩字段后 held 语义不变，发布请求/结果快照与外部挂牌ID正确落库。"""

import hashlib
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError

from app.catalog_import_models import CatalogPartLink
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image, now_utc
from app.services.xianguanjia import HeldPublisher, ListingPublisher, ListingResult
from app.xianguanjia_models import PnListingCategory, XianguanjiaAuthorization, XianguanjiaCategory

TOKEN = "cycle-sell-test-token-value-0032b"
pytestmark = pytest.mark.postgres


def _enable(app):
    app.state.settings.cycle_sell_token_sha256 = SecretStr(
        hashlib.sha256(TOKEN.encode()).hexdigest()
    )


def _product(database, users, name="SNAP-1", part_id=51, *, gallery=1, category=True):
    with database.sessions.begin() as session:
        pn = PN(pn_norm=name, pn_display=name, created_by=users["admin"].id, catalog_active=True)
        pn.skus = [SKU(grade="good", description="库存好件描述"), SKU(grade="bad")]
        session.add(pn)
        session.flush()
        pn_id = pn.id
        for no in range(1, gallery + 1):
            session.add(
                Image(
                    pn_id=pn_id,
                    file_no=no,
                    filename=f"{name}_{no}.png",
                    oss_key=f"gallery/{name}/{no}.png",
                    width=800,
                    height=600,
                    bytes=1234,
                    content_type="image/png",
                    sha256=f"{no:064x}",
                    source="upload",
                    status="gallery",
                    sort_order=no,
                )
            )
        # 不进发布请求的图：候选态
        session.add(
            Image(
                pn_id=pn_id,
                file_no=gallery + 1,
                filename="candidate.png",
                oss_key=f"gallery/{name}/cand.png",
                width=800,
                height=600,
                bytes=1234,
                content_type="image/png",
                sha256=f"{gallery + 1:064x}",
                source="crawl",
                status="candidate",
                sort_order=0,
            )
        )
        if category:
            session.add(
                XianguanjiaCategory(
                    category_id=50025387,
                    channel_cat_id="40fd0c064430d5dd1921b9e373cead75",
                    name="网络交换机",
                    raw={"path": "/3C数码/网络设备/交换机/网络交换机"},
                )
            )
            # 两模型间未声明 relationship，先 flush 类目行以满足外键
            session.flush()
            session.add(PnListingCategory(
                pn_id=pn_id, category_id=50025387,
                channel_cat_id="40fd0c064430d5dd1921b9e373cead75", source="manual",
            ))
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=part_id,
                pn_id=pn_id,
                pn_std=name,
                status="active",
                merged_into_part_id=None,
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
    return pn_id


def _login_and_set_operator(client, users):
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    assert login.status_code == 200, login.text
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    saved = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert saved.status_code == 200, saved.text


def _deliver(client, part_id=51, qty=1):
    return client.post(
        "/api/integrations/cycle/sell-intents",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={
            "schemaVersion": 2,
            "deliveryId": str(uuid4()),
            "unitId": 7,
            "partId": part_id,
            "conditionBucket": "good",
            "qty": qty,
        },
    )


def test_held_snapshot_records_gallery_and_category(client, test_app, postgres_database, users):
    _enable(test_app)
    pn_id = _product(postgres_database, users, gallery=2)
    _login_and_set_operator(client, users)
    assert _deliver(client).json()["status"] == "applied"

    call = test_app.state.listing_publisher.calls[0]
    assert call.pn_id == pn_id
    assert call.description == "SNAP-1\n细节详聊。"
    assert call.image_keys == ("gallery/SNAP-1/1.png", "gallery/SNAP-1/2.png")
    assert call.category_id == 50025387
    assert call.channel_cat_id == "40fd0c064430d5dd1921b9e373cead75"
    assert call.authorize_id is None
    assert call.publish_way == 3

    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.publish_status == "held"
        assert listing.external_listing_id is None
        assert listing.reserved_qty == 0
        assert listing.publish_detail["route"] == "HeldPublisher"
        assert listing.publish_detail["request"]["image_keys"] == [
            "gallery/SNAP-1/1.png",
            "gallery/SNAP-1/2.png",
        ]
        assert listing.publish_detail["request"]["category_id"] == 50025387
        assert listing.publish_detail["result"] == {"status": "held", "external_listing_id": None}


def test_publish_result_persists_external_listing_id(
    client, test_app, postgres_database, users
):
    class FakePublisher(ListingPublisher):
        def __init__(self):
            self.calls = []

        def publish(self, request, session=None):
            self.calls.append(request)
            return ListingResult(status="published", external_listing_id="88000123")

    _enable(test_app)
    _product(postgres_database, users, name="FAKE-1", part_id=52, gallery=0, category=False)
    _login_and_set_operator(client, users)
    fake = FakePublisher()
    test_app.state.listing_publisher = fake
    try:
        assert _deliver(client, part_id=52).json()["status"] == "applied"
    finally:
        test_app.state.listing_publisher = HeldPublisher()
    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.publish_status == "published"
        assert listing.external_listing_id == "88000123"
        assert listing.publish_detail["result"]["external_listing_id"] == "88000123"
        assert listing.publish_detail["route"] == "FakePublisher"


def test_without_images_or_mapping_fields_stay_empty(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users, name="BARE-1", part_id=53, gallery=0, category=False)
    _login_and_set_operator(client, users)
    assert _deliver(client, part_id=53).json()["status"] == "applied"
    call = test_app.state.listing_publisher.calls[0]
    assert call.image_keys == ()
    assert call.category_id is None
    assert call.channel_cat_id is None
    assert call.description == "BARE-1\n细节详聊。"
    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.publish_detail["request"]["image_keys"] == []


def test_authorization_unique_status_and_ownerless_rows(postgres_database, users):
    with postgres_database.sessions.begin() as session:
        session.add(
            XianguanjiaAuthorization(
                user_id=users["admin"].id, authorize_id=1001, shop_name="员工甲的闲鱼号"
            )
        )
    with pytest.raises(IntegrityError):
        with postgres_database.sessions.begin() as session:
            session.add(XianguanjiaAuthorization(user_id=users["staff"].id, authorize_id=1001))
    with pytest.raises(IntegrityError):
        with postgres_database.sessions.begin() as session:
            session.add(
                XianguanjiaAuthorization(
                    user_id=users["staff"].id, authorize_id=1002, status="ghost"
                )
            )
    # 公司主体号多人代管：归属留空的授权行也合法（归属政策未拍板）
    with postgres_database.sessions.begin() as session:
        session.add(XianguanjiaAuthorization(user_id=None, authorize_id=2001, shop_name="公司号"))
    with postgres_database.sessions() as session:
        rows = (
            session.query(XianguanjiaAuthorization)
            .order_by(XianguanjiaAuthorization.authorize_id)
            .all()
        )
        assert [(row.authorize_id, row.user_id, row.status) for row in rows] == [
            (1001, users["admin"].id, "active"),
            (2001, None, "active"),
        ]
        assert rows[0].shop_name == "员工甲的闲鱼号"


def test_deliveries_api_does_not_expose_new_listing_fields(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="VIS-1", part_id=54, gallery=0, category=False)
    _login_and_set_operator(client, users)
    assert _deliver(client, part_id=54).json()["status"] == "applied"
    rows = client.get("/api/cycle-sell/deliveries")
    assert rows.status_code == 200
    item = rows.json()["items"][0]
    assert "publish_detail" not in item
    assert "external_listing_id" not in item
    assert "reserved_qty" not in item


def test_second_delivery_overwrites_publish_detail_snapshot(
    client, test_app, postgres_database, users
):
    """同一挂牌的第二笔投递会更新 publish_detail 快照（docs/09 §0 2026-11-16）。"""
    _enable(test_app)
    _product(postgres_database, users, name="OVER-1", part_id=55, gallery=0, category=False)
    _login_and_set_operator(client, users)
    assert _deliver(client, part_id=55, qty=3).json()["status"] == "applied"
    with postgres_database.sessions() as session:
        first = session.query(CycleSellListing).one().publish_detail
        assert first["request"]["qty"] == 3
    assert _deliver(client, part_id=55, qty=5).json()["status"] == "applied"
    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.publish_detail["request"]["qty"] == 5  # 覆盖，仅保留最后一笔
        assert [call.qty for call in test_app.state.listing_publisher.calls] == [3, 5]
