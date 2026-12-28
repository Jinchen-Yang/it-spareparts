"""开放平台 worker 离线验证：HTTP 模拟，任务与挂牌走 PostgreSQL。"""

import hashlib
import json
from datetime import timedelta

import httpx
import pytest

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, now_utc
from app.xgj.open_api import OpenApi
from app.xgj.open_worker import (
    MAX_POLLS,
    LeaseLost,
    claim,
    process_one,
    record_step,
    sync_categories,
)
from app.xianguanjia_models import XgjPublishJob, XianguanjiaCategory


def provider_settings() -> Settings:
    return Settings(
        xgj_open_api_enabled=True,
        xgj_open_api_app_key="test-app",
        xgj_open_api_app_secret="test-secret",
        xgj_open_api_shop="test-shop",
        xgj_open_api_province=110000,
        xgj_open_api_city=110100,
        xgj_open_api_district=110108,
        xgj_open_api_image_base="https://gallery.example.com/assets/",
        xgj_open_api_express_fee_cents=0,
    )


def envelope(data):
    return httpx.Response(200, json={"code": 0, "data": data})


def seed_listing(sessions, users):
    with sessions.begin() as session:
        pn = PN(pn_norm="TEST-123", pn_display="TEST-123", created_by=users["admin"].id)
        session.add(pn)
        session.flush()
        sku = SKU(pn_id=pn.id, grade="good", qty_on_hand=5)
        session.add(sku)
        session.flush()
        listing = CycleSellListing(
            pn_id=pn.id,
            sku_id=sku.id,
            shop_login="test-shop",
            condition_bucket="good",
            part_id=None,
        )
        session.add(listing)
        session.flush()
        job = XgjPublishJob(
            listing_id=listing.id,
            part_id=None,
            condition_bucket="good",
            request={
                "route": "xgj_open_api",
                "mode": "create",
                "shop": "test-shop",
                "outer_id": str(sku.id),
                "channel_cat_id": "test-leaf",
                "title": "TEST-123 内存",
                "description": "内存商品说明",
                "qty": 3,
                "list_price_cents": 550,
                "image_keys": ["gallery/主图 1.png", "gallery/second.png"],
            },
            publish_way=1,
            confirmed_by=users["admin"].id,
            confirmed_at=now_utc(),
        )
        session.add(job)
        session.flush()
        return listing.id, job.id, str(sku.id)


def make_job_due(sessions, job_id):
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.available_at = job.locked_until = now_utc() - timedelta(seconds=1)


def test_open_api_signs_exact_wire_body():
    settings = provider_settings()

    def handler(request):
        assert request.url.host == "open.goofish.pro"
        assert request.url.path == "/api/open/product/create"
        assert request.url.params["appid"] == "test-app"
        assert request.content == '{"title":"测试商品"}'.encode()
        body_md5 = hashlib.md5(request.content, usedforsecurity=False).hexdigest()
        signature = f"test-app,{body_md5},{request.url.params['timestamp']},test-secret"
        assert (
            request.url.params["sign"]
            == hashlib.md5(signature.encode(), usedforsecurity=False).hexdigest()
        )
        return envelope({"product_id": 100})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = OpenApi(client, settings)
        assert api.post("product/create", {"title": "测试商品"}) == {"product_id": 100}


