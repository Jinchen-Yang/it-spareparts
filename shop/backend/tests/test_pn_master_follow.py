"""跟随 itsp 合并墓碑：两侧商品、仅源 link 改绑空壳、冲突与开关关闭。"""

import json
import sys

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import Settings
from app.models import PN, SKU, AliasMerge, AuditLog, CatalogPartLink, now_utc
from app.pn_master_models import PnMasterMergeConflict
from app.services.alias_merges import change_merge_state, process_one_merge
from app.services.cloud_images import FakeCloudImages
from app.services.pn_master_sync import main, open_conflicts, run_sync
from app.services.storage import MemoryStorage

pytestmark = pytest.mark.postgres


def settings_for(postgres_settings, *, follow=True, write_through=True):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        pn_master_follow_merges=follow,
        pn_master_write_through=write_through,
        itsp_catalog_url="https://itsp.example/api/integrations/resale/parts",
        itsp_pn_master_token="secret",
    )


def create_product(database, users, name, *, active=True, quantity=0):
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm=name,
            pn_display=name,
            created_by=users["admin"].id,
            catalog_active=active,
            itsp_snapshot={},
        )
        pn.skus = [
            SKU(grade="good"),
            SKU(grade="bad", qty_on_hand=quantity),
        ]
        session.add(pn)
        session.flush()
        return pn.id


def add_link(database, pn_id, part_id, *, pn_std="MASTER", status="active", merged_into=None):
    with database.sessions.begin() as session:
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=part_id,
                pn_id=pn_id,
                pn_std=pn_std,
                status=status,
                merged_into_part_id=merged_into,
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )


def state(database, pn_id):
    with database.sessions() as session:
        pn = session.get(PN, pn_id)
        links = session.scalars(
            select(CatalogPartLink)
            .where(CatalogPartLink.pn_id == pn_id)
            .order_by(CatalogPartLink.part_id)
        ).all()
        return pn, list(links)


def detail(part_id, pn_std):
    return {
        "part_id": part_id,
        "pn_std": pn_std,
        "status": "active",
        "merged_into_id": None,
        "version": "v1",
        "fields": {},
        "specs": {},
        "aliases": [],
        "master_source": "import",
    }


class FakeProvider:
    def __init__(self, tombstones, details=None):
        self.tombstones = list(tombstones)
        self.details = details or {}
        self.change_calls = 0

    def changes(self, after=None, limit=500, *, since=None, actor_user):
        self.change_calls += 1
        return {
            "items": [
                {
                    "part_id": source,
                    "pn_std": f"PN-{source}",
                    "status": "merged",
                    "merged_into_id": target,
                    "version": "2026-10-24T08:00:00+00:00",
                }
                for source, target in self.tombstones
            ],
            "has_more": False,
            "next_cursor": "cursor-1",
        }

    def batch_get(self, part_ids, *, actor_user):
        return {"items": [], "missing": list(part_ids)}

    def get_part(self, part_id, *, actor_user):
        return self.details.get(part_id) or detail(part_id, f"PN-{part_id}")


def run(database, settings, provider):
    return run_sync(database.sessions, settings, provider=provider)


def test_both_products_create_shop_merge_and_mirror_source(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "FOLLOW-PA")
    pb = create_product(postgres_database, users, "FOLLOW-PB", quantity=1)
    add_link(postgres_database, pa, 9101, pn_std="A-STD")
    add_link(postgres_database, pb, 9102, pn_std="B-STD")
    provider = FakeProvider([(9101, 9102)])
    settings = settings_for(postgres_settings)
    result = run(postgres_database, settings, provider)
    assert result["follow_merged"] == 1
    with postgres_database.sessions() as session:
        merge = session.scalar(select(AliasMerge))
        assert merge is not None and merge.status == "queued"
        assert merge.source_pn_id == pa and merge.target_pn_id == pb
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "pn.itsp_follow_merge")
        )
        assert audit is not None and audit.detail["actor"] == "itsp-follow-merge"
    pn_a, links_a = state(postgres_database, pa)
    assert links_a[0].status == "merged" and links_a[0].merged_into_part_id == 9102
    # 重复墓碑不再创建第二个合并任务，也不重复改绑。
    again = run(postgres_database, settings, provider)
    assert again["follow_merged"] == 0
    with postgres_database.sessions() as session:
        merge = session.scalar(select(AliasMerge))
        assert merge is not None and merge.status == "queued"
        assert len(session.scalars(select(AliasMerge)).all()) == 1
        with pytest.raises(HTTPException) as error:
            change_merge_state(session, merge.id, users["admin"].id, cancel=True)
        assert error.value.status_code == 409
    storage, cloud = MemoryStorage(), None
    cloud = FakeCloudImages(storage)
    assert process_one_merge(
        postgres_database.sessions, storage, cloud, settings=settings
    )
    with postgres_database.sessions() as session:
        merge = session.scalar(select(AliasMerge))
        assert merge.status == "applied"
    assert state(postgres_database, pa)[0].merged_into_id == pb


