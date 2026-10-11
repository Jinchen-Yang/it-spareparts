"""真实 PostgreSQL 验证租约、并发领取、重试和完整缩略图任务。"""

import hashlib
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.models import PN, AgentJob, Image, now_utc
from app.services.cloud_images import FakeCloudImages
from app.services.queue import (
    claim_job,
    complete_job,
    enqueue_thumbnail,
    fail_job,
    renew_lease,
)
from app.services.storage import MemoryStorage, StorageUnavailable
from app.worker import run_once as cloud_run_once


def run_once(sessions, storage):
    return cloud_run_once(sessions, storage, FakeCloudImages(storage))


pytestmark = pytest.mark.postgres


@pytest.fixture
def make_job(postgres_database, users):
    def create(*, pn_id=None, status="gallery", color="red"):
        output = BytesIO()
        PillowImage.new("RGB", (1000, 500), color).save(output, format="PNG")
        data = output.getvalue()
        sha256 = hashlib.sha256(data).hexdigest()
        with postgres_database.sessions.begin() as session:
            if pn_id is None:
                pn = PN(pn_norm=str(uuid4()), pn_display="队列测试", created_by=users["staff"].id)
                session.add(pn)
                session.flush()
                pn_id = pn.id
            pn = session.get(PN, pn_id)
            file_no = pn.next_image_no
            pn.next_image_no += 1
            image = Image(
                file_no=file_no,
                filename=f"PN_{file_no}.png",
                pn_id=pn_id,
                oss_key=f"img/{pn_id}/{sha256}.png",
                width=1000,
                height=500,
                bytes=len(data),
                content_type="image/png",
                sha256=sha256,
                source="upload",
                status=status,
                sort_order=0,
                uploaded_by=users["staff"].id,
            )
            session.add(image)
            session.flush()
            job = enqueue_thumbnail(session, image)
            session.flush()
            return SimpleNamespace(
                image_id=image.id,
                job_id=job.id,
                pn_id=pn_id,
                key=image.oss_key,
                sha256=sha256,
                data=data,
            )

    return create


def test_enqueue_is_atomic_and_idempotent(postgres_database, make_job):
    sample = make_job()
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, sample.image_id)
        first = enqueue_thumbnail(session, image)
        second = enqueue_thumbnail(session, image)
        assert first.id == second.id == sample.job_id
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 1


def test_explicit_restore_requeues_failed_thumbnail_as_pending(postgres_database, make_job):
    sample = make_job()
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, sample.image_id)
        image.status = "deleted"
        image.thumbnail_status = "failed"
        job = session.get(AgentJob, sample.job_id)
        job.status = "failed"
        job.attempts = 3
        job.error = "前次生成失败"
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, sample.image_id)
        image.status = "gallery"
        job = enqueue_thumbnail(session, image)
        assert job.id == sample.job_id
        assert job.status == "queued" and job.attempts == 0 and job.error is None
        assert image.thumbnail_status == "pending"


def test_two_open_transactions_skip_locked_pn_and_jobs(postgres_database, make_job):
    first = make_job()
    second = make_job()
    now = now_utc() + timedelta(seconds=1)
    with postgres_database.sessions.begin() as session_one:
        claim_one = claim_job(session_one, now=now)
        with postgres_database.sessions.begin() as session_two:
            claim_two = claim_job(session_two, now=now)
            assert claim_one is not None and claim_two is not None
            assert {claim_one.id, claim_two.id} == {first.job_id, second.job_id}
            assert claim_one.lease_token != claim_two.lease_token
    with postgres_database.sessions.begin() as session:
        assert claim_job(session, now=now) is None


def test_same_pn_is_skipped_while_gallery_lock_is_held(postgres_database, make_job):
    sample = make_job()
    make_job(pn_id=sample.pn_id, color="blue")
    with postgres_database.sessions.begin() as owner:
        owner.scalar(select(PN).where(PN.id == sample.pn_id).with_for_update())
        with postgres_database.sessions.begin() as claimant:
            assert claim_job(claimant) is None
    with postgres_database.sessions.begin() as session:
        assert claim_job(session) is not None


def test_old_worker_cannot_finish_after_lease_reclaim(postgres_database, make_job):
    sample = make_job()
    now = now_utc()
    with postgres_database.sessions.begin() as session:
        old = claim_job(session, now=now, lease_seconds=5)
    with postgres_database.sessions.begin() as session:
        new = claim_job(session, now=now + timedelta(seconds=6), lease_seconds=10)
    assert new.id == old.id
    assert new.attempts == 2
    assert new.lease_token != old.lease_token
    with postgres_database.sessions.begin() as session:
        assert not complete_job(session, old, "old.webp", now=now + timedelta(seconds=7))
        assert not fail_job(session, old, "旧进程错误", now=now + timedelta(seconds=7))
        assert not renew_lease(session, old, now=now + timedelta(seconds=7))
        assert complete_job(session, new, "new.webp", now=now + timedelta(seconds=7))
    with postgres_database.sessions() as session:
        assert session.get(Image, sample.image_id).thumb_key == "new.webp"
        assert session.get(AgentJob, sample.job_id).status == "done"


