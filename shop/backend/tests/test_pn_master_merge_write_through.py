"""shop 合并写穿 itsp：四种 link 组合、失败不合并、同请求号重试幂等。"""

from contextlib import contextmanager
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import Settings
from app.main import create_app
from app.models import PN, SKU, AliasMerge, CatalogPartLink, now_utc
from app.services.alias_merges import MERGE_NAMESPACE, process_one_merge
from app.services.cloud_images import FakeCloudImages
from app.services.itsp_pn_master import PnMasterRejected, PnMasterUnavailable
from app.services.storage import MemoryStorage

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
def signed_in(settings, database):
    app = create_app(settings, database=database)
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": PASSWORD}
        )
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
                    upstream_updated_at=now_utc(),
                    last_seen_at=now_utc(),
                )
            )
        return pn.id


def link(database, pn_id):
    with database.sessions() as session:
        return session.scalar(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == "itsp",
                CatalogPartLink.pn_id == pn_id,
            )
        )


def merge_count(database):
    with database.sessions() as session:
        return session.scalar(select(func.count()).select_from(AliasMerge))


class FakeMaster:
    def __init__(self):
        self.merge_calls = []
        self.alias_calls = []
        self.merge_error = None
        self.alias_error = None

    def merge_parts(
        self,
        *,
        source_part_id,
        target_part_id,
        reason,
        actor_user,
        request_id,
        timeout,
    ):
        self.merge_calls.append(
            (source_part_id, target_part_id, actor_user, request_id, timeout)
        )
        if self.merge_error is not None:
            raise self.merge_error
        return {
            "merge_log_id": 1,
            "source_part_id": source_part_id,
            "target_part_id": target_part_id,
        }

    def create_alias(self, *, pn_raw, part_id, actor_user, request_id):
        self.alias_calls.append((pn_raw, part_id, actor_user, request_id))
        if self.alias_error is not None:
            raise self.alias_error
        return {
            "alias_id": 9,
            "pn_raw": pn_raw,
            "pn_std": pn_raw,
            "part_id": part_id,
            "source": "shop",
            "status": "active",
        }

    def get_part(self, part_id, *, actor_user):
        return {
            "part_id": part_id,
            "pn_std": f"PN-{part_id}",
            "status": "active",
            "merged_into_id": None,
            "version": "v1",
            "fields": {},
            "specs": {},
            "aliases": [],
            "master_source": "import",
        }


def pair_body(client, source_id, target_id):
    preview = client.post(
        "/api/alias-merges/preview",
        json={"source_pn_id": str(source_id), "target_pn_id": str(target_id)},
    )
    assert preview.status_code == 200, preview.text
    return {
        "source_pn_id": str(source_id),
        "target_pn_id": str(target_id),
        "version_token": preview.json()["version_token"],
        "idempotency_key": str(uuid4()),
    }


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def cloud(storage):
    return FakeCloudImages(storage)


def apply_merge(database, storage, cloud, settings, merge_id):
    assert process_one_merge(
        database.sessions, storage, cloud, settings=settings
    )
    with database.sessions() as session:
        return session.get(AliasMerge, merge_id).status


def test_both_links_merge_itsp_first_and_mirror_source_link(
    postgres_settings, postgres_database, users, monkeypatch
):
    settings = settings_for(postgres_settings)
    source = create_product(
        postgres_database, users, "WRITE-BOTH-SOURCE", part_id=7101, pn_std="SOURCE-STD"
    )
    target = create_product(
        postgres_database, users, "WRITE-BOTH-TARGET", part_id=7102, pn_std="TARGET-STD"
    )
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        body = pair_body(client, source, target)
        response = client.post("/api/alias-merges", json=body)
        assert response.status_code == 202, response.text
        assert len(fake.merge_calls) == 1
        source_part, target_part, actor, request_id, timeout = fake.merge_calls[0]
        assert (source_part, target_part, actor, timeout) == (7101, 7102, "admin", 120)
        expected = uuid5(MERGE_NAMESPACE, f"merge:{body['idempotency_key']}")
        assert request_id == expected
        merged_link = link(postgres_database, source)
        assert merged_link.status == "merged"
        assert merged_link.merged_into_part_id == 7102


