"""PN 主数据接口：开关关闭 404、改 namespace 不改实收 PN、别名增删与权限。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.config import Settings
from app.main import create_app
from app.models import PN, SKU, AuditLog, CatalogPartLink, now_utc

pytestmark = pytest.mark.postgres
PASSWORD = "test-password-123"


def settings_for(postgres_settings, *, enabled=True):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        pn_master_write_through=enabled,
        itsp_catalog_url="https://itsp.example/api/integrations/resale/parts",
        itsp_pn_master_token=SecretStr("secret"),
    )


@contextmanager
def signed_in(settings, database, username="admin"):
    app = create_app(settings, database=database)
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert response.status_code == 200, response.text
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield client


def create_product(database, users, name, *, part_id=None, pn_std=None):
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm=name,
            pn_display=name,
            created_by=users["admin"].id,
            itsp_snapshot={},
        )
        pn.skus = [SKU(grade="good"), SKU(grade="bad")]
        session.add(pn)
        session.flush()
        if part_id is not None:
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=part_id,
                    pn_id=pn.id,
                    pn_std=pn_std or name,
                    status="active",
                    upstream_updated_at=datetime(2026, 10, 23, tzinfo=UTC),
                    last_seen_at=now_utc(),
                )
            )
        return pn.id


def detail(part_id, pn_std="MASTER-STD", *, aliases=None, version="2026-10-24T08:00:00+00:00"):
    return {
        "part_id": part_id,
        "pn_std": pn_std,
        "status": "active",
        "merged_into_id": None,
        "version": version,
        "fields": {
            "description": "主档描述",
            "summary": "主档简介",
            "brand": "H3C",
            "manufacturer": "新华三",
            "category_major": "网络设备",
            "category_minor": "交换机",
        },
        "specs": {"capacity": {"value": "1.2TB", "unit": "TB", "source": "manual"}},
        "aliases": list(aliases or []),
        "master_source": "import",
        "locked_fields": [],
    }


class FakeMaster:
    def __init__(self, **kwargs):
        self.part = kwargs.pop("part", None)
        self.rename_error = kwargs.pop("rename_error", None)
        self.alias_error = kwargs.pop("alias_error", None)
        self.get_error = kwargs.pop("get_error", None)
        self.rename_calls = []
        self.create_alias_calls = []
        self.delete_alias_calls = []
        self.get_calls = []

    def get_part(self, part_id, *, actor_user):
        self.get_calls.append((part_id, actor_user))
        if self.get_error is not None:
            raise self.get_error
        return self.part or detail(part_id)

    def rename_part(self, part_id, *, new_pn_std, reason, actor_user, request_id):
        self.rename_calls.append((part_id, new_pn_std, reason, actor_user, request_id))
        if self.rename_error is not None:
            raise self.rename_error
        self.part = detail(part_id, new_pn_std, version="2026-10-24T09:00:00+00:00")
        return {"part_id": part_id, "pn_std": new_pn_std, "version": "2026-10-24T09:00:00+00:00"}

    def create_alias(self, *, pn_raw, part_id, actor_user, request_id):
        self.create_alias_calls.append((pn_raw, part_id, actor_user, request_id))
        if self.alias_error is not None:
            raise self.alias_error
        alias = {
            "alias_id": 7,
            "pn_raw": pn_raw,
            "pn_std": (self.part or detail(part_id))["pn_std"],
            "part_id": part_id,
            "source": "shop",
            "status": "active",
        }
        return alias

    def delete_alias(self, alias_id, *, actor_user, request_id):
        self.delete_alias_calls.append((alias_id, actor_user, request_id))
        return {"alias_id": alias_id, "status": "inactive"}


def install(monkeypatch, fake):
    monkeypatch.setattr("app.api.pn_master.build_pn_master_client", lambda settings: fake)


def pn_row(database, pn_id):
    with database.sessions() as session:
        return session.get(PN, pn_id)


def test_switch_off_and_missing_link_are_404(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id = create_product(postgres_database, users, "MASTER-OFF", part_id=8101)
    install(monkeypatch, FakeMaster())
    with signed_in(settings_for(postgres_settings, enabled=False), postgres_database) as client:
        assert client.get(f"/api/pn/{pn_id}/master").status_code == 404
        assert (
            client.post(
                f"/api/pn/{pn_id}/master/rename",
                json={"new_pn_std": "NEW", "reason": "原因"},
            ).status_code
            == 404
        )
        assert (
            client.post(f"/api/pn/{pn_id}/master/aliases", json={"pn_raw": "ALIAS"}).status_code
            == 404
        )
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        no_link = create_product(postgres_database, users, "MASTER-NO-LINK")
        assert client.get(f"/api/pn/{no_link}/master").status_code == 404


def test_master_get_returns_part_detail_for_any_employee(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id = create_product(postgres_database, users, "MASTER-GET", part_id=8201, pn_std="OLD-STD")
    fake = FakeMaster(part=detail(8201, "MASTER-STD"))
    install(monkeypatch, fake)
    with signed_in(settings_for(postgres_settings), postgres_database, username="staff") as client:
        detail_response = client.get(f"/api/pn/{pn_id}")
        assert detail_response.json()["master_part_id"] == 8201
        response = client.get(f"/api/pn/{pn_id}/master")
        assert response.status_code == 200, response.text
        assert response.json()["part_id"] == 8201
        assert response.json()["pn_std"] == "MASTER-STD"
    assert fake.get_calls == [(8201, "staff")]


def test_master_requires_login(postgres_settings, postgres_database, users):
    pn_id = create_product(postgres_database, users, "MASTER-AUTH", part_id=8251)
    app = create_app(settings_for(postgres_settings), database=postgres_database)
    with TestClient(app) as client:
        assert client.get(f"/api/pn/{pn_id}/master").status_code == 401


def test_rename_updates_link_and_snapshot_but_not_display(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id = create_product(
        postgres_database, users, "MASTER-RENAME", part_id=8301, pn_std="OLD-STD"
    )
    fake = FakeMaster(part=detail(8301, "OLD-STD"))
    install(monkeypatch, fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.post(
            f"/api/pn/{pn_id}/master/rename",
            json={"new_pn_std": "NEW-STD", "reason": "主数据纠错"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["pn_std"] == "NEW-STD"
    assert fake.rename_calls[0][:3] == (8301, "NEW-STD", "主数据纠错")
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.pn_display == "MASTER-RENAME"
        assert pn.pn_norm == "MASTER-RENAME"
        assert pn.itsp_snapshot["pn"] == "NEW-STD"
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-24T09:00:00+00:00"
        link = session.scalar(select(CatalogPartLink).where(CatalogPartLink.pn_id == pn_id))
        assert link.pn_std == "NEW-STD"
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "pn.master_rename"))
        assert audit is not None and audit.detail["old_pn_std"] == "OLD-STD"


def test_rename_error_maps_to_conflict_and_unavailable(
    postgres_settings, postgres_database, users, monkeypatch
):
    from app.services.itsp_pn_master import PnMasterRejected, PnMasterUnavailable

    pn_id = create_product(
        postgres_database, users, "MASTER-RENAME-FAIL", part_id=8351, pn_std="OLD"
    )
    fake = FakeMaster(rename_error=PnMasterRejected(409, {"code": "pn_exists"}))
    install(monkeypatch, fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        assert (
            client.post(
                f"/api/pn/{pn_id}/master/rename",
                json={"new_pn_std": "NEW", "reason": "原因"},
            ).status_code
            == 409
        )
        fake.rename_error = PnMasterUnavailable("主数据服务暂不可用")
        assert (
            client.post(
                f"/api/pn/{pn_id}/master/rename",
                json={"new_pn_std": "NEW", "reason": "原因"},
            ).status_code
            == 503
        )
    assert pn_row(postgres_database, pn_id).pn_display == "MASTER-RENAME-FAIL"


def test_delayed_rename_detail_cannot_bypass_mirror_version_guard(
    postgres_settings, postgres_database, users, monkeypatch
):
    from app.services.pn_master_sync import apply_detail

    pn_id = create_product(postgres_database, users, "RENAME-RACE", part_id=8352, pn_std="OLD")

    class DelayedMaster(FakeMaster):
        def get_part(self, part_id, *, actor_user):
            with postgres_database.sessions.begin() as session:
                assert (
                    apply_detail(
                        session,
                        part_id,
                        detail(part_id, "CURRENT", version="2026-10-25T00:00:00+00:00"),
                        now_utc(),
                    )
                    == "updated"
                )
            return super().get_part(part_id, actor_user=actor_user)

    install(monkeypatch, DelayedMaster())
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.post(
            f"/api/pn/{pn_id}/master/rename", json={"new_pn_std": "STALE", "reason": "合成竞态"}
        )
        assert response.status_code == 200
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        link = session.get(CatalogPartLink, ("itsp", 8352))
        assert pn.pn_display == "RENAME-RACE"
        assert pn.itsp_snapshot["pn"] == link.pn_std == "CURRENT"
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-25T00:00:00+00:00"


@pytest.mark.parametrize("concurrent", [False, True])
def test_failed_rename_detail_keeps_mirror_and_returns_successful_upstream_receipt(
    postgres_settings, postgres_database, users, monkeypatch, concurrent
):
    from app.services.catalog_delivery import receive_delivery
    from app.services.itsp_pn_master import PnMasterUnavailable

    pn_id = create_product(postgres_database, users, "RENAME-FAIL-RACE", part_id=8353, pn_std="OLD")
    fetched, fail_read = Event(), Event()

    class DelayedMaster(FakeMaster):
        def get_part(self, part_id, *, actor_user):
            fetched.set()
            assert fail_read.wait(10)
            raise PnMasterUnavailable("合成详情读取失败")

    class CurrentNotification:
        def parts_by_ids(self, ids):
            return [
                {
                    "partId": 8353,
                    "pnStd": "RENAME-FAIL-RACE",
                    "status": "active",
                    "updatedAt": "2026-10-25T00:00:00+00:00",
                    "brand": "最新品牌",
                    "specs": [],
                }
            ]

    install(monkeypatch, DelayedMaster())
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(
                client.post,
                f"/api/pn/{pn_id}/master/rename",
                json={"new_pn_std": "STALE", "reason": "合成竞态"},
            )
            try:
                assert fetched.wait(10)
                if concurrent:
                    assert (
                        receive_delivery(
                            postgres_database.sessions,
                            Settings(app_env="test"),
                            uuid4(),
                            8353,
                            provider=CurrentNotification(),
                        )
                        == "applied"
                    )
                with postgres_database.sessions() as session:
                    before = session.get(PN, pn_id).itsp_snapshot
                    expected_name = session.get(CatalogPartLink, ("itsp", 8353)).pn_std
            finally:
                fail_read.set()
            response = pending.result(timeout=10)
    assert response.status_code == 200
    assert response.json() == {
        "part_id": 8353,
        "pn_std": "STALE",
        "version": "2026-10-24T09:00:00+00:00",
        "stale_snapshot": True,
    }
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).itsp_snapshot == before
        assert session.get(CatalogPartLink, ("itsp", 8353)).pn_std == expected_name
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "pn.master_rename"))
        assert audit.detail["new_pn_std"] == "STALE"


def test_alias_create_and_delete(postgres_settings, postgres_database, users, monkeypatch):
    alias = {
        "alias_id": 11,
        "pn_raw": "SHOP-WRITE",
        "pn_std": "MASTER-STD",
        "part_id": 8401,
        "source": "shop",
        "status": "active",
    }
    pn_id = create_product(
        postgres_database, users, "MASTER-ALIAS", part_id=8401, pn_std="MASTER-STD"
    )
    fake = FakeMaster(part=detail(8401, "MASTER-STD", aliases=[alias]))
    install(monkeypatch, fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        created = client.post(f"/api/pn/{pn_id}/master/aliases", json={"pn_raw": "SHOP-WRITE"})
        assert created.status_code == 200, created.text
        assert created.json()["alias_id"] == 7
        deleted = client.delete(f"/api/pn/{pn_id}/master/aliases/11")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True, "alias_id": 11}
        missing = client.delete(f"/api/pn/{pn_id}/master/aliases/999")
        assert missing.status_code == 404
    assert fake.create_alias_calls[0][:2] == ("SHOP-WRITE", 8401)
    assert fake.delete_alias_calls[0][:2] == (11, "admin")
