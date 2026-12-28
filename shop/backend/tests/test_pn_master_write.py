"""PATCH 写穿主数据：itsp 成功才改本地，冲突/不可用零改动。"""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app
from app.models import PN, SKU, CatalogPartLink, now_utc
from app.services.catalog import refresh_catalog
from app.services.itsp_pn_master import (
    PnMasterConflict,
    PnMasterUnavailable,
)

pytestmark = pytest.mark.postgres
PASSWORD = "test-password-123"


def settings_for(postgres_settings, *, enabled=True, token="secret"):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        pn_master_write_through=enabled,
        itsp_catalog_url="https://itsp.example/api/integrations/resale/parts",
        itsp_pn_master_token=SecretStr(token),
    )


@contextmanager
def signed_in(settings, database):
    app = create_app(settings, database=database)
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield client


def create_product(
    database,
    users,
    *,
    version="v1",
    snapshot_fields=None,
    specs=None,
    manual=None,
    with_link=True,
    link_status="active",
):
    suffix = uuid4().hex[:8]
    pn_norm = f"MASTER-{suffix}"
    part_id = int(suffix, 16)
    snapshot = {
        "status": "exact",
        "part_id": part_id,
        "pn": pn_norm,
        "fields": snapshot_fields
        or {"brand": "旧品牌", "summary": "旧描述", "specs": {"容量": "8 GB"}},
        "spec_details": {"容量": {"raw_key": "capacity"}},
    }
    if version is not None:
        snapshot["pn_master_version"] = version
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm=pn_norm,
            pn_display=pn_norm,
            created_by=users["admin"].id,
            itsp_snapshot=snapshot,
            manual_catalog=manual or {},
            specs=specs or {},
        )
        pn.skus = [SKU(grade="good"), SKU(grade="bad")]
        session.add(pn)
        session.flush()
        if with_link:
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=part_id,
                    pn_id=pn.id,
                    pn_std=pn_norm,
                    status=link_status,
                    upstream_updated_at=now_utc(),
                    last_seen_at=now_utc(),
                )
            )
        refresh_catalog(session, pn)
        return pn.id, part_id, pn_norm, pn.catalog_revision


def product_state(database, pn_id):
    with database.sessions() as session:
        pn = session.get(PN, pn_id)
        return {
            "brand": pn.brand,
            "summary": pn.summary,
            "specs": dict(pn.specs or {}),
            "manual": dict(pn.manual_catalog or {}),
            "snapshot": dict(pn.itsp_snapshot or {}),
            "revision": pn.catalog_revision,
            "sources": dict(pn.field_sources or {}),
        }


class FakeMaster:
    def __init__(
        self,
        *,
        pn_std="ANY",
        patch_version="v2",
        specs_version="v3",
        patch_error=None,
        specs_error=None,
        include_updated=True,
        locked_fields=None,
    ):
        self.pn_std = pn_std
        self.patch_version = patch_version
        self.specs_version = specs_version
        self.patch_error = patch_error
        self.specs_error = specs_error
        self.include_updated = include_updated
        self.locked_fields = list(locked_fields or [])
        self.calls = []

    def patch_part(self, part_id, *, baseline_version, fields, actor_user):
        self.calls.append(("patch", part_id, baseline_version, dict(fields), actor_user))
        if self.patch_error is not None:
            raise self.patch_error
        response = {
            "part_id": part_id,
            "pn_std": self.pn_std,
            "version": self.patch_version,
            "locked_fields": self.locked_fields,
        }
        if self.include_updated:
            response["updated"] = list(fields)
        return response

    def put_specs(self, part_id, *, baseline_version, specs, actor_user):
        self.calls.append(("specs", part_id, baseline_version, dict(specs), actor_user))
        if self.specs_error is not None:
            raise self.specs_error
        return {
            "part_id": part_id,
            "version": self.specs_version,
            "specs": {
                key: {
                    "value": item["value"],
                    "unit": "GB" if key == "capacity" else None,
                    "source": "manual",
                }
                for key, item in specs.items()
                if item is not None
            },
        }


