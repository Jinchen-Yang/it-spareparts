"""预留恢复只处理原字节和原身份；中断、人工修改、并发都不能自动发图库。"""

import io
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from PIL import Image as PillowImage
from research_test_helpers import request_research
from sqlalchemy import select

from app.agents.jobs import claim_research
from app.ai_image_recovery_models import AiImageRecovery
from app.models import PN, AgentJob, AgentRun, AuditLog, Image, now_utc
from app.services import ai_image_recovery as recovery
from app.services.cloud_images import FakeCloudImages
from app.services.cloud_service import CloudPaused
from app.services.registration import reserve_remote_image
from app.services.storage import MemoryStorage, StorageUnavailable

SOURCE = "https://vendor.example/parts/RECOVERY-PN"
PHOTO = "https://vendor.example/parts/RECOVERY-PN/photo.png"


def picture(color="red"):
    buffer = io.BytesIO()
    PillowImage.new("RGB", (50, 50), color).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def seed(login_client, postgres_database):
    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "RECOVERY-PN"}).json()["id"])
    request_research(client, pn_id)
    sessions = postgres_database.sessions
    with sessions.begin() as session:
        claim = claim_research(session, 0.7)
    storage = MemoryStorage()
    cloud = FakeCloudImages(storage)
    source = f"uploads/ai/{claim.run_id}/{uuid4().hex}"
    storage.put_if_absent(source, picture(), "image/png")
    info = cloud.inspect(source, "image/png")
    with sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update())
        image, _ = reserve_remote_image(
            session, pn, info, actor_id=None, source="crawl", source_url=SOURCE
        )
        run = session.get(AgentRun, claim.run_id)
        run.status = "failed"
        run.result = {"text_committed": True, "fields": ["summary"]}
        run.steps = [
            {
                "node": "import_image",
                "input": {"url": PHOTO, "source_url": SOURCE},
                "output": {"staging_key": source, "status": "requested"},
            },
            {
                "node": "visual_check",
                "input": {"key": source, "pn": pn.pn_display},
                "output": {
                    "observed_pn": pn.pn_display,
                    "identity_conflict": False,
                    "matches_product": True,
                    "confidence": 0.99,
                },
            },
            {
                "node": "reserve_image",
                "input": {"url": PHOTO},
                "output": {
                    "image_id": str(image.id),
                    "staging_key": source,
                    "target_key": image.oss_key,
                    "source_etag": info.source_etag,
                    "sha256": info.sha256,
                },
            },
        ]
        job = session.get(AgentJob, claim.id)
        job.status, job.locked_until, job.lease_token = "failed", None, None
        image_id, target = image.id, image.oss_key
    return SimpleNamespace(
        sessions=sessions,
        storage=storage,
        cloud=cloud,
        source=source,
        target=target,
        info=info,
        image_id=image_id,
        pn_id=pn_id,
        run_id=claim.run_id,
        job_id=claim.id,
    )


def run(seed, cloud=None):
    return recovery.recover_one(seed.sessions, cloud or seed.cloud, seed.storage)


def row(seed):
    with seed.sessions() as session:
        return session.get(AiImageRecovery, seed.image_id)


def due(seed):
    with seed.sessions.begin() as session:
        session.get(AiImageRecovery, seed.image_id).available_at = now_utc() - timedelta(seconds=1)


def copied(seed):
    seed.cloud.copy(
        seed.source,
        seed.target,
        seed.info.source_etag,
        sha256=seed.info.sha256,
        content_type=seed.info.content_type,
        expected_bytes=seed.info.bytes,
    )


