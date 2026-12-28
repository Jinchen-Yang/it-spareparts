"""单身份即时目录契约：只用合成快照与隔离 PostgreSQL schema。"""

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from time import monotonic
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import event, func, inspect, select
from sqlalchemy.exc import SQLAlchemyError

from app.catalog_import_models import (
    CatalogDeliveryReceipt,
    CatalogImportRun,
    CatalogImportState,
    CatalogPartLink,
)
from app.config import Settings
from app.main import create_app
from app.models import PN, SKU, AgentJob, Image, StockTxn, now_utc
from app.nocodb_bridge_models import NocoProjectionDirty
from app.services.catalog import refresh_catalog
from app.services.catalog_delivery import DeliveryCollision, receive_delivery
from app.services.catalog_import import run_import
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog, sync_catalog
from app.services.pn_master_sync import apply_detail

BASE = "/api/integrations/catalog/parts/sync"
TOKEN = "synthetic-catalog-notification-token"
TOKEN_HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
STAMP = "2026-10-29T00:00:00Z"
LATER = "2026-10-29T00:01:00Z"


def item(part_id=17, **extra):
    return {
        "partId": part_id,
        "pnStd": f"SYNTHETIC-PN-{part_id}",
        "status": "active",
        "mergedIntoId": None,
        "description": "合成目录资料",
        "brand": "合成品牌",
        "updatedAt": STAMP,
        "specs": [],
        **extra,
    }


def payload(part_id=17, delivery_id=None):
    return {"schemaVersion": 1, "deliveryId": str(delivery_id or uuid4()), "partId": part_id}


def row_count(database, model):
    with database.sessions() as session:
        return session.scalar(select(func.count()).select_from(model))


class Provider:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []

    def parts_by_ids(self, part_ids):
        self.calls.append(part_ids)
        return [self.snapshot] if self.snapshot is not None else []


@pytest.fixture
def test_app(postgres_settings, postgres_database, users):
    settings = Settings(
        database_url=postgres_settings.database_url,
        app_env="test",
        catalog_sync_enabled=True,
        catalog_sync_token_sha256=TOKEN_HASH,
        gallery_integration_token_sha256=hashlib.sha256(b"different-gallery-token").hexdigest(),
        itsp_catalog_url="https://catalog.example.test/api/integrations/resale/parts",
        itsp_catalog_token="synthetic-read-token",
    )
    return create_app(settings, database=postgres_database)


@pytest.fixture
def source(monkeypatch):
    provider = Provider(item())
    monkeypatch.setattr(ItspCatalog, "parts_by_ids", lambda self, ids: provider.parts_by_ids(ids))
    return provider


def deliver(client, data=None, token=TOKEN):
    return client.post(BASE, json=data or payload(), headers={"Authorization": f"Bearer {token}"})


def test_delivery_replay_exact_receipt_without_upstream_or_cursor_change(
    client, postgres_database, source
):
    with postgres_database.sessions.begin() as session:
        session.add(
            CatalogImportState(source_namespace="itsp", cursor="scan-middle", updated_at=now_utc())
        )
    request = payload()
    response = deliver(client, request)
    assert response.status_code == 200
    assert response.json() == {**request, "status": "applied"}
    source.snapshot = None  # 已确认投递的重试无需上游在线。
    assert deliver(client, request).json() == response.json()
    assert source.calls == [[17]]
    assert row_count(postgres_database, PN) == 1
    assert row_count(postgres_database, SKU) == 2
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 1
    for model in (StockTxn, AgentJob, NocoProjectionDirty, CatalogImportRun):
        assert row_count(postgres_database, model) == 0
    with postgres_database.sessions() as session:
        assert session.get(CatalogImportState, "itsp").cursor == "scan-middle"
        assert all(sku.qty_on_hand == 0 for sku in session.scalars(select(SKU)))


def test_delivery_collision_fails_without_second_fetch(client, source, postgres_database):
    request = payload()
    assert deliver(client, request).status_code == 200
    assert deliver(client, {**request, "partId": 18}).status_code == 409
    assert source.calls == [[17]]
    assert row_count(postgres_database, PN) == 1