def test_expired_owner_cannot_finish_without_reclaim(postgres_database, make_job):
    make_job()
    now = now_utc()
    with postgres_database.sessions.begin() as session:
        claim = claim_job(session, now=now, lease_seconds=1)
    with postgres_database.sessions.begin() as session:
        assert not complete_job(session, claim, "late.webp", now=now + timedelta(seconds=1))
        assert not renew_lease(session, claim, now=now + timedelta(seconds=1))


def test_third_crash_becomes_failed_after_lease_expires(postgres_database, make_job):
    sample = make_job()
    now = now_utc()
    for attempt in range(1, 4):
        with postgres_database.sessions.begin() as session:
            claim = claim_job(session, now=now, lease_seconds=1)
            assert claim.attempts == attempt
        now += timedelta(seconds=2)
    with postgres_database.sessions.begin() as session:
        assert claim_job(session, now=now) is None
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "failed"
        assert job.attempts == 3
        assert job.lease_token is None and job.locked_until is None
        assert session.get(Image, sample.image_id).thumbnail_status == "failed"


def test_failures_back_off_and_stop_after_three_attempts(postgres_database, make_job):
    sample = make_job()
    now = now_utc()
    for attempt in range(1, 4):
        with postgres_database.sessions.begin() as session:
            claim = claim_job(session, now=now)
            assert claim.attempts == attempt
            assert fail_job(session, claim, "临时存储故障", now=now)
        if attempt < 3:
            delay = 5 * 2 ** (attempt - 1)
            with postgres_database.sessions.begin() as session:
                assert claim_job(session, now=now + timedelta(seconds=delay - 1)) is None
            now += timedelta(seconds=delay)
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "failed" and job.error == "临时存储故障"
        assert session.get(Image, sample.image_id).thumbnail_status == "failed"


def test_queue_ignores_other_job_kinds(postgres_database, make_job):
    sample = make_job()
    with postgres_database.sessions.begin() as session:
        session.get(AgentJob, sample.job_id).kind = "find_images"
    with postgres_database.sessions.begin() as session:
        assert claim_job(session) is None
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, sample.job_id).attempts == 0


def test_renewed_lease_delays_reclaim(postgres_database, make_job):
    make_job()
    now = now_utc()
    with postgres_database.sessions.begin() as session:
        claim = claim_job(session, now=now, lease_seconds=5)
    with postgres_database.sessions.begin() as session:
        assert renew_lease(session, claim, now=now + timedelta(seconds=4), lease_seconds=20)
    with postgres_database.sessions.begin() as session:
        assert claim_job(session, now=now + timedelta(seconds=6)) is None


def test_deleted_image_is_skipped_without_storage_access(postgres_database, make_job):
    sample = make_job(status="deleted")
    assert not run_once(postgres_database.sessions, MemoryStorage())
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, sample.job_id).status == "done"
        assert session.get(Image, sample.image_id).status == "deleted"


def test_deletion_during_processing_does_not_revive_image(postgres_database, make_job):
    sample = make_job()
    with postgres_database.sessions.begin() as session:
        claim = claim_job(session)
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, sample.image_id)
        image.status = "deleted"
    with postgres_database.sessions.begin() as session:
        assert complete_job(session, claim, "never-published.webp")
    with postgres_database.sessions() as session:
        image = session.get(Image, sample.image_id)
        assert image.status == "deleted" and image.thumb_key is None
        assert session.get(AgentJob, sample.job_id).status == "done"