def test_itsp_conflict_prevents_shop_merge_and_retry_reuses_request(
    postgres_settings, postgres_database, users, monkeypatch
):
    settings = settings_for(postgres_settings)
    source = create_product(
        postgres_database, users, "WRITE-FAIL-SOURCE", part_id=7201, pn_std="S"
    )
    target = create_product(
        postgres_database, users, "WRITE-FAIL-TARGET", part_id=7202, pn_std="T"
    )
    fake = FakeMaster()
    fake.merge_error = PnMasterRejected(409, {"code": "already_merged", "message": "已合并"})
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        body = pair_body(client, source, target)
        response = client.post("/api/alias-merges", json=body)
        assert response.status_code == 409
        assert merge_count(postgres_database) == 0
        assert link(postgres_database, source).status == "active"
        with postgres_database.sessions() as session:
            quantities = {
                sku.grade: sku.qty_on_hand
                for sku in session.scalars(select(SKU).where(SKU.pn_id.in_([source, target])))
            }
        assert quantities == {"good": 0, "bad": 0}

        fake.merge_error = PnMasterUnavailable("主数据服务暂不可用")
        unavailable = client.post("/api/alias-merges", json=body)
        assert unavailable.status_code == 503
        first_request_id = fake.merge_calls[-1][3]

        fake.merge_error = None
        retried = client.post("/api/alias-merges", json=body)
        assert retried.status_code == 202, retried.text
        assert fake.merge_calls[-1][3] == first_request_id
        assert merge_count(postgres_database) == 1


def test_target_only_link_registers_source_display_as_alias_after_apply(
    postgres_settings, postgres_database, users, monkeypatch, storage, cloud
):
    settings = settings_for(postgres_settings)
    source = create_product(postgres_database, users, "WRITE-TARGET-ONLY-SOURCE")
    target = create_product(
        postgres_database, users, "WRITE-TARGET-ONLY-TARGET", part_id=7302, pn_std="B-STD"
    )
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        body = pair_body(client, source, target)
        response = client.post("/api/alias-merges", json=body)
        assert response.status_code == 202, response.text
        assert fake.merge_calls == []
        assert apply_merge(
            postgres_database, storage, cloud, settings, UUID(response.json()["id"])
        ) == "applied"
    assert len(fake.alias_calls) == 1
    assert fake.alias_calls[0][:3] == ("WRITE-TARGET-ONLY-SOURCE", 7302, "admin")
    assert link(postgres_database, target).status == "active"


def test_source_only_link_rebinds_to_target_after_apply(
    postgres_settings, postgres_database, users, monkeypatch, storage, cloud
):
    settings = settings_for(postgres_settings)
    source = create_product(
        postgres_database, users, "WRITE-SOURCE-ONLY-SOURCE", part_id=7401, pn_std="A-STD"
    )
    target = create_product(postgres_database, users, "WRITE-SOURCE-ONLY-TARGET")
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        body = pair_body(client, source, target)
        response = client.post("/api/alias-merges", json=body)
        assert response.status_code == 202, response.text
        assert fake.merge_calls == []
        assert apply_merge(
            postgres_database, storage, cloud, settings, UUID(response.json()["id"])
        ) == "applied"
    moved = link(postgres_database, target)
    assert moved is not None
    assert moved.part_id == 7401
    assert moved.status == "active"
    assert link(postgres_database, source) is None


def test_no_links_keeps_existing_behavior(
    postgres_settings, postgres_database, users, monkeypatch, storage, cloud
):
    settings = settings_for(postgres_settings)
    source = create_product(postgres_database, users, "WRITE-NONE-SOURCE")
    target = create_product(postgres_database, users, "WRITE-NONE-TARGET")
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        response = client.post(
            "/api/alias-merges", json=pair_body(client, source, target)
        )
        assert response.status_code == 202, response.text
        assert apply_merge(
            postgres_database, storage, cloud, settings, UUID(response.json()["id"])
        ) == "applied"
    assert fake.merge_calls == [] and fake.alias_calls == []
    assert link(postgres_database, source) is None and link(postgres_database, target) is None