@pytest.mark.parametrize("token", ["", "wrong", "different-gallery-token", "one two"])
def test_independent_auth_rejects_bad_or_gallery_credential(client, source, token):
    assert deliver(client, token=token).status_code == 401
    assert source.calls == []


def test_employee_session_cannot_authorize_delivery(login_client, source):
    assert login_client().post(BASE, json=payload()).status_code == 401
    assert source.calls == []


def test_gallery_hash_cannot_be_reused_as_catalog_credential(client, source):
    client.app.state.settings.gallery_integration_token_sha256 = SecretStr(TOKEN_HASH)
    assert deliver(client).status_code == 503
    assert source.calls == []


@pytest.mark.parametrize("enabled,digest", [(False, TOKEN_HASH), (True, ""), (True, TOKEN)])
def test_disabled_or_malformed_configuration_is_closed(client, source, enabled, digest):
    client.app.state.settings.catalog_sync_enabled = enabled
    client.app.state.settings.catalog_sync_token_sha256 = SecretStr(digest)
    assert deliver(client).status_code == 503
    assert source.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"schemaVersion": True},
        {"schemaVersion": 2},
        {"partId": True},
        {"partId": "17"},
        {"partId": 0},
        {"partId": 2**63},
        {"deliveryId": "invalid"},
        {"stock": 100},
    ],
)
def test_notification_envelope_is_strict(client, source, changes):
    assert deliver(client, {**payload(), **changes}).status_code == 422
    assert source.calls == []


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        item(18),
        item(updatedAt=None),
        item(updatedAt="2026-10-29"),
        item(status="unknown"),
        item(status=[]),
        item(status="merged", mergedIntoId=True),
    ],
)
def test_missing_malformed_or_wrong_identity_remains_retryable(
    client, source, postgres_database, snapshot
):
    source.snapshot = snapshot
    assert deliver(client).status_code == 503
    assert row_count(postgres_database, PN) == 0
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 0


def test_unavailable_source_has_no_receipt_then_retry_succeeds(
    client, source, postgres_database, monkeypatch
):
    original = source.parts_by_ids

    def unavailable(ids):
        raise CatalogUnavailable("synthetic-private-upstream-body")

    monkeypatch.setattr(source, "parts_by_ids", unavailable)
    request = payload()
    response = deliver(client, request)
    assert response.status_code == 503 and "synthetic-private" not in response.text
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 0
    monkeypatch.setattr(source, "parts_by_ids", original)
    assert deliver(client, request).json()["status"] == "applied"


def test_commit_failure_rolls_back_application_and_receipt(client, source, postgres_database):
    def fail_commit(session):
        raise SQLAlchemyError("synthetic-sensitive-sql-parameters")

    event.listen(postgres_database.sessions.class_, "before_commit", fail_commit)
    try:
        response = deliver(client)
    finally:
        event.remove(postgres_database.sessions.class_, "before_commit", fail_commit)
    assert response.status_code == 503
    assert "synthetic-sensitive" not in response.text
    for model in (PN, SKU, CatalogPartLink, CatalogDeliveryReceipt, StockTxn, AgentJob):
        assert row_count(postgres_database, model) == 0
    assert deliver(client).json()["status"] == "applied"


@pytest.mark.parametrize("inactive", [False, True])
def test_manual_values_and_inactive_products_are_protected(
    client, source, postgres_database, users, inactive
):
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_display=source.snapshot["pnStd"],
            pn_norm=source.snapshot["pnStd"],
            created_by=users["admin"].id,
            catalog_active=not inactive,
            manual_catalog={"summary": "人工描述", "brand": ""},
        )
        session.add(pn)
        session.flush()
        pn_id = pn.id
    request = payload()
    response = deliver(client, request)
    assert response.json()["status"] == ("conflict" if inactive else "applied")
    assert deliver(client, request).json() == response.json()
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.summary == "人工描述" and pn.brand == ""
        assert pn.catalog_active is not inactive
    assert row_count(postgres_database, StockTxn) == 0
    assert row_count(postgres_database, AgentJob) == 0