def test_write_through_updates_itsp_then_projects_snapshot(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, part_id, pn_std, revision = create_product(
        postgres_database,
        users,
        snapshot_fields={"brand": "旧品牌", "summary": "旧描述", "specs": {"容量": "8 GB"}},
    )
    fake = FakeMaster(pn_std=pn_std)
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "brand": "H3C",
                "summary": "新描述",
                "specs_patch": {"容量": "16 GB", "未知参数": "保留"},
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["pn_master_unmapped_specs"] == ["未知参数"]
    assert fake.calls[0] == (
        "patch",
        part_id,
        "v1",
        {"brand": "H3C", "summary": "新描述"},
        "admin",
    )
    assert fake.calls[1][0] == "specs"
    assert fake.calls[1][2] == "v2"  # 参数写入以字段写入后的新版本为基线
    assert fake.calls[1][3] == {
        "capacity": {"value": "16 GB", "unit": "GB", "numeric_value": None}
    }
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "H3C"
        assert pn.summary == "新描述"
        assert pn.specs == {"容量": "16 GB", "未知参数": "保留"}
        assert pn.itsp_snapshot["pn_master_version"] == "v3"
        assert pn.itsp_snapshot["fields"]["brand"] == "H3C"
        assert pn.itsp_snapshot["fields"]["summary"] == "新描述"
        assert pn.itsp_snapshot["pn_master_fields"] == {
            "summary": "新描述",
            "description": "旧描述",
        }
        assert pn.itsp_snapshot["fields"]["specs"] == {"容量": "16 GB"}
        assert pn.manual_catalog["specs"] == {"未知参数": "保留"}
        assert "brand" not in pn.manual_catalog and "summary" not in pn.manual_catalog
        assert pn.catalog_revision > revision
        assert pn.field_sources["brand"]["source"] == "itsp"
        assert pn.field_sources["specs.容量"]["source"] == "itsp"
        assert pn.field_sources["specs.未知参数"]["source"] == "manual"


def test_version_conflict_leaves_local_unchanged(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, pn_std, revision = create_product(
        postgres_database, users, manual={"brand": "人工品牌"}
    )
    before = product_state(postgres_database, pn_id)
    fake = FakeMaster(pn_std=pn_std, patch_error=PnMasterConflict("v9"))
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "brand": "新品牌",
                "summary": "新描述",
            },
        )
    assert response.status_code == 409
    assert response.json()["detail"] == "主数据已被他人修改，请刷新后重试"
    assert product_state(postgres_database, pn_id) == before


def test_upstream_unavailable_leaves_local_unchanged(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, pn_std, revision = create_product(postgres_database, users)
    before = product_state(postgres_database, pn_id)
    fake = FakeMaster(
        pn_std=pn_std, patch_error=PnMasterUnavailable("主数据服务暂不可用")
    )
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "新品牌"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "主数据服务暂不可用"
    assert product_state(postgres_database, pn_id) == before


def test_missing_token_returns_503_without_calling_upstream(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(postgres_database, users)
    before = product_state(postgres_database, pn_id)
    with signed_in(
        settings_for(postgres_settings, token=""), postgres_database
    ) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "新品牌"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "主数据写入未配置"
    assert product_state(postgres_database, pn_id) == before


def test_missing_snapshot_version_returns_503_without_local_write(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(postgres_database, users, version=None)
    before = product_state(postgres_database, pn_id)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "新品牌"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "主数据版本未同步，请稍后重试"
    assert product_state(postgres_database, pn_id) == before


def test_no_active_link_keeps_existing_local_behavior(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(postgres_database, users, with_link=False)
    monkeypatch.setattr(
        "app.api.pn.build_pn_master_client",
        lambda settings: (_ for _ in ()).throw(AssertionError("不得调用 itsp")),
    )
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "本地品牌"},
        )
    assert response.status_code == 200, response.text
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "本地品牌"
        assert pn.manual_catalog["brand"] == "本地品牌"
        assert pn.itsp_snapshot.get("pn_master_version") == "v1"


def test_merged_link_is_not_written_through(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(
        postgres_database, users, link_status="merged"
    )
    monkeypatch.setattr(
        "app.api.pn.build_pn_master_client",
        lambda settings: (_ for _ in ()).throw(AssertionError("不得调用 itsp")),
    )
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "本地品牌"},
        )
    assert response.status_code == 200
    assert product_state(postgres_database, pn_id)["brand"] == "本地品牌"


def test_sku_fields_only_write_locally(postgres_settings, postgres_database, users, monkeypatch):
    pn_id, _, _, revision = create_product(postgres_database, users)
    before = product_state(postgres_database, pn_id)
    monkeypatch.setattr(
        "app.api.pn.build_pn_master_client",
        lambda settings: (_ for _ in ()).throw(AssertionError("不得调用 itsp")),
    )
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "skus": [{"grade": "good", "title": "好件标题"}],
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["pn_master_unmapped_specs"] == []
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == "好件标题"
        assert pn.itsp_snapshot == before["snapshot"]
        assert pn.manual_catalog == before["manual"]


def test_switch_off_keeps_existing_behavior(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(postgres_database, users)
    before = product_state(postgres_database, pn_id)
    monkeypatch.setattr(
        "app.api.pn.build_pn_master_client",
        lambda settings: (_ for _ in ()).throw(AssertionError("开关关闭不得调用 itsp")),
    )
    with signed_in(
        settings_for(postgres_settings, enabled=False), postgres_database
    ) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "brand": "本地品牌",
                "specs_patch": {"容量": "32 GB"},
            },
        )
    assert response.status_code == 200
    assert response.json()["pn_master_unmapped_specs"] == []
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "本地品牌"
        assert pn.specs["容量"] == "32 GB"
        assert pn.itsp_snapshot == before["snapshot"]
        assert pn.manual_catalog["brand"] == "本地品牌"


