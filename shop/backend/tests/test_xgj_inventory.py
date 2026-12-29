import json
import time
from unittest.mock import Mock
from urllib.parse import quote
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.main import create_app
from app.models import PN, SKU, Image, User, now_utc
from app.services.storage import Storage
from app.xgj.open_api import OpenApi
from app.xgj.open_worker import process_one
from app.xianguanjia_models import XgjPublishJob, XianguanjiaAuthorization, XianguanjiaCategory

INVENTORY_PATH = "/api/cycle-sell/inventory"
CREATE = {
    "quantity": 2,
    "price": 1200,
    "category_id": "memory",
    "mode": "create",
    "expected_revision": None,
}


def _seed_inventory(postgres_database, users):
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="TEST-PN",
            pn_display="TEST-PN",
            summary="内存描述",
            category_minor="内存",
            created_by=users["admin"].id,
        )
        session.add(pn)
        session.flush()
        sku = SKU(pn_id=pn.id, grade="good", qty_on_hand=4)
        session.add_all(
            [
                sku,
                Image(
                    pn_id=pn.id,
                    file_no=1,
                    filename="test.jpg",
                    oss_key="test.jpg",
                    width=800,
                    height=800,
                    bytes=100,
                    content_type="image/jpeg",
                    sha256="a" * 64,
                    source="upload",
                ),
                XianguanjiaCategory(category_id=0, channel_cat_id="memory", name="电脑内存"),
            ]
        )
        session.flush()
        return sku.id


def _login_other_admin(login_client, postgres_database, users):
    with postgres_database.sessions.begin() as session:
        session.add(
            User(
                username="other_admin",
                display_name="另一位管理员",
                role="admin",
                password_hash=users["admin"].password_hash,
            )
        )
    return login_client("other_admin")


def _complete_job(postgres_database, response):
    assert response.status_code == 202, response.text
    with postgres_database.sessions.begin() as session:
        job = session.get(XgjPublishJob, UUID(response.json()["job_id"]))
        job.status = "done"
        listing = session.get(CycleSellListing, job.listing_id)
        if job.action == "delist":
            listing.publish_status = "offline"
        else:
            listing.publish_status = "published"
            listing.external_listing_id = "100"
            listing.list_price_cents = job.request["list_price_cents"]
            listing.publish_detail = {**listing.publish_detail, "request": job.request}