def test_late_notification_reads_current_merge_and_preserves_original_identity(
    client, source, postgres_database
):
    source.snapshot = item(status="merged", mergedIntoId=99, updatedAt=LATER)
    assert deliver(client).json()["status"] == "applied"
    with postgres_database.sessions() as session:
        link = session.get(CatalogPartLink, ("itsp", 17))
        assert link.status == "merged" and link.merged_into_part_id == 99
        assert link.pn_id is None
        assert session.get(CatalogPartLink, ("itsp", 99)) is None
        assert session.get(CatalogImportState, "itsp") is None
    assert row_count(postgres_database, PN) == 0


def test_merge_keeps_existing_gallery_stock_and_history_as_conflict(
    client, source, postgres_database, users
):
    assert deliver(client).json()["status"] == "applied"
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN))
        sku = session.scalar(select(SKU).where(SKU.pn_id == pn.id, SKU.grade == "good"))
        sku.qty_on_hand = 7
        txn = StockTxn(
            sku_id=sku.id,
            kind="opening",
            qty=7,
            balance_after=7,
            reason="合成测试初始库存",
            operator_id=users["admin"].id,
        )
        image = Image(
            pn_id=pn.id,
            file_no=1,
            filename="synthetic.png",
            oss_key="synthetic/only.png",
            width=1,
            height=1,
            bytes=1,
            content_type="image/png",
            sha256="a" * 64,
            source="upload",
            status="gallery",
            uploaded_by=users["admin"].id,
        )
        session.add_all([txn, image])
        session.flush()
        pn_id, image_id, txn_id = pn.id, image.id, txn.id
    source.snapshot = item(status="merged", mergedIntoId=99, updatedAt=LATER)
    response = deliver(client)
    assert response.json()["status"] == "conflict"
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.catalog_active and pn.merged_into_id is None
        assert session.get(Image, image_id).status == "gallery"
        txn = session.get(StockTxn, txn_id)
        assert (txn.qty, txn.balance_after) == (7, 7)
        assert (
            session.scalar(select(SKU).where(SKU.pn_id == pn_id, SKU.grade == "good")).qty_on_hand
            == 7
        )
    assert row_count(postgres_database, StockTxn) == 1
    assert row_count(postgres_database, AgentJob) == 0


def test_newer_snapshot_wins_against_late_old_notification(client, source, postgres_database):
    source.snapshot = item(description="新资料", updatedAt=LATER)
    assert deliver(client).json()["status"] == "applied"
    source.snapshot = item(description="旧资料")
    assert deliver(client).json()["status"] == "unchanged"
    with postgres_database.sessions() as session:
        assert session.scalar(select(PN)).summary == "新资料"


def test_newer_snapshot_without_import_link_is_not_overwritten(
    client, source, postgres_database, users
):
    # 既有 /snapshots 刷新可先建立源身份快照，目录导入映射尚未建好。
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm=source.snapshot["pnStd"],
            pn_display=source.snapshot["pnStd"],
            created_by=users["admin"].id,
            itsp_snapshot={
                "status": "exact",
                "part_id": 17,
                "upstream_updated_at": LATER,
                "fields": {"summary": "已刷新新资料"},
            },
        )
        session.add(pn)
        session.flush()
        refresh_catalog(session, pn)
    assert deliver(client).json()["status"] == "unchanged"
    with postgres_database.sessions() as session:
        assert session.scalar(select(PN)).summary == "已刷新新资料"