@pytest.mark.parametrize(
    ("complete_copy", "require_readback"),
    [(None, False), ("仅使用这句新简介\n保留换行", True), ("默认商品简介", False)],
)
def test_publish_checkpoints_and_confirms_remote_state(
    postgres_database, users, complete_copy, require_readback
):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    expected_content = complete_copy or "TEST-123 内存\n内存商品说明"
    if complete_copy:
        with sessions.begin() as session:
            job = session.get(XgjPublishJob, job_id)
            job.request = {
                **job.request, "content": complete_copy,
                "require_content_readback": require_readback,
            }
    settings = provider_settings()
    calls = []
    remote_status = 21
    shop_status = 0

    def handler(request):
        route = request.url.path
        payload = json.loads(request.content)
        calls.append(route)
        if route.endswith("/create"):
            assert payload["stock"] == 3
            assert payload["price"] == 550
            assert payload["outer_id"] == outer_id
            shop = payload["publish_shop"][0]
            assert shop["images"][0].endswith("/gallery/%E4%B8%BB%E5%9B%BE%201.png")
            assert shop["content"] == expected_content
            return envelope({"product_id": 42, "product_status": 21})
        if route.endswith("/publish"):
            assert payload == {"product_id": 42, "user_name": ["test-shop"]}
            with sessions() as session:
                assert session.get(CycleSellListing, listing_id).external_listing_id == "42"
            return envelope({})
        assert route.endswith("/detail")
        return envelope(
            {
                "product_id": 42,
                "product_status": remote_status,
                "outer_id": outer_id,
                "price": 550,
                "stock": 3,
                "publish_status": 3,
                "publish_shop": [
                    {
                        "user_name": "test-shop",
                        "item_id": "99",
                        "status": shop_status,
                        **({"content": expected_content} if require_readback else {}),
                    }
                ],
            }
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = OpenApi(client, settings)
        assert process_one(sessions, api, settings) == job_id
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "running"
            listing = session.get(CycleSellListing, listing_id)
            assert listing.publish_status == "draft"
            assert listing.list_price_cents is None
        make_job_due(sessions, job_id)
        process_one(sessions, api, settings)
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "running"
        remote_status = 22
        make_job_due(sessions, job_id)
        process_one(sessions, api, settings)
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "running"
            assert session.get(CycleSellListing, listing_id).publish_status == "draft"
        shop_status = 1
        make_job_due(sessions, job_id)
        process_one(sessions, api, settings)
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "done"
            listing = session.get(CycleSellListing, listing_id)
            assert listing.publish_status == "published"
            assert listing.list_price_cents == 550
            assert listing.publish_detail["result"]["item_id"] == "99"
            assert session.get(SKU, listing.sku_id).qty_on_hand == 5
    assert [path.rsplit("/", 1)[1] for path in calls] == [
        "create",
        "detail",
        "publish",
        "detail",
        "detail",
        "detail",
    ]


def test_ambiguous_create_is_never_replayed(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    settings = provider_settings()
    requests = []

    def handler(request):
        requests.append(request.url.path)
        raise httpx.ReadTimeout("模拟答复丢失", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = OpenApi(client, settings)
        process_one(sessions, api, settings)
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) is None
    assert requests == ["/api/open/product/create"]
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed"
        assert job.result["needs_review"]
        assert "模拟答复丢失" not in job.error


def test_uncertain_create_remains_blocked_after_shop_switch(postgres_database, users):
    sessions = postgres_database.sessions
    listing_id, job_id, _ = seed_listing(sessions, users)
    shopping_a = provider_settings()
    shopping_b = shopping_a.model_copy(update={"xgj_open_api_shop": "another-shop"})
    attempted = []

    def handler(request):
        attempted.append(request.url.path)
        # The provider may have accepted the create, but the worker exits before a reply.
        raise SystemExit("worker stopped")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SystemExit, match="worker stopped"):
            process_one(sessions, OpenApi(client, shopping_a), shopping_a)
        with sessions() as session:
            job = session.get(XgjPublishJob, job_id)
            assert job.status == "running"
            assert job.result["phase"] == "creating"
            assert session.get(CycleSellListing, listing_id).external_listing_id is None

        make_job_due(sessions, job_id)
        assert process_one(sessions, OpenApi(client, shopping_b), shopping_b) == job_id
        with sessions() as session:
            job = session.get(XgjPublishJob, job_id)
            assert job.status == "failed"
            assert job.result["phase"] == "creating"
            assert job.result["needs_review"] is True
        assert process_one(sessions, OpenApi(client, shopping_a), shopping_a) is None

    assert attempted == ["/api/open/product/create"]


def test_explicit_create_rejection_does_not_require_manual_review(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    settings = provider_settings()

    def handler(request):
        assert request.url.path == "/api/open/product/create"
        return httpx.Response(200, json={"code": 300, "msg": "fixture rejection"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert process_one(sessions, OpenApi(client, settings), settings) == job_id
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed"
        assert job.result["needs_review"] is False


def test_category_sync_keeps_leaf_ids_and_updates_labels(postgres_database):
    sessions = postgres_database.sessions
    name = "服务器"

    def handler(request):
        assert json.loads(request.content) == {"item_biz_type": 2, "sp_biz_type": 9}
        return envelope({"list": [{"channel_cat_id": "leaf-1", "channel_cat_name": name}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = OpenApi(client, provider_settings())
        assert sync_categories(sessions, api) == 1
        name = "电脑服务器"
        assert sync_categories(sessions, api) == 1

    with sessions() as session:
        category = session.get(XianguanjiaCategory, (0, "leaf-1"))
        assert category.name == "电脑服务器"


def test_expired_worker_cannot_advance_job(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    stale = claim(sessions)
    make_job_due(sessions, job_id)
    current = claim(sessions)
    record_step(sessions, current, {"phase": "creating"})
    with pytest.raises(LeaseLost):
        record_step(sessions, stale, {"phase": "ready_to_publish"})
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).result == {"phase": "creating"}


@pytest.mark.parametrize(
    "readback", ["missing", "changed", "unavailable", "missing_title", "changed_title"]
)
def test_new_product_with_unverified_copy_is_held_for_review(postgres_database, users, readback):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.request = {
            **job.request, "content": "需要发布的简介", "require_content_readback": True,
            "require_title_readback": readback.endswith("_title"),
        }
    calls = []

    def provider(request):
        endpoint = request.url.path.rsplit("/", 1)[1]
        calls.append(endpoint)
        if endpoint == "create":
            return envelope({"product_id": 42, "product_status": 21})
        assert endpoint == "detail"
        if readback == "unavailable":
            raise httpx.ReadTimeout("simulated detail timeout")
        shop = {"user_name": "test-shop", "status": 2}
        if readback == "changed":
            shop["content"] = "其他简介"
        if readback.endswith("_title"):
            shop["content"] = "需要发布的简介"
        if readback == "changed_title":
            shop["title"] = "坏件 · TEST-123"
        return envelope({
            "product_id": 42,
            "product_status": 21,
            "outer_id": outer_id,
            "price": 550,
            "stock": 3,
            "publish_shop": [shop],
        })

    settings = provider_settings()
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        api = OpenApi(client, settings)
        assert process_one(sessions, api, settings) == job_id
        if not readback.startswith("changed"):
            for _ in range(MAX_POLLS - 1):
                with sessions() as session:
                    assert session.get(XgjPublishJob, job_id).status == "running"
                make_job_due(sessions, job_id)
                assert process_one(sessions, api, settings) == job_id
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        listing = session.get(CycleSellListing, listing_id)
        assert job.status == "failed"
        assert job.result["needs_review"] is True
        assert listing.external_listing_id == "42"
        assert listing.publish_status == "draft"
    assert calls == ["create"] + ["detail"] * (1 if readback.startswith("changed") else MAX_POLLS)


@pytest.mark.parametrize(
    ("action", "mode", "operation", "target_status", "requested_qty", "remote_qty"),
    [
        ("publish", "update", "/api/open/product/edit/stock", "published", 3, 2),
        ("publish", "update", "/api/open/product/edit", "published", 2, 1),
        ("publish", "update", None, "published", 3, 1),
        ("delist", None, "/api/open/product/downShelf", "offline", 3, 2),
    ],
)
def test_existing_listing_waits_for_provider_readback(
    postgres_database, users, action, mode, operation, target_status, requested_qty, remote_qty
):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.action = action
        job.request = {**job.request, "mode": mode, "product_id": "42", "qty": requested_qty}
        listing = session.get(CycleSellListing, listing_id)
        listing.external_listing_id = "42"
        listing.publish_status = "published"
        listing.publish_detail = {
            "request": {**job.request, "qty": 2, "list_price_cents": 500},
            "result": {"item_id": "99"},
        }
        listing.list_price_cents = 500
    calls = []
    readback = False

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path == operation:
            expected = {"product_id": 42}
            if mode == "update":
                expected["price"] = 550
                if requested_qty != 2:
                    expected["stock"] = requested_qty
            assert json.loads(request.content) == expected
            return envelope({})
        assert path.endswith("/detail")
        return envelope(
            {
                "product_id": 42,
                "product_status": 31 if action == "delist" and readback else 22,
                "outer_id": outer_id,
                "price": 550 if readback else 500,
                "stock": requested_qty if readback and requested_qty != 2 else remote_qty,
                "publish_shop": [
                    {
                        "user_name": "test-shop",
                        "item_id": None if action == "delist" and readback else "99",
                        "status": 0 if action == "delist" and readback else 1,
                    }
                ],
            }
        )

    settings = provider_settings().model_copy(
        update={"xgj_auto_stock_cap_enabled": operation is None}
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = OpenApi(client, settings)
        process_one(sessions, api, settings)
        with sessions() as session:
            job = session.get(XgjPublishJob, job_id)
            listing = session.get(CycleSellListing, listing_id)
            assert listing.publish_status == "published"
            assert listing.list_price_cents == 500
            if operation is None:
                assert job.status == "failed"
                assert "剩余数量已变化" in job.error
                assert calls == ["/api/open/product/detail"]
                return
            assert job.status == "running"
        readback = True
        make_job_due(sessions, job_id)
        process_one(sessions, api, settings)
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).status == "done"
        listing = session.get(CycleSellListing, listing_id)
        assert listing.publish_status == target_status
        assert listing.publish_detail["result"]["item_id"] == "99"
        assert listing.list_price_cents == (550 if mode == "update" else 500)
        if mode == "update":
            confirmed_qty = requested_qty if requested_qty != 2 else remote_qty
            assert listing.publish_detail["request"]["qty"] == confirmed_qty
        assert session.get(SKU, listing.sku_id).qty_on_hand == 5
    assert calls == ["/api/open/product/detail", operation, "/api/open/product/detail"]


@pytest.mark.parametrize(
    ("status", "remote_status", "problem"),
    [
        ("published", 22, None),
        ("offline", 31, None),
        ("draft", 21, None),
        ("published", 22, "ambiguous_response"),
        ("published", 22, "changed_content"),
        ("published", 22, "edit_title"),
        ("published", 22, "changed_title"),
        ("published", 22, "unsafe_remote_title"),
        ("published", 22, "missing_content"),
        ("published", 22, "relative_image"),
        ("published", 22, "missing_location"),
        ("published", 22, "other_shop"),
        ("published", 22, "already_updated"),
    ],
)
def test_edit_description_only_rewrites_confirmed_content(
    postgres_database, users, status, remote_status, problem
):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    original = "TEST-123 内存\n内存商品说明"
    revised = "新简介\n支持原样换行"
    changing_title = problem in {"edit_title", "changed_title"}
    revised_title = "TEST-123 IBM 内存"
    old_title = "坏件 · TEST-123"
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        listing = session.get(CycleSellListing, listing_id)
        listing.external_listing_id = "42"
        listing.publish_status = status
        listing.list_price_cents = 550
        listing.publish_detail = {
            "route": "xgj_open_api",
            "shop": "test-shop",
            "request": job.request,
            "result": {"item_id": "99"},
        }
        job.request = {
            "route": "xgj_open_api",
            "mode": "description",
            "shop": "test-shop",
            "outer_id": outer_id,
            "product_id": "42",
            "listing_status": status,
            "previous_content": original,
            "content": revised,
            **({"previous_title": old_title, "title": revised_title} if changing_title else {}),
        }

    calls = []
    readback = False
    shop_fields = {
        "user_name": "test-shop",
        "images": ["https://img.alicdn.com/existing.jpg", "http://img.alicdn.com/second.jpg"],
        "title": old_title if changing_title else "保留的店铺标题",
        "province": 110000,
        "city": 110100,
        "district": 110105,
        "service_support": "SDR",
        "white_images": "https://img.alicdn.com/existing-white.jpg",
        "express_way": 3,
        "is_self_pickup": False,
    }

    def provider(request):
        endpoint = request.url.path.rsplit("/", 1)[1]
        calls.append(endpoint)
        if endpoint == "edit":
            assert json.loads(request.content) == {
                "product_id": 42,
                "publish_shop": [
                    {
                        **shop_fields,
                        **({"title": revised_title} if changing_title else {}),
                        "images": [
                            "https://img.alicdn.com/existing.jpg",
                            "https://img.alicdn.com/second.jpg",
                        ],
                        "content": revised,
                    }
                ],
            }
            if problem == "ambiguous_response":
                raise httpx.ReadTimeout("simulated uncertain response")
            return envelope({"product_status": 80})
        assert endpoint == "detail"
        shop = {
            **shop_fields,
            "content": revised if readback else original,
            "status": 1 if remote_status == 22 else 0,
            "item_id": "99",
        }
        if problem == "changed_title":
            shop["title"] = "其他渠道已经改过的商品标题"
        if problem == "unsafe_remote_title":
            shop["title"] = old_title
        if problem == "edit_title":
            # 仅简介回读匹配，仍需等到标题更新，不提前把本地快照标为成功。
            if readback:
                shop["title"] = revised_title
            if "edit" in calls:
                shop["content"] = revised
        if problem == "changed_content":
            shop["content"] = "已被其他渠道修改"
        if problem == "missing_content":
            del shop["content"]
        if problem == "relative_image":
            shop["images"] = ["product/existing.jpg"]
        if problem == "missing_location":
            del shop["district"]
        if problem == "already_updated":
            shop["content"] = revised
            shop["images"] = ["product/existing.jpg"]
        shops = [shop, {"user_name": "other-shop"}] if problem == "other_shop" else [shop]
        return envelope({
            "product_id": 42,
            "product_status": remote_status,
            "outer_id": outer_id,
            "price": 550,
            "stock": 1,
            "publish_shop": shops,
        })

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        settings = provider_settings()
        api = OpenApi(client, settings)
        assert process_one(sessions, api, settings) == job_id
        with sessions() as session:
            listing = session.get(CycleSellListing, listing_id)
            job = session.get(XgjPublishJob, job_id)
            if problem == "already_updated":
                assert job.status == "done"
                assert listing.publish_detail["request"]["content"] == revised
                assert calls == ["detail"]
                return
            assert "content" not in listing.publish_detail["request"]
            if problem in {
                "changed_content", "missing_content", "relative_image", "missing_location",
                "other_shop", "changed_title", "unsafe_remote_title",
            }:
                assert job.status == "failed"
                assert calls == ["detail"]
                return
            assert job.status == "running"
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "running"
        readback = True
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id

    assert calls == ["detail", "edit", "detail", "detail"]
    with sessions() as session:
        listing = session.get(CycleSellListing, listing_id)
        assert session.get(XgjPublishJob, job_id).status == "done"
        assert listing.publish_status == status
        assert listing.list_price_cents == 550
        assert listing.publish_detail["request"]["content"] == revised
        assert listing.publish_detail["request"]["qty"] == 3
        if changing_title:
            assert listing.publish_detail["request"]["title"] == revised_title
        assert listing.publish_detail["request"]["channel_cat_id"] == "test-leaf"
        assert listing.publish_detail["result"] == {"item_id": "99"}
        assert session.get(SKU, listing.sku_id).qty_on_hand == 5


@pytest.mark.parametrize("remote_status", [23, 33, 36])
def test_delist_converges_when_remote_already_offline(postgres_database, users, remote_status):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.action = "delist"
        job.request = {**job.request, "mode": None, "product_id": "42"}
        listing = session.get(CycleSellListing, listing_id)
        listing.external_listing_id = "42"
        listing.publish_status = "published"
        listing.publish_detail = {
            "shop": "test-shop",
            "request": {**job.request, "qty": 2, "list_price_cents": 500},
            "result": {"item_id": "99"},
        }
    calls = []

    def handler(request):
        calls.append(request.url.path)
        assert request.url.path.endswith("/detail")
        return envelope(
            {
                "product_id": 42,
                "product_status": remote_status,
                "outer_id": outer_id,
                "price": 500,
                "stock": 2,
                "publish_shop": [{"user_name": "test-shop", "item_id": None, "status": 0}],
            }
        )

    settings = provider_settings()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert process_one(sessions, OpenApi(client, settings), settings) == job_id
    assert calls == ["/api/open/product/detail"]
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).status == "done"
        assert session.get(CycleSellListing, listing_id).publish_status == "offline"


def test_edit_description_with_image_keys_replaces_images_and_waits_readback(
    postgres_database, users
):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    original = "TEST-123 内存\n内存商品说明"
    revised = "换图后的新简介"
    new_keys = ["gallery/cover-b.png", "gallery/second.png"]
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        listing = session.get(CycleSellListing, listing_id)
        listing.external_listing_id = "42"
        listing.publish_status = "published"
        listing.list_price_cents = 550
        listing.publish_detail = {
            "route": "xgj_open_api",
            "shop": "test-shop",
            "request": job.request,
            "result": {"item_id": "99"},
        }
        job.request = {
            "route": "xgj_open_api",
            "mode": "description",
            "shop": "test-shop",
            "outer_id": outer_id,
            "product_id": "42",
            "listing_status": "published",
            "previous_content": original,
            "content": revised,
            "image_keys": new_keys,
        }
    calls = []
    readback = False
    shop_fields = {
        "user_name": "test-shop",
        "images": ["https://img.alicdn.com/old.jpg"],
        "title": "保留的店铺标题",
        "province": 110000,
        "city": 110100,
        "district": 110105,
    }
    expected_urls = [
        "https://gallery.example.com/assets/gallery/cover-b.png",
        "https://gallery.example.com/assets/gallery/second.png",
    ]

    def provider(request):
        endpoint = request.url.path.rsplit("/", 1)[1]
        calls.append(endpoint)
        if endpoint == "edit":
            payload = json.loads(request.content)
            assert payload["publish_shop"][0]["images"] == expected_urls
            assert payload["publish_shop"][0]["content"] == revised
            return envelope({"product_status": 80})
        assert endpoint == "detail"
        return envelope(
            {
                "product_id": 42,
                "product_status": 22,
                "outer_id": outer_id,
                "price": 550,
                "stock": 3,
                "publish_shop": [
                    {
                        **shop_fields,
                        "content": revised if readback else original,
                        "images": (
                            ["https://img.alicdn.com/rehost-1.jpg", "https://img.alicdn.com/rehost-2.jpg"]
                            if readback
                            else shop_fields["images"]
                        ),
                        "status": 1,
                        "item_id": "99",
                    }
                ],
            }
        )

    settings = provider_settings()
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        api = OpenApi(client, settings)
        assert process_one(sessions, api, settings) == job_id
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id
        readback = True
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id

    assert calls == ["detail", "edit", "detail", "detail"]
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).status == "done"
        listing = session.get(CycleSellListing, listing_id)
        assert listing.publish_detail["request"]["content"] == revised
        assert listing.publish_detail["request"]["image_keys"] == new_keys


def test_edit_description_image_swap_rejects_unchanged_same_length_readback(
    postgres_database, users
):
    sessions = postgres_database.sessions
    listing_id, job_id, outer_id = seed_listing(sessions, users)
    original = "TEST-123 内存\n内存商品说明"
    revised = "等长换图后的简介"
    old_urls = ["https://img.alicdn.com/old-1.jpg", "https://img.alicdn.com/old-2.jpg"]
    new_urls = ["https://img.alicdn.com/new-1.jpg", "https://img.alicdn.com/new-2.jpg"]
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        listing = session.get(CycleSellListing, listing_id)
        listing.external_listing_id = "42"
        listing.publish_status = "published"
        listing.list_price_cents = 550
        listing.publish_detail = {
            "route": "xgj_open_api",
            "shop": "test-shop",
            "request": job.request,
            "result": {"item_id": "99"},
        }
        job.request = {
            "route": "xgj_open_api",
            "mode": "description",
            "shop": "test-shop",
            "outer_id": outer_id,
            "product_id": "42",
            "listing_status": "published",
            "previous_content": original,
            "content": revised,
            "image_keys": ["gallery/new-1.png", "gallery/new-2.png"],
        }
    stage = {"images": old_urls, "content": original}
    calls = []

    def provider(request):
        endpoint = request.url.path.rsplit("/", 1)[1]
        calls.append(endpoint)
        if endpoint == "edit":
            return envelope({"product_status": 80})
        return envelope(
            {
                "product_id": 42,
                "product_status": 22,
                "outer_id": outer_id,
                "price": 550,
                "stock": 3,
                "publish_shop": [
                    {
                        "user_name": "test-shop",
                        "title": "保留的店铺标题",
                        "province": 110000,
                        "city": 110100,
                        "district": 110105,
                        "content": stage["content"],
                        "images": stage["images"],
                        "status": 1,
                        "item_id": "99",
                    }
                ],
            }
        )

    settings = provider_settings()
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        api = OpenApi(client, settings)
        assert process_one(sessions, api, settings) == job_id
        # 简介已更新但图片仍是等长旧图 URL，必须继续等待不能误判 done
        stage["content"] = revised
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id
        with sessions() as session:
            assert session.get(XgjPublishJob, job_id).status == "running"
        # 远端图片 URL 更新后才确认完成
        stage["images"] = new_urls
        make_job_due(sessions, job_id)
        assert process_one(sessions, api, settings) == job_id
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).status == "done"
