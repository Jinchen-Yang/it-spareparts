"""本机只编排云 ZIP：固定快照、分包重试、租约与截止时间使用离线替身验证。"""

from dataclasses import dataclass
from datetime import timedelta
from threading import Event, Lock, current_thread, get_ident
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.config import Settings
from app.models import PN, AgentJob, BundleRequest, now_utc
from app.services import bundles as bundle_service
from app.services.bundles import BundleFailure, split_parts
from app.services.cloud_images import CloudBundleArchive
from app.services.queue import claim_job, complete_bundle
from app.services.storage import ObjectConflict, StorageUnavailable
from app.worker import run_once

pytestmark = pytest.mark.postgres


class ControlOnlyStorage:
    def __getattr__(self, name):
        raise AssertionError(f"应用打包不能读写或下载对象：{name}")


class RecordedCloud:
    def __init__(self):
        self.calls = []
        self.writes = set()
        self.failed = False
        self.fail_part = None

    def bundle(self, bundle_id, part_number, files, *, watermark_text, timeout_seconds):
        self.calls.append((bundle_id, part_number, files, watermark_text, timeout_seconds))
        if part_number == self.fail_part and not self.failed:
            self.failed = True
            raise StorageUnavailable("离线模拟暂时失败")
        self.writes.add((bundle_id, part_number))
        return CloudBundleArchive(
            key=f"bundle/{bundle_id}/part-{part_number:03d}.zip",
            size_bytes=100 + len(files),
            sha256="f" * 64,
            filename="云端.zip",
        )


@dataclass
class Queued:
    bundle_id: object
    job_id: object
    pn_id: object


@pytest.fixture
def queued(postgres_database, users):
    def make(count=1, *, watermark=False):
        with postgres_database.sessions.begin() as session:
            pn = PN(pn_norm=str(uuid4()), pn_display="中文备件/PN", created_by=users["admin"].id)
            session.add(pn)
            session.flush()
            job = AgentJob(kind="bundle", pn_id=pn.id)
            session.add(job)
            session.flush()
            images = [
                dict(
                    image_id=str(uuid4()),
                    oss_key=f"img/{pn.id}/PN_{number}.png",
                    sha256=f"{number:064x}",
                    bytes=100,
                    content_type="image/png",
                    filename=f"中文备件_PN_{number}.png",
                    position=number,
                )
                for number in range(1, count + 1)
            ]
            bundle = BundleRequest(
                job_id=job.id,
                user_id=users["admin"].id,
                pn_id=pn.id,
                pn_display=pn.pn_display,
                grade="good",
                gallery_revision=2,
                watermark=watermark,
                watermark_text="公司水印" if watermark else "",
                fingerprint="a" * 64,
                image_count=count,
                total_bytes=count * 100,
                images=images,
            )
            session.add(bundle)
            session.flush()
            return Queued(bundle.id, job.id, pn.id)

    return make


def run(database, cloud, **kwargs):
    return run_once(database.sessions, ControlOnlyStorage(), cloud, **kwargs)


def test_partition_preserves_order_and_exact_boundaries():
    images = [{"bytes": 100, "id": index} for index in range(201)]
    assert [len(part) for part in split_parts(images)] == [100, 100, 1]
    assert [image for part in split_parts(images) for image in part] == images
    sizes = [20 * 1024**2] * 6 + [8 * 1024**2, 1]
    assert [len(part) for part in split_parts([{"bytes": size} for size in sizes])] == [7, 1]
    for invalid in [[], [{"bytes": 0}], [{"bytes": 20 * 1024**2 + 1}], [{"bytes": 1}] * 1001]:
        with pytest.raises(BundleFailure, match="bundle_limit"):
            split_parts(invalid)


def test_worker_only_sends_metadata_and_preserves_snapshot(postgres_database, queued):
    sample = queued(watermark=True)
    cloud = RecordedCloud()
    assert run(postgres_database, cloud)
    assert len(cloud.calls) == 1
    bundle_id, _, files, text, timeout = cloud.calls[0]
    assert bundle_id == str(sample.bundle_id)
    assert files[0].filename == "中文备件_PN_1.png"
    assert text == "公司水印" and 0 < timeout <= 300
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        bundle = session.get(BundleRequest, sample.bundle_id)
        assert job.status == "done" and job.lease_token is None
        assert bundle.archives[0]["filename"] == "中文备件_PN_1.zip"
        assert bundle.expires_at == bundle.created_at + timedelta(days=1)
        assert bundle.images[0]["filename"] == files[0].filename
    assert not run(postgres_database, cloud)


def test_part_failure_retries_fixed_cloud_keys_without_partial_publication(
    postgres_database, queued
):
    sample = queued(101)
    cloud = RecordedCloud()
    cloud.fail_part = 2
    assert run(postgres_database, cloud)
    with postgres_database.sessions.begin() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "queued" and job.attempts == 1
        assert session.get(BundleRequest, sample.bundle_id).archives == []
        job.available_at = now_utc()
    assert run(postgres_database, cloud)
    assert [(call[0], call[1]) for call in cloud.calls] == [
        (str(sample.bundle_id), number) for number in [1, 2, 1, 2]
    ]
    assert len(cloud.writes) == 2
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, sample.job_id).status == "done"
        assert len(session.get(BundleRequest, sample.bundle_id).archives) == 2


def test_source_mismatch_is_terminal_and_does_not_publish(postgres_database, queued):
    sample = queued()

    class ChangedCloud:
        def bundle(self, *args, **kwargs):
            raise ObjectConflict("模拟原图被篡改")

    assert run(postgres_database, ChangedCloud())
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "failed" and job.error == "bundle_source_mismatch"
        assert session.get(BundleRequest, sample.bundle_id).archives == []