def test_restore_between_deleted_read_and_completion_requeues_without_losing_attempt(
    postgres_database, make_job
):
    sample = make_job()
    sessions = postgres_database.sessions
    with sessions.begin() as session:
        # 已有两次真实失败，第三次领取后因删除跳过不能耗尽最终重试机会。
        session.get(AgentJob, sample.job_id).attempts = 2

    class RestoreBetweenTransactions:
        def __init__(self):
            self.deleted_after_claim = False
            self.restored_before_completion = False

        def __call__(self):
            return sessions()

        @contextmanager
        def begin(self):
            if self.deleted_after_claim and not self.restored_before_completion:
                # worker 已无锁读到 deleted；完成事务拿 PN 锁以前恢复。
                with sessions.begin() as restore:
                    restore.scalar(select(PN).where(PN.id == sample.pn_id).with_for_update())
                    image = restore.get(Image, sample.image_id)
                    image.status = "gallery"
                    enqueue_thumbnail(restore, image)
                    assert restore.get(AgentJob, sample.job_id).status == "running"
                self.restored_before_completion = True
            with sessions.begin() as session:
                yield session
            if not self.deleted_after_claim:
                # 根据已领取状态定位竞态，前置队列检查增加事务也不改变测试含义。
                with sessions.begin() as deletion:
                    if deletion.get(AgentJob, sample.job_id).status == "running":
                        deletion.get(Image, sample.image_id).status = "deleted"
                        self.deleted_after_claim = True

    storage = MemoryStorage()
    storage.put_if_absent(sample.key, sample.data, "image/png")
    assert run_once(RestoreBetweenTransactions(), storage)
    with sessions() as session:
        image = session.get(Image, sample.image_id)
        job = session.get(AgentJob, sample.job_id)
        assert image.status == "gallery" and image.thumbnail_status == "pending"
        assert job.status == "queued" and job.attempts == 2
        assert job.lease_token is None and job.locked_until is None
    assert run_once(sessions, storage)
    with sessions() as session:
        assert session.get(Image, sample.image_id).thumbnail_status == "ready"
        assert session.get(AgentJob, sample.job_id).status == "done"


def test_worker_generates_actual_webp_without_altering_original(postgres_database, make_job):
    sample = make_job()
    storage = MemoryStorage()
    storage.put_if_absent(sample.key, sample.data, "image/png")
    assert run_once(postgres_database.sessions, storage)
    assert not run_once(postgres_database.sessions, storage)
    with postgres_database.sessions() as session:
        image = session.get(Image, sample.image_id)
        assert image.thumbnail_status == "ready"
        assert image.thumb_key == f"thumb/{sample.pn_id}/{sample.sha256}.webp"
        with PillowImage.open(BytesIO(storage.objects[image.thumb_key])) as thumbnail:
            assert thumbnail.format == "WEBP"
            assert thumbnail.size == (600, 300)
        assert storage.content_types[image.thumb_key] == "image/webp"
    assert storage.objects[sample.key] == sample.data


def test_worker_rejects_changed_canonical_bytes(postgres_database, make_job):
    sample = make_job()
    storage = MemoryStorage()
    changed = BytesIO()
    PillowImage.new("RGB", (1000, 500), "blue").save(changed, format="PNG")
    storage.put_if_absent(sample.key, changed.getvalue(), "image/png")
    assert run_once(postgres_database.sessions, storage)
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "queued"
        assert "登记" in job.error and "不一致" in job.error
        assert session.get(Image, sample.image_id).thumb_key is None


def test_retry_reuses_thumbnail_written_before_database_commit(postgres_database, make_job):
    sample = make_job()
    storage = MemoryStorage()
    storage.put_if_absent(sample.key, sample.data, "image/png")
    thumb_key = f"thumb/{sample.pn_id}/{sample.sha256}.webp"
    from app.services.image_processing import generate_thumbnail

    thumbnail = generate_thumbnail(sample.data)
    storage.put_if_absent(thumb_key, thumbnail, "image/webp")
    assert run_once(postgres_database.sessions, storage)
    assert storage.objects[thumb_key] == thumbnail
    with postgres_database.sessions() as session:
        assert session.get(Image, sample.image_id).thumbnail_status == "ready"


def test_worker_storage_failure_is_retryable(postgres_database, make_job):
    sample = make_job()

    class BrokenStorage(MemoryStorage):
        def read_limited(self, key, max_bytes, **kwargs):
            raise StorageUnavailable("暂时无法读取图片存储，请稍后重试")

    assert run_once(postgres_database.sessions, BrokenStorage())
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "queued" and job.attempts == 1
        assert job.available_at > job.started_at


def test_gallery_edit_does_not_wait_for_worker_network(postgres_database, make_job):
    sample = make_job()

    class EditingStorage(MemoryStorage):
        def read_limited(self, key, max_bytes, **kwargs):
            with postgres_database.sessions.begin() as editor:
                # NOWAIT 会在 worker 错误地持有 PN 事务时直接失败。
                pn = editor.scalar(
                    select(PN).where(PN.id == sample.pn_id).with_for_update(nowait=True)
                )
                pn.gallery_revision += 1
            return super().read_limited(key, max_bytes, **kwargs)

    storage = EditingStorage()
    storage.put_if_absent(sample.key, sample.data, "image/png")
    assert run_once(postgres_database.sessions, storage)
    with postgres_database.sessions() as session:
        assert session.get(PN, sample.pn_id).gallery_revision == 1
        assert session.get(AgentJob, sample.job_id).status == "done"