def test_switch_off_does_not_construct_client_or_touch_links(
    postgres_settings, postgres_database, users, monkeypatch, storage, cloud
):
    settings = settings_for(postgres_settings, enabled=False)
    source = create_product(
        postgres_database, users, "WRITE-OFF-SOURCE", part_id=7501, pn_std="A"
    )
    target = create_product(
        postgres_database, users, "WRITE-OFF-TARGET", part_id=7502, pn_std="B"
    )
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client",
        lambda settings: pytest.fail("开关关闭时不应构造主数据客户端"),
    )
    with signed_in(settings, postgres_database) as client:
        response = client.post(
            "/api/alias-merges", json=pair_body(client, source, target)
        )
        assert response.status_code == 202, response.text
        assert apply_merge(
            postgres_database, storage, cloud, settings, UUID(response.json()["id"])
        ) == "applied"
    assert fake.merge_calls == [] and fake.alias_calls == []
    assert link(postgres_database, source).status == "active"
    assert link(postgres_database, source).merged_into_part_id is None


def test_cancel_written_through_merge_is_blocked_and_retry_keeps_request(
    postgres_settings, postgres_database, users, monkeypatch
):
    settings = settings_for(postgres_settings)
    source = create_product(
        postgres_database, users, "WRITE-CANCEL-SOURCE", part_id=7601, pn_std="A"
    )
    target = create_product(
        postgres_database, users, "WRITE-CANCEL-TARGET", part_id=7602, pn_std="B"
    )
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        response = client.post(
            "/api/alias-merges", json=pair_body(client, source, target)
        )
        assert response.status_code == 202, response.text
        merge_id = response.json()["id"]
        assert response.json()["itsp_written"] is True
        blocked = client.post(f"/api/alias-merges/{merge_id}/cancel")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "merge_written_to_master"
        assert "主数据已合并" in blocked.json()["detail"]["message"]
        with postgres_database.sessions() as session:
            assert session.get(AliasMerge, UUID(merge_id)).status == "queued"
        # 失败任务仍可重试；重试不会重复调用 itsp，原请求号保持不变。
        with postgres_database.sessions.begin() as session:
            merge = session.get(AliasMerge, UUID(merge_id))
            merge.status = "failed"
            merge.error_code = "cloud_copy_or_publish_failed"
        retried = client.post(f"/api/alias-merges/{merge_id}/retry")
        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "queued"
        assert len(fake.merge_calls) == 1


@pytest.mark.parametrize("case", ["target_only", "source_only", "none", "switch_off"])
def test_cancel_other_link_combinations_and_switch_off_remain_allowed(
    postgres_settings, postgres_database, users, monkeypatch, case
):
    settings = settings_for(postgres_settings, enabled=case != "switch_off")
    suffix = {
        "target_only": "TO",
        "source_only": "SO",
        "none": "NONE",
        "switch_off": "OFF",
    }[case]
    source_part = (
        7701
        if case == "switch_off"
        else 7711
        if case == "source_only"
        else None
    )
    target_part = 7702 if case in {"target_only", "switch_off"} else None
    source = create_product(
        postgres_database,
        users,
        f"WRITE-CANCEL-{suffix}-SOURCE",
        part_id=source_part,
        pn_std="A" if source_part else None,
    )
    target = create_product(
        postgres_database,
        users,
        f"WRITE-CANCEL-{suffix}-TARGET",
        part_id=target_part,
        pn_std="B" if target_part else None,
    )
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    with signed_in(settings, postgres_database) as client:
        response = client.post(
            "/api/alias-merges", json=pair_body(client, source, target)
        )
        assert response.status_code == 202, response.text
        merge_id = response.json()["id"]
        assert response.json()["itsp_written"] is False
        cancelled = client.post(f"/api/alias-merges/{merge_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
    assert fake.merge_calls == []
