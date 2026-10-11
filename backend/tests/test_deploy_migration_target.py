"""目标写入依赖新图库和库存基础；使用随机schema、真实图片与假OSS。"""

import hashlib
import sys
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import event, func, select, text

from app.db import Base, Database
from app.models import PN, SKU, AuditLog, Image, StockTxn, User

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy.migrate_legacy.source import (  # noqa: E402
    MigrationError,
    Snapshot,
    SourceAccount,
    SourceImage,
    SourcePN,
)
from deploy.migrate_legacy.target import apply_snapshot  # noqa: E402


@pytest.fixture
def target_database(postgres_settings):
    # 创建当前模型的隔离schema；Alembic往返由图库/库存各自的迁移测试覆盖。
    administration = Database(postgres_settings)
    database = Database(postgres_settings)
    schema = f"legacy_target_{uuid4().hex}"

    @event.listens_for(database.engine, "do_connect")
    def schema_connection(dialect, record, args, parameters):
        parameters["options"] = parameters.get("options", "") + f" -c search_path={schema}"

    with administration.engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        Base.metadata.create_all(database.engine)
        actor = uuid4()
        with database.sessions.begin() as session:
            session.add(
                User(
                    id=actor,
                    username="migration",
                    password_hash="unused",
                    display_name="迁移测试",
                    role="admin",
                    active=True,
                )
            )
        yield database, actor
    finally:
        database.dispose()
        with administration.engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        administration.dispose()


class FakeOSS:
    def __init__(self):
        self.objects = {}
        self.fail_thumbnail_once = False
        self.calls = []

    def put_verified(self, key, data, content_type):
        self.calls.append(key)
        if key.startswith("thumb/") and self.fail_thumbnail_once:
            self.fail_thumbnail_once = False
            raise MigrationError("合成上传中断")
        if key in self.objects:
            assert self.objects[key] == data
        else:
            self.objects[key] = data


@pytest.fixture
def migration_input(tmp_path):
    output = BytesIO()
    PillowImage.new("RGB", (24, 32), "blue").save(output, format="PNG")
    data = output.getvalue()
    (tmp_path / "old.png").write_bytes(data)
    first = SourceImage(
        str(uuid4()),
        "TEST-PN",
        "old.png",
        "旧图片.png",
        "image/png",
        hashlib.sha256(data).hexdigest(),
        len(data),
        "local",
        "photo_main",
        0,
    )
    snapshot = Snapshot(
        (SourcePN("TEST-PN", "TEST-PN", description="旧共享描述"),),
        (first, replace(first, source_id=str(uuid4()), kind="photo_detail")),
        (
            SourceAccount(str(uuid4()), "TEST-PN", "去敏合同", 3, "期初说明"),
            SourceAccount(str(uuid4()), "TEST-PN", "另一来源", 0, ""),
        ),
    )
    return snapshot, tmp_path


def apply(database, actor, snapshot, root, storage):
    return apply_snapshot(
        database,
        snapshot,
        source_id="test-snapshot",
        actor_id=actor,
        files_root=root,
        provider="local",
        storage=storage,
    )


def test_target_idempotent_images_opening_and_audit(target_database, migration_input):
    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    first = apply(database, actor, snapshot, root, storage)
    second = apply(database, actor, snapshot, root, storage)
    assert first == second
    assert first["applied_image_references"] == 2
    assert first["verified_opening_bad_quantity"] == 3
    assert len(storage.objects) == 2  # 同PN重复内容只有一原图一缩略图
    with database.sessions() as session:
        pn = session.scalar(select(PN))
        image = session.scalar(select(Image))
        assert image.filename == "TEST-PN_1.png"
        assert image.original_filename == "旧图片.png"
        assert image.status == "gallery" and image.source == "legacy"
        assert pn.next_image_no == 2 and pn.gallery_revision == 1 and pn.has_image
        assert dict(session.execute(select(SKU.grade, SKU.qty_on_hand)).all()) == {
            "good": 0,
            "bad": 3,
        }
        txns = session.scalars(select(StockTxn).order_by(StockTxn.qty)).all()
        assert [txn.qty for txn in txns] == [0, 3]
        assert all(txn.kind == "opening" and txn.sn is None for txn in txns)
        assert txns[1].origin["source_reference"] == "去敏合同"
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert all(row.actor_id == actor for row in session.scalars(select(AuditLog)))