@pytest.mark.parametrize(
    "copied_before,source_missing", [(False, False), (True, False), (True, True)]
)
def test_original_reservation_recovers_only_candidate_once(seed, copied_before, source_missing):
    if copied_before:
        copied(seed)
    if source_missing:
        seed.storage.delete_staging(seed.source)
    assert run(seed) and not run(seed)
    with seed.sessions() as session:
        image = session.get(Image, seed.image_id)
        pn = session.get(PN, seed.pn_id)
        assert image.status == "candidate" and image.source_url == SOURCE
        assert image.sha256 == seed.info.sha256 and image.oss_key == seed.target
        assert not pn.has_image and pn.gallery_revision == 1
        assert [sku.qty_on_hand for sku in pn.skus] == [0, 0]
        assert (
            session.scalar(select(AgentJob).where(AgentJob.image_id == image.id)).kind
            == "thumbnail"
        )
        assert (
            len(session.scalars(select(AuditLog).where(AuditLog.entity_id == image.id)).all()) == 1
        )
        result = session.get(AgentRun, seed.run_id).result
        assert result["text_committed"] and result["fields"] == ["summary"]
        assert result["image_recoveries"][0]["status"] == "recovered"
    assert row(seed).attempts == 1 and row(seed).status == "recovered"
    assert seed.storage.objects[seed.target] == picture()


def test_live_research_is_never_taken_over(seed):
    with seed.sessions.begin() as session:
        job = session.get(AgentJob, seed.job_id)
        job.status, job.locked_until = "running", now_utc() + timedelta(minutes=5)
    assert not run(seed) and row(seed) is None
    assert seed.target not in seed.storage.objects


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("source_url", "https://other.example/wrong", "source_url_mismatch"),
        ("oss_key", "img/wrong/key.png", "reservation_mismatch"),
        ("sha256", "b" * 64, "reservation_mismatch"),
    ],
)
def test_evidence_cannot_be_borrowed_from_another_source_or_object(seed, field, value, code):
    with seed.sessions.begin() as session:
        setattr(session.get(Image, seed.image_id), field, value)
    assert run(seed)
    assert row(seed).status == "failed" and row(seed).error_code == code
    assert seed.target not in seed.storage.objects


def test_no_visual_evidence_is_explicit_failure(seed):
    with seed.sessions.begin() as session:
        agent_run = session.get(AgentRun, seed.run_id)
        agent_run.steps = [entry for entry in agent_run.steps if entry["node"] != "visual_check"]
    assert run(seed) and row(seed).error_code == "missing_visual_evidence"


def test_recorded_visual_failure_still_allows_only_candidate(seed):
    with seed.sessions.begin() as session:
        agent_run = session.get(AgentRun, seed.run_id)
        steps = list(agent_run.steps)
        steps[1] = {
            "node": "visual_check",
            "input": {"key": seed.source},
            "error": "模型复核未完成",
        }
        agent_run.steps = steps
    assert run(seed) and row(seed).status == "recovered"
    with seed.sessions() as session:
        assert session.get(Image, seed.image_id).status == "candidate"


def test_source_changed_etag_is_not_copied(seed):
    seed.storage.objects[seed.source] = picture("blue")
    assert run(seed)
    assert row(seed).error_code == "object_metadata_mismatch"
    assert seed.target not in seed.storage.objects


def test_target_metadata_cannot_replace_full_decode_and_sha(seed):
    copied(seed)
    seed.storage.objects[seed.target] = bytes([1]) * seed.info.bytes
    assert run(seed)
    assert row(seed).status == "failed"
    with seed.sessions() as session:
        assert session.get(Image, seed.image_id).status == "processing"


def test_missing_original_is_visible_failure_not_silent_processing(seed):
    seed.storage.delete_staging(seed.source)
    assert run(seed) and row(seed).error_code == "original_bytes_missing"
    assert not run(seed)


