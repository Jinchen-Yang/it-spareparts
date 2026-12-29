"""对客商品信息只说型号和规格，保留内部档位及既有挂牌。"""

import json
from hashlib import sha256
from uuid import UUID

import pytest
from test_xgj_inventory import CREATE, INVENTORY_PATH, _complete_job, _seed_inventory
from test_xgj_open_worker import provider_settings

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU
from app.services.storage import MemoryStorage
from app.xgj.listing_description import (
    standard_listing_copy,
    validate_listing_description,
    validate_listing_title,
)
from app.xgj.open_worker import JobError, check_stock, claim, create_payload, process_one
from app.xianguanjia_models import XgjPublishJob

OLD = (
    "坏件 · 00WG691\n本商品按坏件出售，具体故障情况未知，不承诺可正常工作。"
    "商品来源网页仅证明该型号资料，不证明本件实物的真伪、成色或检测结果。"
)


@pytest.mark.parametrize(
    "old",
    [
        OLD,
        "好件 · 00WG691",
        "坏　件 · 00WG691",
        "坏\u200b件 · 00WG691",
        "已修复，可正常工作",
        "不承诺可正常运行",
        "已维修，功能正常",
        "维修退回",
        "商品来源网页仅证明该型号资料",
        "真伪及成色以实物为准",
        "成色九五新",
        "99新",
        "00WG691 99新",
        "返修后已测",
        "显卡tested working",
        "显卡for parts出售",
        "for parts only",
        "Tested working",
        "卖家承诺全新",
    ],
)
def test_customer_copy_rejects_grade_or_physical_claim(old):
    with pytest.raises(ValueError):
        validate_listing_description(old)


@pytest.mark.parametrize(
    ("title", "content"),
    [("坏件 · 00WG691", "00WG691 IBM 硬盘"), ("00WG691 IBM 硬盘", OLD)],
)
def test_old_queued_content_never_reaches_marketplace(title, content):
    payload = {
        "pn_id": "placeholder",
        "title": title,
        "content": content,
        "image_keys": ["part.jpg"],
        "channel_cat_id": "memory",
        "outer_id": "SKU-1",
        "qty": 1,
        "list_price_cents": 500,
    }
    with pytest.raises(JobError):
        create_payload(payload, provider_settings())