def test_interrupted_upload_keeps_intent_and_resumes_without_new_number(
    target_database, migration_input
):
    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    storage.fail_thumbnail_once = True
    with pytest.raises(MigrationError, match="中断"):
        apply(database, actor, snapshot, root, storage)
    with database.sessions() as session:
        assert session.scalar(select(Image.status)) == "processing"
        assert session.scalar(select(PN.next_image_no)) == 2
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 0
    apply(database, actor, snapshot, root, storage)
    with database.sessions() as session:
        assert session.scalar(select(Image.status)) == "gallery"
        assert session.scalar(select(PN.next_image_no)) == 2
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 2


def test_changed_snapshot_cannot_reimport_or_overwrite_employee_fields(
    target_database, migration_input
):
    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    apply(database, actor, snapshot, root, storage)
    with database.sessions.begin() as session:
        session.scalar(select(PN)).summary = "员工修改后的描述"
    apply(database, actor, snapshot, root, storage)
    with database.sessions() as session:
        assert session.scalar(select(PN.summary)) == "员工修改后的描述"
    changed = replace(snapshot, accounts=(replace(snapshot.accounts[0], quantity=9),))
    with pytest.raises(MigrationError, match="发生变化"):
        apply(database, actor, changed, root, storage)
    with database.sessions() as session:
        assert session.scalar(select(SKU.qty_on_hand).where(SKU.grade == "bad")) == 3


def test_soft_deleted_existing_image_is_not_resurrected(target_database, migration_input):
    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    apply(database, actor, snapshot, root, storage)
    with database.sessions.begin() as session:
        session.scalar(select(Image)).status = "deleted"
    with pytest.raises(MigrationError, match="已被员工删除"):
        apply(database, actor, snapshot, root, storage)


def test_concurrent_retries_publish_once(target_database, migration_input):
    from concurrent.futures import ThreadPoolExecutor

    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(apply, database, actor, snapshot, root, storage) for _ in range(2)]
        reports = [future.result(timeout=15) for future in futures]
    assert reports[0] == reports[1]
    with database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.scalar(select(PN.next_image_no)) == 2
        assert session.scalar(select(PN.gallery_revision)) == 1
        assert session.scalar(select(SKU.qty_on_hand).where(SKU.grade == "bad")) == 3


def test_dry_run_review_blocks_candidate_or_overflow_without_writes(
    target_database, migration_input
):
    from app.inventory_schemas import MAX_QUANTITY
    from deploy.migrate_legacy.target import review_target

    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    apply(database, actor, snapshot, root, storage)
    with database.sessions.begin() as session:
        session.scalar(select(Image)).status = "candidate"
    with pytest.raises(MigrationError, match="候选区"):
        review_target(database, snapshot, "test-snapshot")
    with database.sessions.begin() as session:
        session.scalar(select(Image)).status = "gallery"
        session.scalar(select(SKU).where(SKU.grade == "bad")).qty_on_hand = MAX_QUANTITY
    with pytest.raises(MigrationError, match="库存数量上限"):
        review_target(database, snapshot, "another-source")


def test_new_pn_research_is_atomic_once_and_preserves_legacy_fields(
    target_database, migration_input
):
    from app.agents.jobs import apply_fields, claim_research
    from app.models import AgentJob, AgentRun

    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    apply(database, actor, snapshot, root, storage)
    apply(database, actor, snapshot, root, storage)
    with database.sessions.begin() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "research")
            )
            == 1
        )
        claim = claim_research(session, 0.7)
        assert claim is not None
        run = session.get(AgentRun, claim.run_id)
        assert run.snapshot["fields"]["good_description"] == "旧共享描述"
        assert run.snapshot["fields"]["bad_description"] == "旧共享描述"
        fields = [
            {"field": "summary", "value": "AI不应替换摘要", "eligible": True, "confidence": 0.99},
            {
                "field": "bad_description",
                "value": "AI不应替换描述",
                "eligible": True,
                "confidence": 0.99,
            },
            {"field": "brand", "value": "可补空品牌", "eligible": True, "confidence": 0.99},
        ]
        assert apply_fields(session, claim, {"fields": fields})
    with database.sessions() as session:
        pn = session.scalar(select(PN))
        assert pn.summary == "旧共享描述"
        assert pn.brand == "可补空品牌"
        assert session.scalar(select(SKU.description).where(SKU.grade == "bad")) == "旧共享描述"
        assert pn.ai_field_revisions["summary"] > 0