def test_admin_queues_listing_for_local_inventory(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: False))
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = INVENTORY_PATH
    staff = login_client("staff")
    assert staff.get(path).status_code == 200
    assert staff.get("/api/cycle-sell/shops").status_code == 200
    assert staff.post("/api/cycle-sell/shops/sync").status_code == 403
    inventory = admin.get(path, params={"q": "TEST-PN"})
    assert inventory.status_code == 200
    (row,) = inventory.json()["items"]
    assert (row["stock"], row["description"], row["state"]) == (4, "内存描述", "unlisted")
    assert row["images"]
    publish = f"{path}/{sku_id}/publish"
    assert (row["publish_mode"], row["listing_revision"]) == ("create", None)
    assert (
        admin.post(
            publish,
            json={key: value for key, value in CREATE.items() if key != "expected_revision"},
        ).status_code
        == 422
    )
    assert inventory.json()["enabled"] is False
    assert admin.post(publish, json=CREATE).status_code == 503
    assert admin.get(path).json()["items"][0]["state"] == "unlisted"
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    assert admin.post(publish, json=CREATE).status_code == 503
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    with monkeypatch.context() as patch:
        patch.setattr(admin.app.state.settings, "xgj_auto_stock_cap_enabled", True)
        assert admin.post(publish, json={**CREATE, "quantity": 5}).status_code == 409
    created = admin.post(publish, json=CREATE)
    assert created.status_code == 202
    assert admin.post(publish, json=CREATE).status_code == 409
    (row,) = admin.get(path).json()["items"]
    assert (row["state"], row["stock"], row["quantity"], row["price"]) == ("queued", 4, 2, 1200)

    _complete_job(postgres_database, created)
    with postgres_database.sessions.begin() as session:
        session.get(SKU, sku_id).qty_on_hand = 1

    (row,) = admin.get(path).json()["items"]
    assert row["publish_mode"] == "update"
    price_only = {
        **CREATE,
        "price": 1300,
        "mode": "update",
        "expected_revision": row["listing_revision"],
    }
    stale = admin.post(publish, json={**price_only, "expected_revision": "stale"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "挂牌状态已更新，请刷新后重新确认"
    accepted = admin.post(publish, json=price_only)
    assert accepted.status_code == 202, accepted.text


def test_listing_description_uses_catalog_default_and_publishes_an_edited_copy(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["description"] == "内存描述"
    assert row["listing_description"] == "TEST-PN 内存\n细节详聊。"

    path = f"{INVENTORY_PATH}/{sku_id}/publish"
    for invalid in (
        " ",
        "太短",
        "长" * 2501,
        "有空字符\x00",
        "嵌入\x85控制字符",
        "\x1c空白控制",
        "孤立回车\r控制字符",
    ):
        assert admin.post(path, json={**CREATE, "description": invalid}).status_code == 422
    surrogate = json.dumps({**CREATE, "description": "无效字符\ud800"})
    assert (
        admin.post(
            path, content=surrogate, headers={"Content-Type": "application/json"}
        ).status_code
        == 422
    )
    edited = "企业备件\nDDR4 16GB"
    queued = admin.post(path, json={**CREATE, "description": edited.replace("\n", "\r\n")})
    assert queued.status_code == 202
    with postgres_database.sessions() as session:
        job = session.get(XgjPublishJob, UUID(queued.json()["job_id"]))
        assert job.request["require_content_readback"] is True
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["listing_description"] == edited
    assert row["description"] == "内存描述"


@pytest.mark.parametrize("manual", [None, "人工确认的简介\n保留手填换行"])
def test_retry_failed_creation_keeps_manual_description_and_refreshes_default(
    login_client, postgres_database, postgres_settings, users, monkeypatch, manual
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "synthetic-shop")
    monkeypatch.setattr(
        postgres_settings, "xgj_open_api_image_base", "https://gallery.example.com/assets"
    )
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}/publish"
    provider_copy = []

    def reject_create(request):
        assert request.url.path == "/api/open/product/create"
        provider_copy.append(json.loads(request.content)["publish_shop"][0]["content"])
        return httpx.Response(200, json={"code": 40001, "data": None})

    first_payload = CREATE if manual is None else {**CREATE, "description": manual}
    with httpx.Client(transport=httpx.MockTransport(reject_create), trust_env=False) as provider:
        api = OpenApi(provider, postgres_settings)
        first = admin.post(path, json=first_payload)
        assert first.status_code == 202
        first_id = UUID(first.json()["job_id"])
        assert process_one(postgres_database.sessions, api, postgres_settings) == first_id

        with postgres_database.sessions.begin() as session:
            sku = session.get(SKU, sku_id)
            session.get(PN, sku.pn_id).specs = {"容量": "16GB"}

        (row,) = admin.get(INVENTORY_PATH).json()["items"]
        assert row["state"] == "failed"
        assert row["listing_description"] == (manual or "TEST-PN 内存 16GB\n细节详聊。")
        retry = admin.post(path, json={**CREATE, "expected_revision": row["listing_revision"]})
        assert retry.status_code == 202
        retry_id = UUID(retry.json()["job_id"])
        with postgres_database.sessions() as session:
            snapshot = session.get(XgjPublishJob, retry_id).request
        assert ("require_content_readback" in snapshot) == (manual is not None)
        assert process_one(postgres_database.sessions, api, postgres_settings) == retry_id

    assert provider_copy == [
        manual or "TEST-PN 内存\n细节详聊。",
        manual or "TEST-PN 内存 16GB\n细节详聊。",
    ]


def test_admin_description_edit_uses_current_listing_version_and_unchanged_price_and_stock(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    request_path = f"{INVENTORY_PATH}/{sku_id}"
    old = "已公布的商品简介"
    revised = "修改后的商品简介"
    created = admin.post(f"{request_path}/publish", json={**CREATE, "description": old})
    _complete_job(postgres_database, created)
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    revision = row["listing_revision"]
    assert row["listing_description"] == old
    endpoint = f"{request_path}/description"
    payload = {"description": revised, "expected_revision": revision}
    assert (
        login_client("staff")
        .post(endpoint, json=payload, headers={"X-CSRF-Token": "invalid"})
        .status_code
        == 403
    )
    assert admin.post(endpoint, json={**payload, "expected_revision": "stale"}).status_code == 409
    assert admin.post(endpoint, json={**payload, "price": 1}).status_code == 422
    update = {**CREATE, "mode": "update", "expected_revision": revision}
    assert (
        admin.post(f"{request_path}/publish", json={**update, "description": revised}).status_code
        == 422
    )
    assert admin.post(endpoint, json=payload).status_code == 202
    assert admin.post(endpoint, json=payload).status_code == 409
    assert (
        admin.post(f"{request_path}/delist", json={"expected_revision": revision}).status_code
        == 409
    )
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert (row["state"], row["listing_description"]) == ("queued", old)
    assert (row["price"], row["quantity"], row["stock"]) == (1200, 2, 4)
    assert row["category_id"] == "memory"


def test_stale_admin_cannot_turn_update_into_relist_or_delist_new_listing(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin_a = login_client()
    admin_b = _login_other_admin(login_client, postgres_database, users)
    publish = f"{INVENTORY_PATH}/{sku_id}/publish"
    delist = f"{INVENTORY_PATH}/{sku_id}/delist"
    _complete_job(postgres_database, admin_a.post(publish, json=CREATE))

    (row,) = admin_a.get(INVENTORY_PATH).json()["items"]
    assert row["publish_mode"] == "update"
    initial_revision = row["listing_revision"]
    old_update = {**CREATE, "mode": "update", "expected_revision": initial_revision}
    assert admin_b.post(delist, json={}).status_code == 422
    _complete_job(
        postgres_database, admin_b.post(delist, json={"expected_revision": initial_revision})
    )

    (row,) = admin_b.get(INVENTORY_PATH).json()["items"]
    assert (row["state"], row["publish_mode"]) == ("offline", "relist")
    assert row["listing_revision"] != initial_revision
    assert admin_a.post(publish, json=old_update).status_code == 409
    assert (
        admin_a.post(
            publish, json={**old_update, "expected_revision": row["listing_revision"]}
        ).status_code
        == 409
    )
    with postgres_database.sessions() as session:
        assert len(session.scalars(select(XgjPublishJob)).all()) == 2


def test_stale_admin_cannot_overwrite_another_admins_confirmed_price(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin_a = login_client()
    admin_b = _login_other_admin(login_client, postgres_database, users)
    publish = f"{INVENTORY_PATH}/{sku_id}/publish"
    _complete_job(postgres_database, admin_a.post(publish, json=CREATE))

    (original_a,) = admin_a.get(INVENTORY_PATH).json()["items"]
    (original_b,) = admin_b.get(INVENTORY_PATH).json()["items"]
    revision_a = original_a["listing_revision"]
    assert original_b["listing_revision"] == revision_a
    assert original_a["publish_mode"] == original_b["publish_mode"] == "update"
    update = {**CREATE, "mode": "update", "expected_revision": revision_a}

    winner = admin_b.post(publish, json={**update, "price": 1300})
    _complete_job(postgres_database, winner)
    stale = admin_a.post(publish, json={**update, "price": 1400})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "挂牌状态已更新，请刷新后重新确认"

    (refreshed,) = admin_a.get(INVENTORY_PATH).json()["items"]
    assert (refreshed["state"], refreshed["publish_mode"], refreshed["price"]) == (
        "published",
        "update",
        1300,
    )
    revision_b = refreshed["listing_revision"]
    assert revision_b != revision_a
    with postgres_database.sessions() as session:
        listing = session.scalar(select(CycleSellListing))
        assert listing.list_price_cents == 1300
        assert len(session.scalars(select(XgjPublishJob.id)).all()) == 2

    reconfirmed = admin_a.post(
        publish, json={**update, "price": 1400, "expected_revision": revision_b}
    )
    assert reconfirmed.status_code == 202, reconfirmed.text
    with postgres_database.sessions() as session:
        job = session.get(XgjPublishJob, UUID(reconfirmed.json()["job_id"]))
        assert (job.status, job.request["mode"], job.request["list_price_cents"]) == (
            "queued",
            "update",
            1400,
        )


def test_automatic_category_uses_valid_leaf_and_pins_confirmed_store(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    import time

    from pydantic import SecretStr

    from app.xianguanjia_models import XianguanjiaAuthorization

    sku = _seed_inventory(postgres_database, users)
    postgres_settings.xgj_open_api_shop = "default"
    postgres_settings.xgj_open_api_read_enabled = True
    postgres_settings.xgj_open_api_app_key = SecretStr("key")
    postgres_settings.xgj_open_api_app_secret = SecretStr("secret")
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku}/publish"
    assert admin.get(INVENTORY_PATH).json()["items"][0]["category_source"] == "rule"
    secondary = XianguanjiaAuthorization(
        authorize_id=103,
        shop_login="other",
        shop_name="二店",
        identity_digest="a" * 64,
        valid_until=int(time.time()) + 3600,
        status="active",
    )
    with postgres_database.sessions.begin() as session:
        session.add(secondary)

    def api_call(self, endpoint, payload):
        assert endpoint == "product/category/list"
        return {"list": [{"channel_cat_id": "new_memory", "channel_cat_name": "电脑内存"}]}

    monkeypatch.setattr(OpenApi, "post", api_call)
    assert admin.post("/api/cycle-sell/categories/sync").json() == {"count": 1}
    inventory = admin.get(INVENTORY_PATH).json()
    assert {x["login"] for x in inventory["shops"]} == {"default", "other"}
    assert inventory["items"][0]["category_id"] == "new_memory"
    assert admin.post(path, json=CREATE).status_code == 422
    payload = {key: value for key, value in CREATE.items() if key != "category_id"}
    assert admin.post(path, json={**payload, "shop": "unknown"}).status_code == 409
    result = admin.post(path, json={**payload, "shop": "other"})
    _complete_job(postgres_database, result)
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["shop_locked"] and row["shop"] == "other" and row["category_id"] == "new_memory"
    delist = f"{INVENTORY_PATH}/{sku}/delist"
    revision = {"expected_revision": row["listing_revision"]}
    assert admin.post(delist, json={**revision, "shop": "default"}).status_code == 409
    assert admin.post(delist, json={**revision, "shop": "other"}).status_code == 202


def test_provider_can_refetch_only_confirmed_gallery_images(
    postgres_database, postgres_settings, users
):
    sku_id = _seed_inventory(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        image = session.scalar(select(Image))
        key = image.oss_key = f"img/{image.pn_id}/主图 1.jpg"
        image_id = image.id
    base = "https://shop.example/api/cycle-sell/listing-media"
    settings = Settings(
        database_url=postgres_settings.database_url,
        app_env="test",
        xgj_listing_media_enabled=True,
        xgj_open_api_enabled=True,
        xgj_open_api_shop="test-shop",
        xgj_open_api_image_base=base,
        xgj_open_api_province=110000,
        xgj_open_api_city=110100,
        xgj_open_api_district=110108,
        xgj_open_api_express_fee_cents=0,
        xgj_open_api_app_key="test-app",
        xgj_open_api_app_secret="test-secret",
    )
    storage = Mock(spec=Storage)
    targets = [
        "https://oss.example/file?signature=first",
        "https://oss.example/file?signature=later",
    ]
    storage.signed_get.side_effect = targets
    app = create_app(settings, database=postgres_database, storage=storage)
    url = base + "/" + quote(key, safe="/")
    with TestClient(app, follow_redirects=False) as shopper:
        assert shopper.get(url).status_code == 404
        login = shopper.post(
            "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
        )
        posted = shopper.post(
            f"{INVENTORY_PATH}/{sku_id}/publish",
            json=CREATE,
            headers={"X-CSRF-Token": login.json()["csrf_token"]},
        )
        assert posted.status_code == 202, posted.text
        job_id = UUID(posted.json()["job_id"])
        shopper.cookies.clear()
        assert shopper.get(url).status_code == 404
        with postgres_database.sessions.begin() as session:
            selected = session.get(Image, image_id)
            session.add(
                Image(
                    pn_id=selected.pn_id,
                    file_no=2,
                    filename="late.jpg",
                    oss_key="late.jpg",
                    width=800,
                    height=800,
                    bytes=123,
                    content_type="image/jpeg",
                    sha256="b" * 64,
                    source="upload",
                )
            )

        def provider(request):
            assert request.url.path.endswith("/product/create")
            assert json.loads(request.content)["publish_shop"][0]["images"] == [url]
            assert shopper.get(base + "/uploads/private.jpg").status_code == 404
            assert shopper.get(base + "/late.jpg").status_code == 404
            assert shopper.get(base + "/%00").status_code == 404
            head = shopper.head(url)
            assert head.status_code == 200
            assert head.headers["content-type"] == "image/jpeg"
            assert head.headers["content-length"] == "100"
            assert head.content == b""
            storage.signed_get.assert_not_called()
            response = shopper.get(url)
            assert response.status_code == 302 and response.headers["location"] == targets[0]
            assert "no-store" in response.headers["cache-control"]
            return httpx.Response(200, json={"code": 300, "msg": "rejected"})

        with httpx.Client(transport=httpx.MockTransport(provider)) as transport:
            api = OpenApi(transport, settings)
            assert process_one(postgres_database.sessions, api, settings) == job_id
        assert shopper.get(url).status_code == 404
        with postgres_database.sessions.begin() as session:
            job = session.get(XgjPublishJob, job_id)
            assert "signature=" not in json.dumps([job.request, job.result])
            job.result = {"phase": "creating", "needs_review": True}
        assert shopper.head(url).status_code == 200
        with postgres_database.sessions.begin() as session:
            job = session.get(XgjPublishJob, job_id)
            job.status = "done"
            job.result = {"external_listing_id": "88", "item_id": "100"}
        settings.xgj_open_api_enabled = False  # 维护期间既有商品仍能回读图片
        assert shopper.get(url).headers["location"] == targets[1]
        assert [c.args[0] for c in storage.signed_get.call_args_list] == [key, key]
        settings.xgj_open_api_shop = "other-shop"
        assert shopper.get(url).status_code == 404
        # 店铺变为附加授权后，原挂牌仍可取图。跨店、停用、过期均不能复用。
        with postgres_database.sessions.begin() as session:
            auth = XianguanjiaAuthorization(
                authorize_id=7, shop_login="test-shop", valid_until=int(time.time()) + 600
            )
            session.add(auth)
            session.flush()
            auth_id = auth.id
        assert shopper.head(url).status_code == 200
        with postgres_database.sessions.begin() as session:
            job = session.get(XgjPublishJob, job_id)
            job.request = {**job.request, "shop": "other-shop"}
        assert shopper.head(url).status_code == 404
        with postgres_database.sessions.begin() as session:
            job = session.get(XgjPublishJob, job_id)
            job.request = {**job.request, "shop": "test-shop"}
            session.get(XianguanjiaAuthorization, auth_id).status = "disabled"
        assert shopper.head(url).status_code == 404
        with postgres_database.sessions.begin() as session:
            auth = session.get(XianguanjiaAuthorization, auth_id)
            auth.status = "active"
            auth.valid_until = int(time.time()) - 1
        assert shopper.head(url).status_code == 404
        with postgres_database.sessions.begin() as session:
            session.get(XianguanjiaAuthorization, auth_id).valid_until = int(time.time()) + 600
        assert shopper.head(url).status_code == 200
        for field in ("is_defect", "has_foreign_watermark"):
            with postgres_database.sessions.begin() as session:
                setattr(session.get(Image, image_id), field, True)
            assert shopper.get(url).status_code == 404
            with postgres_database.sessions.begin() as session:
                setattr(session.get(Image, image_id), field, False)
        settings.xgj_listing_media_enabled = False
        assert shopper.get(url).status_code == 404
        settings.xgj_listing_media_enabled = True
        with postgres_database.sessions.begin() as session:
            session.get(Image, image_id).deleted_at = now_utc()
        assert shopper.get(url).status_code == 404


def test_legacy_relist_requires_original_images(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}"
    _complete_job(postgres_database, admin.post(f"{path}/publish", json=CREATE))
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    _complete_job(
        postgres_database,
        admin.post(f"{path}/delist", json={"expected_revision": row["listing_revision"]}),
    )
    with postgres_database.sessions.begin() as session:
        session.scalar(select(Image)).is_defect = True
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["publish_mode"] == "relist"
    assert row["publish_blocked"] == "原挂牌选图已变化，请先核对店铺图片再重新上架"
    res = admin.post(
        f"{path}/publish",
        json={**CREATE, "mode": "relist", "expected_revision": row["listing_revision"]},
    )
    assert res.status_code == 409
    assert res.json()["detail"] == row["publish_blocked"]
    with postgres_database.sessions() as session:
        assert len(session.scalars(select(XgjPublishJob)).all()) == 2


def test_multi_shop_independent_listings_non_pro_and_zero_stock(
    login_client, postgres_database, postgres_settings, users, monkeypatch
):
    postgres_settings.xgj_open_api_shop = "shop_a"
    postgres_settings.xgj_auto_stock_cap_enabled = False
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    sku_id = _seed_inventory(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        sku = session.get(SKU, sku_id)
        sku.qty_on_hand = 0
        img_a = session.scalar(select(Image).where(Image.pn_id == sku.pn_id))
        img_b = Image(
            pn_id=sku.pn_id,
            file_no=2,
            filename="second.jpg",
            oss_key="second.jpg",
            width=800,
            height=800,
            bytes=120,
            content_type="image/jpeg",
            sha256="b" * 64,
            source="upload",
        )
        session.add(img_b)
        session.add_all(
            [
                XianguanjiaAuthorization(
                    authorize_id=201,
                    shop_login="shop_b",
                    shop_name="二店",
                    identity_digest="b" * 64,
                    valid_until=int(time.time()) + 3600,
                    status="active",
                    is_pro=False,
                ),
                XianguanjiaAuthorization(
                    authorize_id=202,
                    shop_login="shop_a",
                    shop_name="一店",
                    identity_digest="a" * 64,
                    valid_until=int(time.time()) + 3600,
                    status="active",
                    is_pro=True,
                ),
            ]
        )
        session.flush()
        img_a_id, img_b_id = str(img_a.id), str(img_b.id)

    admin = login_client()
    # 零库存默认隐藏，开启 include_zero_stock 后可见并允许人工上架
    assert admin.get(INVENTORY_PATH).json()["total"] == 0
    inv = admin.get(INVENTORY_PATH, params={"include_zero_stock": "true"}).json()
    assert inv["auto_stock_cap_enabled"] is False
    assert {s["login"]: s["is_pro"] for s in inv["shops"]} == {"shop_a": True, "shop_b": False}
    (row,) = inv["items"]
    assert {img["id"] for img in row["gallery_images"]} == {img_a_id, img_b_id}

    publish = f"{INVENTORY_PATH}/{sku_id}/publish"
    # 普通号（is_pro=False）拒绝 quantity > 1
    assert (
        admin.post(
            publish,
            json={**CREATE, "shop": "shop_b", "quantity": 2},
        ).status_code
        == 422
    )
    # 同一 SKU 在 shop_a 与 shop_b 独立配置价量、标题、简介、封面顺序
    res_a = admin.post(
        publish,
        json={
            **CREATE,
            "shop": "shop_a",
            "quantity": 5,
            "price": 1500,
            "title": "一店专属标题",
            "description": "一店专属简介全文",
            "image_ids": [img_a_id, img_b_id],
        },
    )
    res_b = admin.post(
        publish,
        json={
            **CREATE,
            "shop": "shop_b",
            "quantity": 1,
            "price": 1800,
            "title": "二店专属标题",
            "description": "二店专属简介全文",
            "image_ids": [img_b_id, img_a_id],
        },
    )
    assert res_a.status_code == 202, res_a.text
    assert res_b.status_code == 202, res_b.text
    # 同一 (sku_id, shop_a) 重复 create 仍被 409 拒绝
    assert admin.post(publish, json={**CREATE, "shop": "shop_a"}).status_code == 409

    with postgres_database.sessions() as session:
        listings = session.scalars(
            select(CycleSellListing)
            .where(CycleSellListing.sku_id == sku_id)
            .order_by(CycleSellListing.shop_login)
        ).all()
        assert [row.shop_login for row in listings] == ["shop_a", "shop_b"]
        jobs = session.scalars(
            select(XgjPublishJob).order_by(XgjPublishJob.request["shop"].astext)
        ).all()
        assert [j.request["outer_id"] for j in jobs] == [str(sku_id), str(sku_id)]
        assert [j.request["title"] for j in jobs] == ["一店专属标题", "二店专属标题"]
        assert [j.request["image_keys"] for j in jobs] == [
            ["test.jpg", "second.jpg"],
            ["second.jpg", "test.jpg"],
        ]

    # 切店查询互不干扰，且 listings[] 返回双店记录
    row_all = admin.get(
        INVENTORY_PATH, params={"shop": "shop_a", "include_zero_stock": "true"}
    ).json()["items"][0]
    assert row_all["shop"] == "shop_a" and row_all["price"] == 1500
    assert {entry["shop"]: entry["price"] for entry in row_all["listings"]} == {
        "shop_a": 1500,
        "shop_b": 1800,
    }
    _complete_job(postgres_database, res_b)
    row_b = admin.get(INVENTORY_PATH, params={"shop": "shop_b"}).json()["items"][0]
    assert row_b["state"] == "published" and row_b["image_ids"] == [img_b_id, img_a_id]
    edited = admin.post(
        f"{INVENTORY_PATH}/{sku_id}/description",
        json={
            "shop": "shop_b",
            "description": "二店更新图文简介",
            "image_ids": [img_a_id],
            "expected_revision": row_b["listing_revision"],
        },
    )
    assert edited.status_code == 202, edited.text
    with postgres_database.sessions() as session:
        job = session.get(XgjPublishJob, UUID(edited.json()["job_id"]))
        assert job.request["mode"] == "description"
        assert job.request["image_keys"] == ["test.jpg"]


def test_listing_media_serves_multiple_shops_and_description_edits(
    postgres_database, postgres_settings, users
):
    sku_id = _seed_inventory(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        image = session.scalar(select(Image))
        image.oss_key = f"img/{image.pn_id}/cover-a.jpg"
        second = Image(
            pn_id=image.pn_id,
            file_no=2,
            filename="cover-b.jpg",
            oss_key=f"img/{image.pn_id}/cover-b.jpg",
            width=800,
            height=800,
            bytes=100,
            content_type="image/jpeg",
            sha256="c" * 64,
            source="upload",
        )
        session.add(second)
        session.add(
            XianguanjiaAuthorization(
                authorize_id=301,
                shop_login="shop_b",
                shop_name="二店",
                identity_digest="d" * 64,
                valid_until=int(time.time()) + 600,
                status="active",
            )
        )
        session.flush()
        key_a, key_b = image.oss_key, second.oss_key
        img_a_id, img_b_id = str(image.id), str(second.id)
    base = "https://shop.example/api/cycle-sell/listing-media"
    settings = Settings(
        database_url=postgres_settings.database_url,
        app_env="test",
        xgj_listing_media_enabled=True,
        xgj_open_api_enabled=True,
        xgj_open_api_shop="shop_a",
        xgj_open_api_image_base=base,
        xgj_open_api_province=110000,
        xgj_open_api_city=110100,
        xgj_open_api_district=110108,
        xgj_open_api_express_fee_cents=0,
        xgj_open_api_app_key="test-app",
        xgj_open_api_app_secret="test-secret",
    )
    storage = Mock(spec=Storage)
    storage.signed_get.return_value = "https://oss.example/signed"
    app = create_app(settings, database=postgres_database, storage=storage)
    with TestClient(app, follow_redirects=False) as shopper:
        login = shopper.post(
            "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
        )
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        res_a = shopper.post(
            f"{INVENTORY_PATH}/{sku_id}/publish",
            json={**CREATE, "shop": "shop_a", "image_ids": [img_a_id]},
            headers=headers,
        )
        res_b = shopper.post(
            f"{INVENTORY_PATH}/{sku_id}/publish",
            json={**CREATE, "shop": "shop_b", "image_ids": [img_b_id]},
            headers=headers,
        )
        assert res_a.status_code == 202 and res_b.status_code == 202
        # 模拟 worker 已进入 creating/已获得远端商品 ID，才允许平台抓取确认的选图
        with postgres_database.sessions.begin() as session:
            for resp, ext_id in ((res_a, "100"), (res_b, "101")):
                j = session.get(XgjPublishJob, UUID(resp.json()["job_id"]))
                j.status = "running"
                j.result = {"phase": "creating", "external_listing_id": ext_id}
        shopper.cookies.clear()
        assert shopper.head(f"{base}/{quote(key_a, safe='/')}").status_code == 200
        assert shopper.head(f"{base}/{quote(key_b, safe='/')}").status_code == 200
        # description 换图中的 queued 任务同样可被平台抓取
        with postgres_database.sessions.begin() as session:
            job_b = session.get(XgjPublishJob, UUID(res_b.json()["job_id"]))
            job_b.status = "done"
            session.add(
                XgjPublishJob(
                    listing_id=job_b.listing_id,
                    part_id=None,
                    condition_bucket="good",
                    status="queued",
                    action="publish",
                    request={
                        "route": "xgj_open_api",
                        "mode": "description",
                        "shop": "shop_b",
                        "outer_id": str(sku_id),
                        "product_id": "101",
                        "listing_status": "published",
                        "previous_content": "旧简介",
                        "content": "新简介",
                        "image_keys": [key_a],
                    },
                    publish_way=1,
                    confirmed_by=users["admin"].id,
                    confirmed_at=now_utc(),
                )
            )
            session.query(XianguanjiaAuthorization).filter_by(shop_login="shop_b").update(
                {"status": "disabled"}
            )
        assert shopper.head(f"{base}/{quote(key_b, safe='/')}").status_code == 404
        assert shopper.head(f"{base}/{quote(key_a, safe='/')}").status_code == 200