def test_only_source_link_rebinds_missing_target_link(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "FOLLOW-REBIND-PA")
    add_link(postgres_database, pa, 9201, pn_std="A-STD")
    provider = FakeProvider([(9201, 9202)], details={9202: detail(9202, "B-STD")})
    settings = settings_for(postgres_settings)
    result = run(postgres_database, settings, provider)
    assert result["follow_rebound"] == 1
    with postgres_database.sessions() as session:
        source = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 9201)
        )
        assert source is not None
        assert source.status == "merged" and source.merged_into_part_id == 9202
        assert source.pn_id is None
        target = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 9202)
        )
        assert target is not None
        assert target.pn_id == pa and target.status == "active"
        assert target.pn_std == "B-STD"
        assert session.scalar(select(AliasMerge)) is None


def test_target_link_on_pure_shell_is_rebound_and_shell_deactivated(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "FOLLOW-SHELL-PA")
    shell = create_product(postgres_database, users, "FOLLOW-SHELL")
    add_link(postgres_database, pa, 9301, pn_std="A-STD")
    add_link(postgres_database, shell, 9302, pn_std="B-STD")
    provider = FakeProvider([(9301, 9302)])
    settings = settings_for(postgres_settings)
    result = run(postgres_database, settings, provider)
    assert result["follow_rebound"] == 1
    shell_pn, _ = state(postgres_database, shell)
    assert shell_pn.catalog_active is False
    with postgres_database.sessions() as session:
        source = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 9301)
        )
        target = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 9302)
        )
        assert source.status == "merged" and source.merged_into_part_id == 9302
        assert target is not None and target.pn_id == pa and target.status == "active"


def test_conflict_is_recorded_once_and_idempotent(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "FOLLOW-CONFLICT-PA")
    pb = create_product(
        postgres_database, users, "FOLLOW-CONFLICT-PB", active=False, quantity=1
    )
    add_link(postgres_database, pa, 9401, pn_std="A-STD")
    add_link(postgres_database, pb, 9402, pn_std="B-STD")
    provider = FakeProvider([(9401, 9402)])
    settings = settings_for(postgres_settings)
    first = run(postgres_database, settings, provider)
    second = run(postgres_database, settings, provider)
    assert first["follow_conflict"] == 1
    assert second["follow_conflict"] == 1
    with postgres_database.sessions() as session:
        rows = session.scalars(select(PnMasterMergeConflict)).all()
        assert len(rows) == 1
        assert rows[0].kind == "target_bound" and rows[0].status == "open"
        assert session.scalar(select(AliasMerge)) is None


def test_switch_off_only_counts_and_does_not_touch_links(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "FOLLOW-OFF-PA")
    pb = create_product(postgres_database, users, "FOLLOW-OFF-PB", quantity=1)
    add_link(postgres_database, pa, 9501, pn_std="A-STD")
    add_link(postgres_database, pb, 9502, pn_std="B-STD")
    provider = FakeProvider([(9501, 9502)])
    settings = settings_for(postgres_settings, follow=False)
    result = run(postgres_database, settings, provider)
    assert result["merged"] == 1
    assert result["follow_merged"] == 0
    _, links = state(postgres_database, pa)
    assert links[0].status == "active"
    with postgres_database.sessions() as session:
        assert session.scalar(select(AliasMerge)) is None



def test_follow_switch_defaults_false_and_reads_environment(monkeypatch):
    monkeypatch.delenv("PN_MASTER_FOLLOW_MERGES", raising=False)
    assert Settings().pn_master_follow_merges is False
    monkeypatch.setenv("PN_MASTER_FOLLOW_MERGES", "true")
    assert Settings().pn_master_follow_merges is True


def test_conflicts_cli_lists_only_open_rows(
    postgres_settings, postgres_database, users, monkeypatch, capsys
):
    pa = create_product(postgres_database, users, "FOLLOW-CLI-PA")
    pb = create_product(
        postgres_database, users, "FOLLOW-CLI-PB", active=False, quantity=1
    )
    add_link(postgres_database, pa, 9601, pn_std="A-STD")
    add_link(postgres_database, pb, 9602, pn_std="B-STD")
    settings = settings_for(postgres_settings)
    run(postgres_database, settings, FakeProvider([(9601, 9602)]))
    with postgres_database.sessions.begin() as session:
        session.add(
            PnMasterMergeConflict(
                source_part_id=9603,
                target_part_id=9604,
                kind="target_bound",
                detail={},
                status="resolved",
                first_seen_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
    assert len(open_conflicts(postgres_database.sessions)) == 1
    class _Database:
        sessions = postgres_database.sessions

        def dispose(self):
            return None

    monkeypatch.setattr("app.services.pn_master_sync.get_settings", lambda: settings)
    monkeypatch.setattr("app.services.pn_master_sync.Database", lambda value: _Database())
    monkeypatch.setattr(sys, "argv", ["pn-master-sync", "--conflicts"])
    main()
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["source_part_id"] == 9601 and payload["target_part_id"] == 9602
    assert payload["reason"] == "target_bound"
    assert set(payload) == {
        "source_part_id",
        "target_part_id",
        "reason",
        "first_seen_at",
        "last_seen_at",
        "pn_id",
    }