def test_specs_put_replaces_full_manual_set_and_deletes_cleared_key(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, part_id, pn_std, revision = create_product(
        postgres_database,
        users,
        snapshot_fields={"specs": {"容量": "8 GB", "接口": "SAS"}},
    )
    # 两个参数都来自 itsp manual；本次只清空容量，接口必须继续保留在上游。
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        pn.itsp_snapshot = {
            **pn.itsp_snapshot,
            "spec_details": {
                "容量": {"upstream_source": "manual"},
                "接口": {"upstream_source": "manual"},
            },
        }
    fake = FakeMaster(pn_std=pn_std)
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "specs_patch": {"容量": None}},
        )
    assert response.status_code == 200, response.text
    assert fake.calls == [
        (
            "specs",
            part_id,
            "v1",
            {
                "capacity": None,
                "interface": {"value": "SAS", "unit": None, "numeric_value": None},
            },
            "admin",
        )
    ]
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.specs == {"接口": "SAS"}
        assert pn.field_sources["specs.接口"]["source"] == "itsp"
        assert "容量" not in pn.manual_catalog.get("specs", {})


def test_only_unmapped_specs_stays_local_without_itsp_call(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, _, revision = create_product(
        postgres_database, users, snapshot_fields={"specs": {"容量": "8 GB"}}
    )
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        pn.itsp_snapshot = {
            **pn.itsp_snapshot,
            "spec_details": {"容量": {"upstream_source": "manual"}},
        }
    monkeypatch.setattr(
        "app.api.pn.build_pn_master_client",
        lambda settings: (_ for _ in ()).throw(AssertionError("不得调用 itsp")),
    )
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "specs_patch": {"未知参数": "仅本地"},
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["pn_master_unmapped_specs"] == ["未知参数"]
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.specs == {"容量": "8 GB", "未知参数": "仅本地"}
        assert pn.manual_catalog["specs"] == {"未知参数": "仅本地"}
        assert pn.itsp_snapshot.get("pn_master_version") == "v1"


def test_patch_response_without_updated_is_protocol_error(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, pn_std, revision = create_product(postgres_database, users)
    before = product_state(postgres_database, pn_id)
    fake = FakeMaster(pn_std=pn_std, include_updated=False)
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "新品牌"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "主数据响应异常"
    assert product_state(postgres_database, pn_id) == before


def test_locked_fields_do_not_override_updated(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, _, pn_std, revision = create_product(
        postgres_database, users, manual={"brand": "旧人工品牌"}
    )
    fake = FakeMaster(
        pn_std=pn_std, locked_fields=["brand"], patch_version="v2"
    )
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={"expected_catalog_revision": revision, "brand": "新品牌"},
        )
    assert response.status_code == 200, response.text
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        # updated 含 brand，即使 locked_fields 也声明 brand，仍以 updated 为准。
        assert pn.brand == "新品牌"
        assert "brand" not in pn.manual_catalog
        assert pn.itsp_snapshot["fields"]["brand"] == "新品牌"


def test_write_through_specs_use_canonical_units(
    postgres_settings, postgres_database, users, monkeypatch
):
    pn_id, part_id, pn_std, revision = create_product(
        postgres_database,
        users,
        snapshot_fields={"specs": {"接口": "SAS"}},
    )
    fake = FakeMaster(pn_std=pn_std)
    monkeypatch.setattr("app.api.pn.build_pn_master_client", lambda settings: fake)
    with signed_in(settings_for(postgres_settings), postgres_database) as client:
        response = client.patch(
            f"/api/pn/{pn_id}",
            json={
                "expected_catalog_revision": revision,
                "specs_patch": {"容量": "16 GB", "转速": "10K"},
            },
        )
    assert response.status_code == 200, response.text
    specs_call = next(call for call in fake.calls if call[0] == "specs")
    assert specs_call[3]["capacity"]["unit"] == "GB"
    assert specs_call[3]["rpm"]["unit"] == "RPM"