@pytest.mark.parametrize(
    "change", ["deleted", "gallery", "candidate", "source", "pn_edit", "merged"]
)
def test_concurrent_human_changes_are_preserved_and_cloud_io_holds_no_db_locks(seed, change):
    class ChangingCloud:
        def inspect(self, *args, **kwargs):
            # NOWAIT也证明云调用期间没有锁着PN/Image/恢复行。
            with seed.sessions.begin() as session:
                pn = session.scalar(
                    select(PN).where(PN.id == seed.pn_id).with_for_update(nowait=True)
                )
                image = session.scalar(
                    select(Image).where(Image.id == seed.image_id).with_for_update(nowait=True)
                )
                session.scalar(
                    select(AiImageRecovery)
                    .where(AiImageRecovery.image_id == seed.image_id)
                    .with_for_update(nowait=True)
                )
                if change in {"deleted", "gallery", "candidate"}:
                    image.status = change
                elif change == "source":
                    image.source_url = "https://staff.example/edited"
                elif change == "merged":
                    pn.catalog_active = False
                else:
                    pn.ai_revision += 1
            return seed.cloud.inspect(*args, **kwargs)

    assert run(seed, ChangingCloud()) and row(seed).status == "skipped"
    assert seed.target not in seed.storage.objects
    with seed.sessions() as session:
        image = session.get(Image, seed.image_id)
        if change in {"deleted", "gallery", "candidate"}:
            assert image.status == change
        assert not session.scalars(
            select(AuditLog).where(AuditLog.entity_id == seed.image_id)
        ).all()


def test_cloud_pause_preserves_attempt_and_resume_uses_same_bytes(seed):
    class Paused:
        def inspect(self, *args, **kwargs):
            raise CloudPaused("debt")

    assert run(seed, Paused())
    assert row(seed).status == "waiting_cloud" and row(seed).attempts == 0
    due(seed)
    assert run(seed) and row(seed).status == "recovered" and row(seed).attempts == 1


def test_transient_failure_has_bounded_retries_and_sanitized_error(seed):
    class Failing:
        def inspect(self, *args, **kwargs):
            raise StorageUnavailable("private-secret signed-url must not persist")

    for attempt in range(1, 4):
        assert run(seed, Failing())
        assert row(seed).attempts == attempt
        assert row(seed).error_code == "cloud_operation_failed"
        assert row(seed).status == ("pending" if attempt < 3 else "failed")
        assert not run(seed, Failing())
        due(seed)
    assert not run(seed)


def test_expired_owner_cannot_publish_after_another_worker_completes(seed):
    class Superseded:
        def inspect(self, *args, **kwargs):
            with seed.sessions.begin() as session:
                session.get(AiImageRecovery, seed.image_id).locked_until = now_utc() - timedelta(
                    seconds=1
                )
            assert run(seed)
            return seed.cloud.inspect(*args, **kwargs)

    assert run(seed, Superseded())
    assert row(seed).status == "recovered" and row(seed).attempts == 2
    with seed.sessions() as session:
        assert (
            len(session.scalars(select(AuditLog).where(AuditLog.entity_id == seed.image_id)).all())
            == 1
        )
        assert session.get(Image, seed.image_id).status == "candidate"


def test_new_research_claim_is_blocked_only_while_recovery_holds_lease(seed):
    class ObservingCloud:
        def inspect(self, *args, **kwargs):
            with seed.sessions.begin() as session:
                job = session.get(AgentJob, seed.job_id)
                job.status, job.available_at = "queued", now_utc()
            with seed.sessions.begin() as session:
                assert claim_research(session, 0.7) is None
            return seed.cloud.inspect(*args, **kwargs)

        def copy(self, *args, **kwargs):
            return seed.cloud.copy(*args, **kwargs)

    assert run(seed, ObservingCloud()) and row(seed).status == "recovered"
    with seed.sessions.begin() as session:
        assert claim_research(session, 0.7) is not None


def test_an_existing_recovery_is_closed_when_human_already_changed_image(seed):
    claim = recovery._claim(seed.sessions)
    assert isinstance(claim, recovery.Claim)
    with seed.sessions.begin() as session:
        session.get(Image, seed.image_id).status = "deleted"
        session.get(AiImageRecovery, seed.image_id).locked_until = now_utc() - timedelta(seconds=1)
    assert run(seed) and row(seed).status == "skipped"
    assert row(seed).error_code == "image_no_longer_pending"
    assert not run(seed) and seed.target not in seed.storage.objects


