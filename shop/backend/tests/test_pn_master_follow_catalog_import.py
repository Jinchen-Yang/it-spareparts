"""跟随 itsp 合并与目录导入墓碑并存：冲突清结、写穿一致与幂等。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.alias_schemas import MergeCreate
from app.catalog_import_models import CatalogImportConflict, CatalogPartLink
from app.config import Settings
from app.models import PN, SKU, AliasMerge, now_utc
from app.pn_master_models import PnMasterMergeConflict
from app.services.alias_merges import prepare_merge, preview_merge, process_one_merge
from app.services.catalog_import import conflict_report, run_import
from app.services.cloud_images import FakeCloudImages
from app.services.pn_master_sync import run_sync
from app.services.storage import MemoryStorage

pytestmark = pytest.mark.postgres


def import_settings():
    return Settings(app_env="test")


def follow_settings(postgres_settings, *, write_through=True):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        pn_master_follow_merges=True,
        pn_master_write_through=write_through,
        itsp_catalog_url="https://itsp.example/api/integrations/resale/parts",
        itsp_pn_master_token="secret",
    )


def create_product(database, users, name, *, quantity=1):
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm=name,
            pn_display=name,
            created_by=users["admin"].id,
            itsp_snapshot={},
        )
        pn.skus = [
            SKU(grade="good", qty_on_hand=quantity),
            SKU(grade="bad"),
        ]
        session.add(pn)
        session.flush()
        return pn.id


def add_link(
    database, pn_id, part_id, pn_std, *, status="active", merged_into=None
):
    with database.sessions.begin() as session:
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=part_id,
                pn_id=pn_id,
                pn_std=pn_std,
                status=status,
                merged_into_part_id=merged_into,
                # 源版本早于后续 10-24 墓碑；last_seen 才是本地收到时间。
                upstream_updated_at=datetime(2026, 10, 23, tzinfo=UTC),
                last_seen_at=now_utc(),
            )
        )


def item(part_id, pn_std, *, status="active", merged_into=None):
    return {
        "partId": part_id,
        "pnStd": pn_std,
        "status": status,
        "mergedIntoId": merged_into,
        "mergedIntoPnStd": None,
        "machineOrPart": "整机",
        "description": f"{pn_std} 的描述",
        "brand": "新华三",
        "categoryMajor": "内存",
        "categoryMinor": None,
        "unit": "个",
        "needsReview": False,
        "isExcluded": False,
        "lockedFields": [],
        "updatedAt": "2026-10-24T00:00:00Z",
        "specs": [],
    }


def envelope(items):
    return {
        "schemaVersion": 1,
        "items": items,
        "hasMore": False,
        "nextCursor": "c1" if items else None,
    }


class ListProvider:
    def __init__(self, page):
        self.page = page

    def list_parts(self, cursor, limit):
        return self.page


class SyncProvider:
    def __init__(self, source, target):
        self.source = source
        self.target = target

    def changes(self, after=None, limit=500, *, since=None, actor_user):
        return {
            "items": [
                {
                    "part_id": self.source,
                    "pn_std": f"PN-{self.source}",
                    "status": "merged",
                    "merged_into_id": self.target,
                    "version": "2026-10-24T00:00:00+00:00",
                }
            ],
            "has_more": False,
            "next_cursor": "c1",
        }

    def batch_get(self, part_ids, *, actor_user):
        return {"items": [], "missing": list(part_ids)}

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


class FakeMaster:
    def __init__(self):
        self.calls = []

    def merge_parts(self, **kwargs):
        self.calls.append(kwargs)
        return {"merge_log_id": 1}


def run_import_page(database, source, target, *, cursor="c1"):
    page = envelope(
        [item(source, f"PN-{source}", status="merged", merged_into=target)]
    )
    page["nextCursor"] = cursor
    return run_import(
        database.sessions,
        import_settings(),
        provider=ListProvider(page),
    )


def conflicts(database):
    with database.sessions() as session:
        return {
            row.kind: row.status
            for row in session.scalars(select(CatalogImportConflict)).all()
        }


def apply_shop_merge(database, settings, source, target):
    with database.sessions() as session:
        preview = preview_merge(session, source, target, database_actor(database))
        payload = MergeCreate(
            source_pn_id=source,
            target_pn_id=target,
            version_token=preview.version_token,
            idempotency_key=uuid4(),
        )
        merge = prepare_merge(
            session,
            payload,
            database_actor(database),
            settings=settings,
            actor_user="admin",
        )
    storage = MemoryStorage()
    assert process_one_merge(
        database.sessions, storage, FakeCloudImages(storage), settings=settings
    )
    return merge


def database_actor(database):
    from app.models import User

    with database.sessions() as session:
        return session.scalar(select(User.id).where(User.username == "admin"))


def test_catalog_import_tombstone_then_follow_merge_resolves_conflict(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "CI-FOLLOW-PA")
    pb = create_product(postgres_database, users, "CI-FOLLOW-PB")
    add_link(postgres_database, pa, 10101, "A-STD")
    add_link(postgres_database, pb, 10102, "B-STD")
    imported = run_import_page(postgres_database, 10101, 10102)
    assert imported["tombstone_count"] == 1 and imported["conflict_count"] == 1
    assert conflicts(postgres_database) == {"tombstone_existing": "open"}

    settings = follow_settings(postgres_settings)
    result = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10101, 10102),
    )
    assert result["follow_merged"] == 1
    with postgres_database.sessions() as session:
        merge = session.scalar(select(AliasMerge))
        assert merge is not None and merge.status == "queued"
    assert conflicts(postgres_database) == {"tombstone_existing": "resolved"}

    # 完成 shop 合并后重复同步：按商品状态判已处理，不产生第二个任务。
    storage = MemoryStorage()
    assert process_one_merge(
        postgres_database.sessions, storage, FakeCloudImages(storage), settings=settings
    )
    again = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10101, 10102),
    )
    assert again["follow_already"] == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 1


def test_follow_merge_completed_then_catalog_import_records_no_conflict(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "CI-AFTER-PA")
    pb = create_product(postgres_database, users, "CI-AFTER-PB")
    add_link(postgres_database, pa, 10201, "A-STD")
    add_link(postgres_database, pb, 10202, "B-STD")
    settings = follow_settings(postgres_settings)
    run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10201, 10202),
    )
    storage = MemoryStorage()
    assert process_one_merge(
        postgres_database.sessions, storage, FakeCloudImages(storage), settings=settings
    )
    result = run_import_page(postgres_database, 10201, 10202)
    assert result["conflict_count"] == 0
    assert "tombstone_existing" not in conflict_report(postgres_database.sessions)
    with postgres_database.sessions() as session:
        assert session.scalar(select(AliasMerge)).status == "applied"


def test_shop_write_through_merge_then_catalog_import_records_no_conflict(
    postgres_settings, postgres_database, users, monkeypatch
):
    pa = create_product(postgres_database, users, "CI-WT-PA")
    pb = create_product(postgres_database, users, "CI-WT-PB")
    add_link(postgres_database, pa, 10301, "A-STD")
    add_link(postgres_database, pb, 10302, "B-STD")
    fake = FakeMaster()
    monkeypatch.setattr(
        "app.services.alias_merges.build_pn_master_client", lambda settings: fake
    )
    settings = follow_settings(postgres_settings)
    merge = apply_shop_merge(postgres_database, settings, pa, pb)
    with postgres_database.sessions() as session:
        assert session.get(AliasMerge, merge.id).status == "applied"
    assert len(fake.calls) == 1
    # 旧一轮目录导入记录的两类冲突，在确认一致后由本行清结。
    with postgres_database.sessions.begin() as session:
        for kind in ("tombstone_existing", "shop_already_merged"):
            session.add(
                CatalogImportConflict(
                    source_namespace="itsp",
                    part_id=10301,
                    kind=kind,
                    detail={},
                    status="open",
                    first_seen_at=now_utc(),
                    last_seen_at=now_utc(),
                )
            )
    result = run_import_page(postgres_database, 10301, 10302)
    assert result["conflict_count"] == 0
    assert conflict_report(postgres_database.sessions) == {}
    with postgres_database.sessions() as session:
        statuses = {
            row.kind: row.status
            for row in session.scalars(select(CatalogImportConflict)).all()
        }
    assert statuses == {"tombstone_existing": "resolved", "shop_already_merged": "resolved"}


def test_genuine_tombstone_conflict_remains_open(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "CI-REAL-PA")
    pb = create_product(postgres_database, users, "CI-REAL-PB")
    add_link(postgres_database, pa, 10401, "A-STD")
    add_link(postgres_database, pb, 10402, "B-STD")
    result = run_import_page(postgres_database, 10401, 10402)
    assert result["conflict_count"] == 1
    assert conflicts(postgres_database) == {"tombstone_existing": "open"}
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 0


def test_repeated_import_and_follow_are_idempotent(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "CI-IDEM-PA")
    pb = create_product(postgres_database, users, "CI-IDEM-PB")
    add_link(postgres_database, pa, 10501, "A-STD")
    add_link(postgres_database, pb, 10502, "B-STD")
    run_import_page(postgres_database, 10501, 10502)
    run_import_page(postgres_database, 10501, 10502)
    with postgres_database.sessions() as session:
        rows = session.scalars(select(CatalogImportConflict)).all()
        assert len(rows) == 1 and rows[0].status == "open"

    settings = follow_settings(postgres_settings)
    first = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10501, 10502),
    )
    second = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10501, 10502),
    )
    assert first["follow_merged"] == 1
    assert second["follow_already"] == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 1
        assert conflicts(postgres_database) == {"tombstone_existing": "resolved"}
    run_import_page(postgres_database, 10501, 10502)
    assert conflicts(postgres_database) == {"tombstone_existing": "resolved"}


def test_catalog_import_tombstone_rebind_then_resolves_conflict(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "CI-REBIND-PA")
    add_link(postgres_database, pa, 10601, "A-STD")
    # B 的映射存在但尚未绑定商品，满足改绑分支且不让全量收尾误报一跳断裂。
    with postgres_database.sessions.begin() as session:
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=10602,
                pn_id=None,
                pn_std="B-STD",
                status="active",
                upstream_updated_at=datetime(2026, 10, 23, tzinfo=UTC),
                last_seen_at=now_utc(),
            )
        )
    run_import_page(postgres_database, 10601, 10602)
    assert conflicts(postgres_database) == {"tombstone_existing": "open"}
    settings = follow_settings(postgres_settings)
    result = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10601, 10602),
    )
    assert result["follow_rebound"] == 1
    with postgres_database.sessions() as session:
        target = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 10602)
        )
        assert target is not None and target.pn_id == pa and target.status == "active"
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 0
    assert conflicts(postgres_database) == {"tombstone_existing": "resolved"}


def test_directory_import_deactivated_shell_then_follow_is_already(
    postgres_settings, postgres_database
):
    # 目录导入先建两个纯目录壳；给 B 加库存使其不再是纯空壳。
    run_import(
        postgres_database.sessions,
        import_settings(),
        provider=ListProvider(envelope([item(10701, "SHELL-A"), item(10702, "SHELL-B")])),
    )
    with postgres_database.sessions.begin() as session:
        pb = session.scalar(select(PN).where(PN.pn_norm == "SHELL-B"))
        assert pb is not None
        next(sku for sku in pb.skus if sku.grade == "good").qty_on_hand = 1
    imported = run_import_page(postgres_database, 10701, 10702, cursor="c2")
    assert imported["deactivated_count"] == 1 and imported["conflict_count"] == 0
    with postgres_database.sessions() as session:
        pa = session.scalar(select(PN).where(PN.pn_norm == "SHELL-A"))
        assert pa is not None and pa.catalog_active is False
        link_a = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 10701)
        )
        assert link_a.status == "merged" and link_a.pn_id == pa.id
        link_b = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 10702)
        )
        pb_id = link_b.pn_id
        assert pb_id is not None
    settings = follow_settings(postgres_settings)
    first = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10701, 10702),
    )
    second = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10701, 10702),
    )
    assert first["follow_already"] == 1
    assert second["follow_already"] == 1
    with postgres_database.sessions() as session:
        pa = session.scalar(select(PN).where(PN.pn_norm == "SHELL-A"))
        link_b = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 10702)
        )
        assert pa.catalog_active is False
        assert link_b.pn_id == pb_id and link_b.status == "active"
        assert (
            session.scalar(
                select(func.count())
                .select_from(PnMasterMergeConflict)
                .where(PnMasterMergeConflict.status == "open")
            )
            == 0
        )


def test_inactive_non_shell_source_still_records_source_not_active(
    postgres_settings, postgres_database, users
):
    pa = create_product(postgres_database, users, "INACTIVE-PA", quantity=1)
    pb = create_product(postgres_database, users, "INACTIVE-PB", quantity=1)
    with postgres_database.sessions.begin() as session:
        session.get(PN, pa).catalog_active = False
    add_link(
        postgres_database,
        pa,
        10801,
        "A-STD",
        status="merged",
        merged_into=10802,
    )
    add_link(postgres_database, pb, 10802, "B-STD")
    settings = follow_settings(postgres_settings)
    first = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10801, 10802),
    )
    second = run_sync(
        postgres_database.sessions,
        settings,
        provider=SyncProvider(10801, 10802),
    )
    assert first["follow_conflict"] == 1 and second["follow_conflict"] == 1
    with postgres_database.sessions() as session:
        rows = session.scalars(select(PnMasterMergeConflict)).all()
        assert len(rows) == 1
        assert rows[0].kind == "source_not_active" and rows[0].status == "open"
        link_b = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.part_id == 10802)
        )
        assert link_b.pn_id == pb and link_b.status == "active"