def create_alias_state(database, actor, pn_id, *, merged):
    from app.models import AliasMerge, PnMergeReservation

    with database.sessions.begin() as session:
        destination = PN(pn_norm="TEST-MAIN", pn_display="TEST-MAIN", created_by=actor)
        session.add(destination)
        session.flush()
        if merged:
            session.get(PN, pn_id).merged_into_id = destination.id
        else:
            merge = AliasMerge(
                source_pn_id=pn_id,
                target_pn_id=destination.id,
                idempotency_key=uuid4(),
                snapshot={},
                created_by=actor,
            )
            session.add(merge)
            session.flush()
            session.add(PnMergeReservation(pn_id=pn_id, merge_id=merge.id))


@pytest.mark.parametrize("merged", [True, False])
def test_migration_dry_run_refuses_merged_or_reserved_targets(
    target_database, migration_input, merged
):
    from deploy.migrate_legacy.target import review_target

    database, actor = target_database
    snapshot, root = migration_input
    storage = FakeOSS()
    apply(database, actor, snapshot, root, storage)
    with database.sessions() as session:
        pn_id = session.scalar(select(PN.id))
    create_alias_state(database, actor, pn_id, merged=merged)
    with pytest.raises(MigrationError, match="合并"):
        review_target(database, snapshot, "test-snapshot")
    calls_before = len(storage.calls)
    with pytest.raises(MigrationError, match="合并"):
        apply(database, actor, snapshot, root, storage)
    assert len(storage.calls) == calls_before
    with database.sessions() as session:
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 3


def test_migration_rechecks_after_preflight_and_image_copy(target_database, migration_input):
    from deploy.migrate_legacy.source import read_image
    from deploy.migrate_legacy.target import finish_image, prepare_image, upsert_pns

    database, actor = target_database
    snapshot, root = migration_input
    pn_id = upsert_pns(database, snapshot, "test-snapshot", actor)["TEST-PN"]
    _, info = read_image(root, snapshot.images[0], provider="local")
    image_id, _ = prepare_image(database, snapshot.images[0], info, "test-snapshot", pn_id, actor)
    create_alias_state(database, actor, pn_id, merged=False)
    with pytest.raises(MigrationError, match="合并"):
        upsert_pns(database, snapshot, "test-snapshot", actor)
    with pytest.raises(MigrationError, match="合并"):
        prepare_image(database, snapshot.images[0], info, "test-snapshot", pn_id, actor)
    with pytest.raises(MigrationError, match="合并"):
        finish_image(database, snapshot.images[0], image_id, "test-snapshot", pn_id, actor)
    with database.sessions() as session:
        assert session.scalar(select(Image.status)) == "processing"
        assert session.scalar(select(PN.gallery_revision).where(PN.id == pn_id)) == 0
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 0


def test_research_enqueue_failure_rolls_back_new_pn_and_skus(
    target_database, migration_input, monkeypatch
):
    from app.agents import jobs
    from app.models import AgentJob
    from deploy.migrate_legacy.target import upsert_pns

    database, actor = target_database
    snapshot, _ = migration_input
    enqueue = jobs.enqueue_research

    def fail_after_enqueue(session, pn):
        assert {sku.grade for sku in pn.skus} == {"good", "bad"}
        assert session.scalar(select(func.count()).select_from(SKU).where(SKU.pn_id == pn.id)) == 2
        enqueue(session, pn)
        raise MigrationError("合成入队后事务故障")

    monkeypatch.setattr(jobs, "enqueue_research", fail_after_enqueue)
    with pytest.raises(MigrationError, match="事务故障"):
        upsert_pns(database, snapshot, "test-snapshot", actor)
    with database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 0
        assert session.scalar(select(func.count()).select_from(SKU)) == 0
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 0
