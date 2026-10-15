"""用真实队列验证研究池并发、进程互斥、尝试预算与暂停收尾。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Lock

import pytest
from research_test_helpers import enqueue_manual
from sqlalchemy import select

from app.agents import worker
from app.agents.contracts import (
    AnalysisResult,
    Evidence,
    FieldProposal,
    ResearchError,
    SearchResult,
)
from app.agents.jobs import claim_research
from app.models import PN, SKU, AgentJob, AgentRun, now_utc


def enqueue(database, users, count):
    with database.sessions.begin() as session:
        items = []
        for index in range(count):
            name = f"POOL-PN-{index:03d}"
            pn = PN(
                pn_norm=name,
                pn_display=name,
                created_by=users["admin"].id,
                skus=[SKU(grade="good"), SKU(grade="bad")],
            )
            session.add(pn)
            session.flush()
            enqueue_manual(session, pn)
            items.append(pn.id)
        return items


class NoImages:
    async def discover_images(self, url):
        return []


class BlockingResearch:
    """阻塞文字请求，观察真实模型调用槽位；不发网络请求。"""

    def __init__(self, expected):
        self.expected = expected
        self.entered = Event()
        self.release = Event()
        self.lock = Lock()
        self.active = self.peak = self.calls = 0

    async def search(self, pn):
        return SearchResult(
            evidence=[
                Evidence(
                    title=pn,
                    url=f"https://example.com/products/{pn}",
                    snippet=f"{pn} memory module",
                )
            ],
            provider="recorded",
            model="search",
        )

    async def analyze(self, pn, evidence):
        with self.lock:
            self.calls += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
            if self.active == self.expected:
                self.entered.set()
        try:
            assert await asyncio.to_thread(self.release.wait, 15), "model test was not released"
            return AnalysisResult(
                fields=[
                    FieldProposal(
                        field="manufacturer",
                        value="Recorded maker",
                        confidence=0.95,
                        source_urls=[evidence[0].url],
                    )
                ],
                provider="glm",
                model="recorded",
            )
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def no_upstream(monkeypatch):
    monkeypatch.setattr(worker, "sync_catalog", lambda *args, **kwargs: None)


def test_manual_pool_runs_two_requests_and_keeps_rest_queued(
    postgres_database, postgres_settings, users, no_upstream
):
    enqueue(postgres_database, users, 12)
    adapter = BlockingResearch(2)
    with ThreadPoolExecutor(max_workers=1) as driver:
        run = driver.submit(
            worker.run_worker,
            postgres_database,
            adapter,
            postgres_settings,
            image_importer=NoImages(),
            maximum=12,
        )
        try:
            assert adapter.entered.wait(10)
            with postgres_database.sessions() as session:
                jobs = session.scalars(select(AgentJob)).all()
                assert sum(job.status == "running" for job in jobs) == 2
                assert sum(job.status == "queued" for job in jobs) == 10
                assert sum(job.attempts for job in jobs) == 2
        finally:
            adapter.release.set()
        assert run.result(timeout=15) == 12
    assert adapter.peak == 2 and adapter.calls == 12 and adapter.active == 0
    with postgres_database.sessions() as session:
        assert all(
            job.status == "done" and job.attempts == 1 for job in session.scalars(select(AgentJob))
        )
        assert all(pn.manufacturer == "Recorded maker" for pn in session.scalars(select(PN)))
        assert len(session.scalars(select(AgentRun)).all()) == 12


@pytest.mark.parametrize("once,maximum,expected", [(True, 8, 1), (False, 3, 3)])
def test_once_and_attempt_budget_do_not_prefetch_extra_jobs(
    postgres_database, postgres_settings, users, no_upstream, once, maximum, expected
):
    ids = enqueue(postgres_database, users, 8)
    adapter = BlockingResearch(min(2, expected))
    with ThreadPoolExecutor(max_workers=1) as driver:
        run = driver.submit(
            worker.run_worker,
            postgres_database,
            adapter,
            postgres_settings,
            image_importer=NoImages(),
            pn_ids=ids[:5],
            maximum=maximum,
            once=once,
        )
        try:
            assert adapter.entered.wait(10)
        finally:
            adapter.release.set()
        assert run.result(timeout=15) == expected
    assert adapter.calls == expected and adapter.peak == min(2, expected)
    with postgres_database.sessions() as session:
        started = [job for job in session.scalars(select(AgentJob)) if job.attempts]
        assert len(started) == expected
        assert all(job.pn_id in ids[:5] for job in started)


@pytest.mark.parametrize("pause_kind", ["file", "signal"])
def test_pause_drains_inflight_claims_and_continues_renewal(
    postgres_database, postgres_settings, users, no_upstream, monkeypatch, tmp_path, pause_kind
):
    enqueue(postgres_database, users, 6)
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", 0.02)
    renewed = Event()
    original_renew = worker.renew_research

    def record_renewal(session, claim):
        result = original_renew(session, claim)
        if result:
            renewed.set()
        return result

    monkeypatch.setattr(worker, "renew_research", record_renewal)
    adapter = BlockingResearch(2)
    stopping, pause_file = Event(), tmp_path / "pause"
    settings = postgres_settings.model_copy(update={"ai_worker_concurrency": 2})
    with ThreadPoolExecutor(max_workers=1) as driver:
        run = driver.submit(
            worker.run_worker,
            postgres_database,
            adapter,
            settings,
            image_importer=NoImages(),
            maximum=6,
            stopping=stopping,
            pause_file=pause_file,
        )
        try:
            assert adapter.entered.wait(10)
            if pause_kind == "file":
                pause_file.touch()
            else:
                stopping.set()
            assert renewed.wait(5)
            assert not run.done(), "inflight tasks must finish before worker exits"
        finally:
            adapter.release.set()
        assert run.result(timeout=15) == 2
    with postgres_database.sessions() as session:
        jobs = session.scalars(select(AgentJob)).all()
        assert sum(job.status == "done" for job in jobs) == 2
        assert sum(job.status == "queued" and job.attempts == 0 for job in jobs) == 4


def test_prepaused_worker_never_claims(postgres_database, postgres_settings, users, no_upstream):
    enqueue(postgres_database, users, 2)
    settings = postgres_settings.model_copy(update={"ai_paused": True})
    assert worker.run_worker(postgres_database, BlockingResearch(1), settings, once=True) == 0
    with postgres_database.sessions() as session:
        assert all(job.attempts == 0 for job in session.scalars(select(AgentJob)))


def test_failed_attempts_still_consume_bounded_run_budget(
    postgres_database, postgres_settings, users, no_upstream
):
    enqueue(postgres_database, users, 5)

    class Fails(BlockingResearch):
        async def analyze(self, pn, evidence):
            raise ResearchError("录制的模型失败")

    assert (
        worker.run_worker(
            postgres_database,
            Fails(1),
            postgres_settings,
            image_importer=NoImages(),
            maximum=2,
        )
        == 2
    )
    with postgres_database.sessions() as session:
        jobs = session.scalars(select(AgentJob)).all()
        assert sum(job.attempts for job in jobs) == 2
        assert sum(job.attempts == 0 for job in jobs) == 3
        assert all(job.status == "queued" for job in jobs)
        runs = session.scalars(select(AgentRun)).all()
        assert len(runs) == 2 and all(run.status == "failed" for run in runs)


def test_second_worker_rejected_until_process_lock_released(postgres_database):
    with worker.research_worker_lock(postgres_database) as verify:
        verify()
        with pytest.raises(worker.WorkerOwnershipError, match="第二个任务池"):
            with worker.research_worker_lock(postgres_database):
                pass
    with worker.research_worker_lock(postgres_database) as verify:
        verify()


def test_lock_lost_during_catalog_sync_does_not_claim(
    postgres_database, postgres_settings, users, monkeypatch
):
    enqueue(postgres_database, users, 2)
    lock_lost = False
    verifications = 0

    @contextmanager
    def simulated_lock(database):
        def verify_owner():
            nonlocal verifications
            verifications += 1
            if lock_lost:
                raise worker.WorkerOwnershipError("同步期间进程锁已失效")

        yield verify_owner

    def sync_losing_lock(*args, **kwargs):
        nonlocal lock_lost
        assert verifications == 1
        lock_lost = True

    monkeypatch.setattr(worker, "research_worker_lock", simulated_lock)
    monkeypatch.setattr(worker, "sync_catalog", sync_losing_lock)
    adapter = BlockingResearch(1)
    adapter.release.set()
    with pytest.raises(worker.WorkerOwnershipError, match="同步期间进程锁已失效"):
        worker.run_worker(postgres_database, adapter, postgres_settings, once=True)
    assert verifications == 2
    assert adapter.calls == 0
    with postgres_database.sessions() as session:
        assert all(
            job.status == "queued" and job.attempts == 0
            for job in session.scalars(select(AgentJob))
        )
        assert session.scalar(select(AgentRun.id).limit(1)) is None


def test_live_claims_block_restart_but_expired_claims_do_not(postgres_database, users):
    enqueue(postgres_database, users, 1)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    with pytest.raises(worker.WorkerOwnershipError, match="未到期"):
        with worker.research_worker_lock(postgres_database):
            pass
    with postgres_database.sessions.begin() as session:
        session.get(AgentJob, claim.id).locked_until = now_utc() - timedelta(seconds=1)
    with worker.research_worker_lock(postgres_database) as verify:
        verify()