def test_stolen_claim_cannot_publish_old_worker_result(postgres_database, queued):
    sample = queued()
    new_token = uuid4()

    class StolenCloud(RecordedCloud):
        def bundle(self, *args, **kwargs):
            with postgres_database.sessions.begin() as session:
                job = session.get(AgentJob, sample.job_id)
                job.lease_token = new_token
                job.attempts += 1
            return super().bundle(*args, **kwargs)

    assert run(postgres_database, StolenCloud())
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "running" and job.lease_token == new_token
        assert session.get(BundleRequest, sample.bundle_id).archives == []


def test_slow_cloud_call_renews_lease_without_holding_callers_db_connection(
    postgres_database,
    queued,
    monkeypatch,
):
    sample = queued()
    heartbeat = Event()
    renew = bundle_service.renew_lease

    def observed_renew(*args, **kwargs):
        result = renew(*args, **kwargs)
        if current_thread().name == "bundle-lease":
            heartbeat.set()
        return result

    monkeypatch.setattr(bundle_service, "HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(bundle_service, "renew_lease", observed_renew)

    owners, owners_lock = {}, Lock()

    def checked_out(connection, record, proxy):
        with owners_lock:
            owners[id(record)] = get_ident()

    def checked_in(connection, record):
        with owners_lock:
            owners.pop(id(record), None)

    event.listen(postgres_database.engine, "checkout", checked_out)
    event.listen(postgres_database.engine, "checkin", checked_in)

    class SlowCloud(RecordedCloud):
        def bundle(self, *args, **kwargs):
            # 续租线程可以使用自己的短事务，发起云请求的线程不得持有数据库连接。
            with owners_lock:
                assert get_ident() not in owners.values()
            assert heartbeat.wait(2), "云端执行期间必须持续续租"
            return super().bundle(*args, **kwargs)

    try:
        assert run(postgres_database, SlowCloud())
        with postgres_database.sessions() as session:
            assert session.get(AgentJob, sample.job_id).status == "done"
    finally:
        event.remove(postgres_database.engine, "checkout", checked_out)
        event.remove(postgres_database.engine, "checkin", checked_in)


def test_remaining_job_budget_is_passed_to_cloud(postgres_database, queued, monkeypatch):
    queued()
    clock = iter([0, 20, 21])
    monkeypatch.setattr(bundle_service, "monotonic", lambda: next(clock))
    cloud = RecordedCloud()
    assert run(postgres_database, cloud, settings=Settings(bundle_job_timeout_seconds=60))
    assert cloud.calls[0][-1] == 40


def test_total_deadline_prevents_publication_even_if_cloud_returns_late(
    postgres_database, queued, monkeypatch
):
    sample = queued()
    clock = iter([0, 0, 61])
    monkeypatch.setattr(bundle_service, "monotonic", lambda: next(clock))
    assert run(postgres_database, RecordedCloud(), settings=Settings(bundle_job_timeout_seconds=60))
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, sample.job_id).error == "bundle_timeout"
        assert session.get(BundleRequest, sample.bundle_id).archives == []


def test_expired_request_and_expired_lease_never_publish(postgres_database, queued):
    sample = queued()
    with postgres_database.sessions.begin() as session:
        session.get(BundleRequest, sample.bundle_id).created_at = now_utc() - timedelta(days=2)
    cloud = RecordedCloud()
    assert run(postgres_database, cloud)
    assert cloud.calls == []
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, sample.job_id).status == "failed"
        assert session.get(AgentJob, sample.job_id).error == "bundle_expired"
    sample = queued()
    with postgres_database.sessions.begin() as session:
        claim = claim_job(session)
    with postgres_database.sessions.begin() as session:
        session.get(AgentJob, claim.id).locked_until = now_utc() - timedelta(seconds=1)
    with postgres_database.sessions.begin() as session:
        assert not complete_bundle(session, claim, sample.bundle_id, [{"fake": True}])
    with postgres_database.sessions() as session:
        assert session.get(BundleRequest, sample.bundle_id).archives == []


def test_retry_does_not_reset_persisted_job_deadline(postgres_database, queued):
    sample = queued()
    cloud = RecordedCloud()
    cloud.fail_part = 1
    assert run(postgres_database, cloud)
    with postgres_database.sessions.begin() as session:
        bundle = session.get(BundleRequest, sample.bundle_id)
        assert bundle.deadline_at is not None
        bundle.deadline_at = now_utc() - timedelta(seconds=1)
        session.get(AgentJob, sample.job_id).available_at = now_utc()
    assert run(postgres_database, cloud)
    assert len(cloud.calls) == 1
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, sample.job_id)
        assert job.status == "failed" and job.error == "bundle_timeout"
        assert session.get(BundleRequest, sample.bundle_id).archives == []


def test_cloud_pause_keeps_bundle_snapshot_and_refunds_attempt(postgres_database, queued):
    from app.services.cloud_service import CloudPaused

    item = queued()
    cloud = RecordedCloud()
    original = cloud.bundle

    def paused(*args, **kwargs):
        raise CloudPaused("debt")

    cloud.bundle = paused
    assert run(postgres_database, cloud)
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, item.job_id)
        bundle = session.get(BundleRequest, item.bundle_id)
        assert job.status == "queued" and job.attempts == 0 and job.lease_token is None
        assert bundle.deadline_at is None
        snapshot = bundle.images
    cloud.bundle = original
    assert run(postgres_database, cloud)
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, item.job_id)
        bundle = session.get(BundleRequest, item.bundle_id)
        assert job.status == "done" and job.attempts == 1
        assert bundle.images == snapshot and len(bundle.archives) == 1