def test_old_bad_sku_drafts_do_not_leak_to_either_grade(
    login_client, postgres_settings, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    with postgres_database.sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        pn = db.get(PN, sku.pn_id)
        pn.pn_display = pn.pn_norm = "00WG691"
        pn.brand, pn.category_minor = "IBM", "机械硬盘"
        pn.summary = OLD
        pn.specs = {
            "capacity": "1.2TB",
            "接口": "SAS",
            "转速": "10000rpm",
            "维修记录": "内部维修单",
            "产地": "不可展示",
            "频率": "已修复",
        }
        sku.title = "好件 · 00WG691"
        sku.description = OLD
        db.add(
            SKU(
                pn_id=pn.id,
                grade="bad",
                qty_on_hand=3,
                title="坏件 · 00WG691",
                description=OLD,
                desc_status="ai_filled",
            )
        )
    admin = login_client()
    good, bad = admin.get(INVENTORY_PATH).json()["items"]
    assert {good["quality"], bad["quality"]} == {"good", "bad"}
    assert good["title"] == bad["title"]
    body = good["listing_description"]
    assert body == bad["listing_description"]
    admin.app.state.storage = MemoryStorage()
    response = admin.get("/api/pn/" + bad["pn_id"])
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["listing_copy"] == {"title": bad["title"], "description": body}
    assert body.startswith("00WG691") and body.endswith("细节详聊。")
    assert all(x in body for x in ("IBM", "机械硬盘", "SAS", "1.2TB", "10000"))
    assert all(x not in body for x in ("坏件", "好件", "内部", "修复", "不可展示", "网页"))
    path = f"{INVENTORY_PATH}/{bad['sku_id']}/publish"
    assert admin.post(path, json={**CREATE, "description": OLD}).status_code == 422
    queued = admin.post(path, json=CREATE)
    assert queued.status_code == 202, queued.text
    with postgres_database.sessions() as db:
        request = db.get(XgjPublishJob, UUID(queued.json()["job_id"])).request
        assert (request["title"], request["content"]) == (bad["title"], body)
        assert db.get(SKU, UUID(bad["sku_id"])).description == OLD
    _complete_job(postgres_database, queued)


def test_existing_listing_needs_explicit_title_and_live_revision(
    login_client, postgres_settings, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}"
    _complete_job(postgres_database, admin.post(f"{path}/publish", json=CREATE))
    with postgres_database.sessions.begin() as db:
        listing = db.query(CycleSellListing).one()
        listing.publish_status = "offline"
        request = {**listing.publish_detail["request"], "title": "坏件 · TEST-PN", "content": OLD}
        listing.publish_detail = {**listing.publish_detail, "request": request}
    (row,) = admin.get(INVENTORY_PATH).json()["items"]
    assert row["listing_description"] == OLD and row["title"] == "坏件 · TEST-PN"
    assert row["suggested_title"] == "TEST-PN 内存"
    assert row["suggested_description"] == "TEST-PN 内存\n细节详聊。"
    relist = {**CREATE, "expected_revision": row["listing_revision"], "mode": "relist"}
    assert row["publish_blocked"] and "编辑" in row["publish_blocked"]
    assert admin.post(f"{path}/publish", json=relist).status_code == 409
    endpoint = f"{path}/description"
    body = {
        "description": row["suggested_description"],
        "expected_revision": row["listing_revision"],
    }
    assert admin.post(endpoint, json=body).status_code == 409
    assert admin.post(endpoint, json={**body, "title": "好件 TEST-PN"}).status_code == 422
    payload = {**body, "title": row["suggested_title"]}
    assert (
        login_client("staff")
        .post(endpoint, json=payload, headers={"X-CSRF-Token": "invalid"})
        .status_code
        == 403
    )
    queued = login_client("staff").post(endpoint, json=payload)
    assert queued.status_code == 202, queued.text
    assert admin.post(endpoint, json=payload).status_code == 409
    with postgres_database.sessions() as db:
        job = db.get(XgjPublishJob, UUID(queued.json()["job_id"]))
        assert job.confirmed_by == users["staff"].id
        assert job.request["title"] == row["suggested_title"]
        assert job.request["previous_title"] == "坏件 · TEST-PN"
        assert job.request["previous_content"] == OLD
        assert db.get(CycleSellListing, job.listing_id).publish_detail["request"] == request


@pytest.mark.parametrize(
    ("number", "status", "title", "description", "expected_title", "expected_body"),
    [
        ("TEST-PN", "ai_filled", "AI 自动标题", "AI 自动简介", "TEST-PN", "TEST-PN"),
        ("A1", "confirmed", "", "", "A1", "PN：A1"),
        ("TEST-PN", "confirmed", "好件", OLD, "TEST-PN", "TEST-PN"),
        ("TEST-PN", "confirmed", "手填标题", "短", "手填标题", "TEST-PN"),
        ("TEST-PN", "confirmed", "", "手填简介", "TEST-PN", "手填简介"),
    ],
)
def test_listing_without_specs_uses_pn_and_keeps_valid_manual_fields(
    number,
    status,
    title,
    description,
    expected_title,
    expected_body,
    login_client,
    postgres_settings,
    postgres_database,
    users,
    monkeypatch,
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}/publish"
    with postgres_database.sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        pn = db.get(PN, sku.pn_id)
        pn.category_minor, pn.summary, pn.brand = "", OLD, "IBM"
        pn.pn_display = pn.pn_norm = number
        sku.title, sku.description, sku.desc_status = title, description, status
    (row,) = admin.get(INVENTORY_PATH).json()["items"]
    assert row["images"] and not row["publish_blocked"]
    assert (row["title"], row["listing_description"]) == (expected_title, expected_body)
    payload = {**CREATE, "content_revision": row["content_revision"], "price": 2865}
    assert admin.post(path, json={**payload, "price": 0}).status_code == 422
    assert admin.post(path, json={**payload, "description": OLD}).status_code == 422
    queued = admin.post(path, json=payload)
    assert queued.status_code == 202, queued.text
    with postgres_database.sessions() as db:
        request = db.get(XgjPublishJob, UUID(queued.json()["job_id"])).request
        assert (request["title"], request["content"]) == (expected_title, expected_body)
        assert request["list_price_cents"] == 2865
        sku = db.get(SKU, sku_id)
        assert (sku.title, sku.description, sku.desc_status) == (title, description, status)


def test_invalid_combination_of_catalog_fields_falls_back_to_safe_pn(
    login_client, postgres_settings, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    with postgres_database.sessions.begin() as db:
        pn = db.get(PN, db.get(SKU, sku_id).pn_id)
        # 合成后“123 新华三”会被成色过滤命中，PN 本身可用。
        pn.pn_display = pn.pn_norm = "123"
        pn.brand = "新华三"
    admin = login_client()
    (row,) = admin.get(INVENTORY_PATH).json()["items"]
    assert not row["publish_blocked"]
    assert (row["title"], row["listing_description"]) == ("123", "PN：123")
    assert admin.post(f"{INVENTORY_PATH}/{sku_id}/publish", json=CREATE).status_code == 202


def test_cleared_description_defaults_to_pn_and_can_be_edited_for_listing(
    login_client, postgres_settings, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}/publish"
    with postgres_database.sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        pn = db.get(PN, sku.pn_id)
        sku.description = ""
        pn.ai_field_revisions = {"good_description": 5}
    (row,) = admin.get(INVENTORY_PATH).json()["items"]
    assert not row["publish_blocked"] and row["listing_description"] == "TEST-PN"
    queued = admin.post(path, json={**CREATE, "description": "手填的商品简介"})
    assert queued.status_code == 202, queued.text
    with postgres_database.sessions() as db:
        request = db.get(XgjPublishJob, UUID(queued.json()["job_id"])).request
        assert request["content"] == "手填的商品简介"
        assert db.get(SKU, sku_id).description == ""


@pytest.mark.parametrize(
    ("category", "status", "source_title", "source_body"),
    [
        ("内存", "pending", "TEST-PN 内存", "TEST-PN 内存\n细节详聊。"),
        ("", "ai_filled", "TEST-PN", "TEST-PN\n细节详聊。"),
        ("内存", "confirmed", "", ""),
    ],
)
def test_legacy_worker_accepts_verified_pn_fallback_and_rejects_stale_copy(
    category,
    status,
    source_title,
    source_body,
    login_client,
    postgres_settings,
    postgres_database,
    users,
    monkeypatch,
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    sessions = postgres_database.sessions
    with sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        pn = db.get(PN, sku.pn_id)
        sku.desc_status = status
        pn.category_minor = category
        # cc0af276 的队列版本使用兜底之前的文案，发布进程会按此格式重新计算。
        source = [
            str(sku.id),
            str(pn.id),
            "good",
            status,
            source_title,
            source_body,
            bool(category),
            pn.gallery_revision,
            pn.catalog_revision,
        ]
        worker_revision = sha256(json.dumps(source).encode()).hexdigest()

    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}/publish"
    (row,) = admin.get(INVENTORY_PATH).json()["items"]
    fallback = status != "pending"
    if fallback:
        assert row["title"] == row["listing_description"] == "TEST-PN"
        assert row["content_revision"] != worker_revision
        # 旧版指纹不能代替管理员对新稿的预览确认。
        assert (
            admin.post(path, json={**CREATE, "content_revision": worker_revision}).status_code
            == 409
        )
    else:
        assert row["content_revision"] == worker_revision
    if status == "confirmed":
        # 两个原始字段均被清空时，仅 PN 变化也必须让旧页面的提交失效。
        with sessions.begin() as db:
            db.get(PN, db.get(SKU, sku_id).pn_id).pn_display = "UPDATED-PN"
        stale = admin.post(path, json={**CREATE, "content_revision": row["content_revision"]})
        assert stale.status_code == 409
        (row,) = admin.get(INVENTORY_PATH).json()["items"]
        assert row["title"] == row["listing_description"] == "UPDATED-PN"
    queued = admin.post(path, json={**CREATE, "content_revision": row["content_revision"]})
    assert queued.status_code == 202, queued.text
    job = claim(sessions)
    assert job.request["legacy_content_revision"] == worker_revision
    settings = provider_settings()
    check_stock(sessions, settings, job)
    shop = create_payload(job.request, settings)["publish_shop"][0]
    assert (shop["title"], shop["content"]) == (row["title"], row["listing_description"])
    with sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        sku.description = "新确认的规格"
        db.get(PN, sku.pn_id).ai_field_revisions = {"good_description": 1}
    with pytest.raises(JobError, match="文案已变化"):
        check_stock(sessions, settings, job)


def test_legacy_preview_revision_blocks_changed_specs_before_and_after_queue(
    login_client, postgres_settings, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    path = f"{INVENTORY_PATH}/{sku_id}/publish"

    def payload():
        (row,) = admin.get(INVENTORY_PATH).json()["items"]
        return {**CREATE, "content_revision": row["content_revision"]}

    def change_specs(capacity):
        with postgres_database.sessions.begin() as db:
            sku = db.get(SKU, sku_id)
            db.get(PN, sku.pn_id).specs = {"容量": capacity}

    first = payload()
    change_specs("32GB")
    assert admin.post(path, json=first).status_code == 409
    second = payload()
    assert first["content_revision"] != second["content_revision"]
    queued = admin.post(path, json=second)
    assert queued.status_code == 202, queued.text
    job_id = UUID(queued.json()["job_id"])
    change_specs("64GB")
    assert process_one(postgres_database.sessions, object(), postgres_settings) == job_id
    with postgres_database.sessions() as db:
        job = db.get(XgjPublishJob, job_id)
        assert job.status == "failed"
        assert "文案已变化" in job.error


def test_gpu_specs_are_filtered_and_title_never_cuts_a_parameter_in_half():
    pn = PN(
        pn_display="RTX-A6000",
        manufacturer="NVIDIA",
        category_minor="GPU",
        specs={
            "vram": {"value": 48, "unit": "GB"},
            "显存类型": "GDDR6",
            "接口": "PCIe 4.0 x16",
            "功率": "未知",
            "频率": "99新",
            "尺寸": "网站 https://example.com",
            "重点提示": "库存备注",
        },
    )
    standard = standard_listing_copy(pn)
    assert standard.structured
    assert (
        validate_listing_title(standard.title)
        == "RTX-A6000 NVIDIA 显卡 显存：48 GB 显存类型：GDDR6"
    )
    assert standard.description == f"{standard.title} 接口：PCIe 4.0 x16\n细节详聊。"
    assert validate_listing_title("盘" * 30) == "盘" * 30
    with pytest.raises(ValueError):
        validate_listing_title("盘" * 30 + "1")