def test_modified_original_evidence_during_cloud_call_stops_publication(seed):
    class ChangedEvidence:
        def inspect(self, *args, **kwargs):
            with seed.sessions.begin() as session:
                agent_run = session.get(AgentRun, seed.run_id)
                steps = list(agent_run.steps)
                steps[0] = {
                    **steps[0],
                    "input": {"url": PHOTO, "source_url": "https://changed.example"},
                }
                agent_run.steps = steps
            return seed.cloud.inspect(*args, **kwargs)

    assert run(seed, ChangedEvidence()) and row(seed).status == "failed"
    assert row(seed).error_code == "source_url_mismatch"
    assert seed.target not in seed.storage.objects


def test_known_watermark_stays_flagged_in_candidate(seed):
    with seed.sessions.begin() as session:
        agent_run = session.get(AgentRun, seed.run_id)
        steps = list(agent_run.steps)
        steps[1] = {**steps[1], "output": {"has_foreign_watermark": True}}
        agent_run.steps = steps
    assert run(seed)
    with seed.sessions() as session:
        image = session.get(Image, seed.image_id)
        assert image.status == "candidate" and image.has_foreign_watermark


def test_interrupted_cleaned_derivative_requires_same_run_original_chain(seed):
    with seed.sessions.begin() as session:
        original = session.get(Image, seed.image_id)
        original.status = "candidate"
    clean_key = f"uploads/ai/{seed.run_id}/{uuid4().hex}"
    seed.storage.put_if_absent(clean_key, picture("blue"), "image/png")
    info = seed.cloud.inspect(clean_key, "image/png")
    with seed.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == seed.pn_id).with_for_update())
        image, _ = reserve_remote_image(
            session, pn, info, actor_id=None, source="crawl", source_url=SOURCE
        )
        agent_run = session.get(AgentRun, seed.run_id)
        agent_run.steps = [
            *agent_run.steps,
            {
                "node": "clean_images",
                "input": {"original_image_id": str(seed.image_id)},
                "output": {"target_key": clean_key},
            },
            {
                "node": "visual_check",
                "input": {"key": clean_key},
                "output": {"has_foreign_watermark": False},
            },
            {
                "node": "reserve_image",
                "input": {"url": PHOTO},
                "output": {
                    "image_id": str(image.id),
                    "staging_key": clean_key,
                    "target_key": image.oss_key,
                    "source_etag": info.source_etag,
                    "sha256": info.sha256,
                },
            },
        ]
        derivative_id, target = image.id, image.oss_key
    assert run(seed)
    with seed.sessions() as session:
        assert session.get(Image, seed.image_id).status == "candidate"
        assert session.get(Image, derivative_id).status == "candidate"
        assert session.get(AiImageRecovery, derivative_id).status == "recovered"
        assert not session.get(PN, seed.pn_id).has_image
    assert seed.storage.objects[target] == picture("blue")


def test_real_graph_list_outputs_do_not_hide_the_image_evidence(seed):
    with seed.sessions.begin() as session:
        agent_run = session.get(AgentRun, seed.run_id)
        agent_run.steps = [
            {"node": "discover_images", "input": {}, "output": [{"source_url": SOURCE}]},
            {"node": "summarize", "input": {}, "output": [{"key": "summary"}]},
            {"node": "find_images", "input": {}, "output": [{"url": PHOTO}]},
            *agent_run.steps,
        ]
    assert run(seed) and row(seed).status == "recovered"


def test_malformed_reservation_input_fails_safely(seed):
    with seed.sessions.begin() as session:
        agent_run = session.get(AgentRun, seed.run_id)
        steps = list(agent_run.steps)
        steps[-1] = {**steps[-1], "input": ["wrong-shape"]}
        agent_run.steps = steps
    assert run(seed) and row(seed).error_code == "invalid_reservation_evidence"