@pytest.mark.parametrize("old_status", ["active", "merged"])
@pytest.mark.parametrize("fallback", [False, True])
def test_old_page_fetched_before_notification_cannot_overwrite_new_snapshot(
    postgres_database, monkeypatch, old_status, fallback
):
    settings = Settings(app_env="test")
    fresh = item(description="新资料", updatedAt=LATER)

    class RacingPage:
        def list_parts(self, cursor, limit):
            # 全扫已经读到旧页，返回前即时通知先完成本地事务。
            receive_delivery(
                postgres_database.sessions, settings, uuid4(), 17, provider=Provider(fresh)
            )
            old = item(status=old_status, mergedIntoId=99 if old_status == "merged" else None)
            return {"schemaVersion": 1, "items": [old], "nextCursor": "old-page", "hasMore": False}

    if fallback:
        monkeypatch.setattr("app.services.catalog_import._plan_bulk_page", lambda *args: None)
    result = run_import(postgres_database.sessions, settings, provider=RacingPage())
    assert result["status"] == "completed" and result["unchanged_count"] == 1
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN))
        link = session.get(CatalogPartLink, ("itsp", 17))
        assert pn.summary == "新资料" and pn.catalog_active
        assert link.status == "active" and link.merged_into_part_id is None
        assert link.upstream_updated_at.isoformat() == "2026-10-29T00:01:00+00:00"


@pytest.mark.parametrize("collision", [False, True])
def test_concurrent_delivery_serializes_receipt_and_application(postgres_database, collision):
    barrier = Barrier(2)
    delivery_id = uuid4()
    settings = Settings(app_env="test")

    class RacingSource:
        def parts_by_ids(self, part_ids):
            barrier.wait(timeout=10)
            return [item(part_ids[0])]

    def receive(part_id):
        try:
            return receive_delivery(
                postgres_database.sessions, settings, delivery_id, part_id, provider=RacingSource()
            )
        except DeliveryCollision:
            return "collision"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(receive, [17, 18 if collision else 17]))
    assert sorted(results) == (["applied", "collision"] if collision else ["applied", "applied"])
    assert row_count(postgres_database, PN) == 1
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 1


def test_receipt_migration_round_trip_preserves_mirrored_products(
    client, source, postgres_database
):
    request = payload()
    assert deliver(client, request).status_code == 200
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0026_pn_master_follow_merges")
        connection.commit()
        assert "catalog_delivery_receipt" not in inspect(connection).get_table_names()
        command.upgrade(config, "head")
        connection.commit()
        assert "catalog_delivery_receipt" in inspect(connection).get_table_names()
    assert row_count(postgres_database, PN) == 1
    assert row_count(postgres_database, SKU) == 2
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 0
    assert deliver(client, request).json()["status"] == "unchanged"


@pytest.mark.parametrize("items", [[], [item(18)], [item(), item()], [item(partId=True)]])
def test_by_ids_transport_rejects_missing_duplicate_or_redirected_identity(items):
    provider = ItspCatalog(
        "https://catalog.example.test/api/integrations/resale/parts",
        "synthetic-read-token",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"schemaVersion": 1, "items": items})
        ),
    )
    with pytest.raises(CatalogUnavailable):
        provider.parts_by_ids([17])


def test_by_ids_transport_uses_exact_authenticated_read_contract():
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/api/integrations/resale/parts/by-ids"
        assert request.headers["authorization"] == "Bearer synthetic-read-token"
        assert request.content == b'{"partIds":[17]}'
        return httpx.Response(200, json={"schemaVersion": 1, "items": [item()]})

    provider = ItspCatalog(
        "https://catalog.example.test/api/integrations/resale/parts",
        "synthetic-read-token",
        transport=httpx.MockTransport(handler),
    )
    assert provider.parts_by_ids([17]) == [item()]


def test_catalog_sync_is_disabled_by_default():
    settings = Settings(app_env="test")
    assert not settings.catalog_sync_enabled
    assert settings.catalog_sync_token_sha256.get_secret_value() == ""


class SlowBody(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"schemaVersion":1,"items":['
        while True:
            # 小块不断到达：单次 read timeout 永远不会触发，必须靠总墙时取消。
            await asyncio.sleep(0.01)
            yield b" "


def slow_provider():
    return ItspCatalog(
        "https://catalog.example.test/api/integrations/resale/parts",
        "synthetic-read-token",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowBody())),
    )


def test_by_ids_total_deadline_cancels_a_continuous_slow_stream(monkeypatch):
    monkeypatch.setattr("app.services.itsp_catalog._BY_IDS_DEADLINE_SECONDS", 0.04)
    started = monotonic()
    with pytest.raises(CatalogUnavailable, match="上游目录当前快照暂不可用"):
        slow_provider().parts_by_ids([17])
    assert monotonic() - started < 1


def test_slow_source_failure_is_safe_and_does_not_store_receipt(
    client, postgres_database, monkeypatch
):
    monkeypatch.setattr("app.services.itsp_catalog._BY_IDS_DEADLINE_SECONDS", 0.04)
    monkeypatch.setattr("app.services.catalog_delivery.ItspCatalog", lambda *args: slow_provider())
    response = deliver(client)
    assert response.status_code == 503
    assert response.json() == {"detail": "目录同步暂不可用，请重试"}
    assert row_count(postgres_database, CatalogDeliveryReceipt) == 0
    assert row_count(postgres_database, PN) == 0


@pytest.mark.parametrize("old_result", ["not_found", "exact", "unavailable"])
def test_delayed_daily_refresh_cannot_erase_notified_snapshot(
    postgres_database, users, old_result
):
    settings = Settings(app_env="test")
    fresh = item(
        brand="已通知新品牌", updatedAt=LATER,
        specs=[{"key": "capacity", "value": "64", "unit": "GB"}],
    )
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm=fresh["pnStd"], pn_display=fresh["pnStd"],
            created_by=users["admin"].id,
        )
        session.add(pn)
        session.flush()
        pn_id = pn.id
    notified = {}

    class DelayedDailySource:
        def fetch(self, items):
            # 每日查询已经开始并取得旧结果，回传前即时通知先提交新快照。
            receive_delivery(
                postgres_database.sessions, settings, uuid4(), 17, provider=Provider(fresh)
            )
            with postgres_database.sessions() as session:
                notified.update(session.get(PN, pn_id).itsp_snapshot)
            if old_result == "unavailable":
                raise CatalogUnavailable("合成旧请求失败")
            old = {"status": "not_found", "fields": {}}
            if old_result == "exact":
                old = {
                    "status": "exact", "part_id": 17, "upstream_updated_at": STAMP,
                    "fields": {"brand": "旧品牌", "specs": {"容量": "8 GB"}},
                }
            return {str(pn_id): old}

    sync_catalog(
        postgres_database.sessions, settings, pn_ids=[pn_id], force=True,
        provider=DelayedDailySource(),
    )
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.itsp_snapshot == notified
        assert pn.brand == "已通知新品牌" and pn.specs == {"容量": "64 GB"}

    class SameVersionPage:
        def list_parts(self, cursor, limit):
            return {
                "schemaVersion": 1, "items": [fresh],
                "nextCursor": "same-version", "hasMore": False,
            }

    result = run_import(postgres_database.sessions, settings, provider=SameVersionPage())
    assert result["unchanged_count"] == 1
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.itsp_snapshot == notified
        assert pn.brand == "已通知新品牌" and pn.specs == {"容量": "64 GB"}


@pytest.mark.parametrize("version", [STAMP, "2026-10-29T00:02:00Z"])
def test_changes_detail_compares_source_version_with_committed_notification(
    postgres_database, version
):
    # /changes 已取到 detail；写入前即时通知提交了 00:01 的当前源快照。
    detail = {
        "part_id": 17, "pn_std": item()["pnStd"], "status": "active", "version": version,
        "fields": {"brand": "增量品牌"}, "specs": {}, "aliases": [],
    }
    receive_delivery(
        postgres_database.sessions, Settings(app_env="test"), uuid4(), 17,
        provider=Provider(item(brand="通知品牌", updatedAt=LATER)),
    )
    with postgres_database.sessions.begin() as session:
        result = apply_detail(session, 17, detail, now_utc())
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN))
        if version == STAMP:
            assert result == "unchanged" and pn.brand == "通知品牌"
            assert pn.itsp_snapshot["upstream_updated_at"] == LATER
        else:
            assert result == "updated" and pn.brand == "增量品牌"
