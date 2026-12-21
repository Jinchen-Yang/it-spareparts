"""治理合并、撤销、并发认领和失败重试使用真实 PostgreSQL 事务。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event, current_thread
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

from app.db import SessionLocal
from app.etl import loader
from app.models.dimensions import DimPart
from app.models.inventory import Inventory
from app.models.master_data import ProductMatchCandidate, ProductMergeLog
from app.models.master_recompute import GovernanceRecomputeJob
from app.models.sales import FSalesLine
from app.models.system import SysAuditLog, SysImportBatch
from app.services import master_recompute as jobs
from app.services import match_candidates, merge
from tests import factories as f


@pytest.fixture
def parts(db):
    source, target = DimPart(pn_std="PN-A"), DimPart(pn_std="PN-B")
    db.add_all([source, target])
    db.commit()
    return source.id, target.id


def test_candidate_merge_and_review_rollback_together(db, parts):
    cand = ProductMatchCandidate(raw_text="PN-A", source_part_id=parts[0], candidate_part_id=parts[1])
    db.add(cand)
    db.commit()
    cid = cand.id

    def interrupt_audit(session, *_):
        if any(isinstance(row, SysAuditLog) and row.action == "review_merge" for row in session.new):
            raise RuntimeError("interrupted before review commit")

    with pytest.raises(RuntimeError):
        event.listen(db, "before_flush", interrupt_audit)
        try:
            match_candidates.review(db, cid, "merge", None, "reviewer")
        finally:
            event.remove(db, "before_flush", interrupt_audit)
    db.rollback()
    assert db.get(DimPart, parts[0]).status == "active"
    assert db.get(ProductMatchCandidate, cid).status == "pending"
    assert db.scalar(select(func.count()).select_from(GovernanceRecomputeJob)) == 0
    assert db.scalar(select(func.count()).select_from(ProductMergeLog)) == 0
    res = match_candidates.review(db, cid, "merge", None, "reviewer")
    assert res["merge"]["recompute_job"]["status"] == "pending"
    assert db.get(ProductMatchCandidate, cid).status == "accepted"


@pytest.fixture
def stock_and_sales(db, parts):
    batch = SysImportBatch(filename="test.xlsx", file_type="purchase", file_hash="recompute")
    db.add(batch)
    db.flush()
    loader.load(db, f.purchase_result({"P": f.purchase_head("P", on=date(2026, 1, 1))},
                                      [f.purchase_line("P", "PL", "PN-B", qty="5", price="71")]),
                batch.id, date(2026, 6, 1))
    loader.load(db, f.sales_result({"S": f.sales_head("S", on=date(2026, 3, 1))},
                                   [f.sales_line("S", "SL", "PN-A", qty="1", price="90")]),
                batch.id, date(2026, 6, 1))
    inv = Inventory(raw_inventory_id="I", pn_std="PN-A", part_id=parts[0],
                    warehouse="仓库", source_qty=2)
    db.add(inv)
    db.commit()
    return inv


def test_crash_after_sales_and_inventory_writes_rolls_back_and_resumes(db, stock_and_sales, monkeypatch):
    inv = stock_and_sales
    job_id = merge.merge_parts(db, "PN-A", "PN-B", None, "operator")["merge_log_id"]

    class WorkerExit(BaseException):
        pass

    def stop_after_writes(_session, *, commit):
        assert not commit
        with SessionLocal() as observer:
            assert observer.get(GovernanceRecomputeJob, job_id).status == "running"
        assert jobs.process_pending(SessionLocal) == 0
        raise WorkerExit

    with monkeypatch.context() as patch, pytest.raises(WorkerExit):
        patch.setattr(jobs.maintenance_svc, "recompute", stop_after_writes)
        jobs.process_pending(SessionLocal)
    db.expire_all()
    assert db.get(GovernanceRecomputeJob, job_id).status == "running"
    assert db.scalar(select(FSalesLine.cost_moving_avg)) is None
    assert inv.unit_cost is None
    assert jobs.process_pending(SessionLocal) == 1
    db.expire_all()
    assert inv.unit_cost is not None
    assert db.scalar(select(FSalesLine.cost_moving_avg)) is not None
    job = db.get(GovernanceRecomputeJob, job_id)
    assert (job.status, job.attempts) == ("succeeded", 2)
    assert jobs.process_pending(SessionLocal) == 0

    new_job = merge.unmerge(db, job_id, "operator")["recompute_job"]
    assert (new_job["operation"], new_job["version"]) == ("unmerge", 2)
    assert jobs.process_pending(SessionLocal) == 1
    db.expire_all()
    assert (inv.unit_cost, inv.inventory_value) == (None, None)
    assert db.scalar(select(FSalesLine.cost_moving_avg)) is None


def test_stale_worker_cannot_publish_after_unmerge(db, parts, monkeypatch):
    job_id = merge.merge_parts(db, "PN-A", "PN-B", None, "operator")["merge_log_id"]

    def undo_during_work(_session, *, commit):
        with SessionLocal() as concurrent:
            assert merge.unmerge(concurrent, job_id, "other")["recompute_job"]["version"] == 2
        return {}

    with monkeypatch.context() as patch:
        patch.setattr(jobs.profit_svc, "recompute", undo_during_work)
        assert jobs.process_pending(SessionLocal) == 0
    job = db.get(GovernanceRecomputeJob, job_id)
    assert (job.version, job.status, job.result) == (2, "pending", None)
    assert jobs.process_pending(SessionLocal) == 1
    db.refresh(job)
    assert (job.version, job.status, job.attempts) == (2, "succeeded", 1)


def test_retry_only_failed_current_version_and_old_log_cannot_undo_new_merge(db, parts, monkeypatch):
    result = merge.merge_parts(db, "PN-A", "PN-B", None, "tester")
    job_id = result["merge_log_id"]

    def fail(_session, *, commit):
        raise RuntimeError("internal query parameter")

    with monkeypatch.context() as patch:
        patch.setattr(jobs.profit_svc, "recompute", fail)
        assert jobs.process_pending(SessionLocal) == 0
    job = db.get(GovernanceRecomputeJob, job_id)
    assert job.status == "failed" and job.error == jobs.PUBLIC_ERROR
    assert jobs.retry(db, job_id, 2) is None
    retried = jobs.retry(db, job_id, 1)
    assert (retried["status"], retried["version"]) == ("pending", 2)
    assert jobs.retry(db, job_id, 1) is None
    db.commit()
    with monkeypatch.context() as patch:
        patch.setattr(jobs.profit_svc, "recompute", fail)
        assert jobs.process_pending(SessionLocal) == 0
    assert jobs.retry(db, job_id, 1) is None  # 旧请求重放，不能再次领取已经失败的新版本
    assert jobs.retry(db, job_id, 2)["version"] == 3
    db.commit()
    assert jobs.process_pending(SessionLocal) == 1
    merge.unmerge(db, job_id, "reviewer", recompute=False)
    assert jobs.process_pending(SessionLocal) == 0
    assert db.get(GovernanceRecomputeJob, job_id).status == "skipped"
    merge.merge_parts(db, "PN-A", "PN-B", None, "tester")
    with pytest.raises(merge.MergeError, match="更新的合并"):
        merge.unmerge(db, job_id, "reviewer")


def test_synchronous_lock_contention_reports_pending_and_releases_connections(db, parts, monkeypatch):
    from app import config

    result = merge.merge_parts(db, "PN-A", "PN-B", None, "operator")
    with SessionLocal() as importer:
        importer.execute(select(func.pg_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY)))
        elapsed = []

        def assert_waiting_without_connections(delay):
            assert not db.in_transaction()
            assert db.get_bind().pool.checkedout() == 1  # 仅占用模拟中的导入连接
            elapsed.append(delay)

        monkeypatch.setattr(jobs, "SYNC_WAIT_SECONDS", 0.05)
        monkeypatch.setattr(jobs, "time", SimpleNamespace(
            monotonic=lambda: sum(elapsed), sleep=assert_waiting_without_connections,
        ))
        jobs.recompute_after_master_write(db, result)
        assert sum(elapsed) == 0.05
    assert "recompute_pending" in result and "recompute_failed" not in result
    assert (result["recompute_job"]["status"], result["recompute_job"]["attempts"]) == ("pending", 0)
    assert jobs.process_pending(SessionLocal) == 1


def test_downgrade_refuses_to_drop_an_unresolved_governance_job(db, parts):
    from alembic import command
    from tests.conftest import _alembic_cfg

    result = merge.merge_parts(db, "PN-A", "PN-B", None, "operator")
    db.rollback()
    with pytest.raises(RuntimeError, match="治理重算仍有"):
        command.downgrade(_alembic_cfg(), "1d9b6fa08c42")
    assert db.get(GovernanceRecomputeJob, result["merge_log_id"]).status == "pending"


def test_batch_coalesces_distinct_merges_and_sync_reader_reuses_result(db, parts, monkeypatch):
    db.add_all([DimPart(pn_std="PN-C"), DimPart(pn_std="PN-D")])
    db.commit()
    first = merge.merge_parts(db, "PN-A", "PN-B", None, "operator")
    second = merge.merge_parts(db, "PN-C", "PN-D", None, "operator")
    calls = []

    def compute(_db, *, commit):
        assert not commit
        calls.append(1)
        return {"sales_lines": 42}

    monkeypatch.setattr(jobs.profit_svc, "recompute", compute)
    assert jobs.process_pending(SessionLocal) == 2
    for result in (first, second):
        jobs.recompute_after_master_write(db, result)
        assert result["recompute"]["sales_lines"] == 42
        assert result["recompute_job"]["status"] == "succeeded"
    assert len(calls) == 1

def test_manual_profit_replay_cannot_overwrite_newer_governance_cost(db, stock_and_sales, monkeypatch):
    started, release = Event(), Event()
    replay = jobs.profit_svc.cost.replay

    def pause_after_old_sales_snapshot(*args, **kwargs):
        if current_thread().name.startswith("manual-profit"):
            started.set()
            assert release.wait(15)
        return replay(*args, **kwargs)

    def manual_profit():
        with SessionLocal() as manual:
            jobs.profit_svc.recompute(manual)

    monkeypatch.setattr(jobs.profit_svc.cost, "replay", pause_after_old_sales_snapshot)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="manual-profit") as executor:
        future = executor.submit(manual_profit)
        try:
            assert started.wait(15)
            job = merge.merge_parts(db, "PN-A", "PN-B", None, "reviewer")["recompute_job"]
            assert jobs.process_pending(SessionLocal) == 0
            assert db.get(GovernanceRecomputeJob, job["merge_log_id"]).status == "pending"
        finally:
            release.set()
        future.result(timeout=15)
    assert jobs.process_pending(SessionLocal) == 1
    db.expire_all()
    assert db.scalar(select(FSalesLine.cost_moving_avg)) == Decimal("71.00")
    assert stock_and_sales.unit_cost == Decimal("71.00")
    assert db.get(GovernanceRecomputeJob, job["merge_log_id"]).status == "succeeded"


def test_inventory_amount_writers_take_the_same_transaction_lock(db, stock_and_sales):
    from app import config

    with SessionLocal() as worker:
        worker.execute(select(func.pg_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY)))
        for recalculate in (
            lambda session: jobs.inventory_svc.backfill_costs(session),
            lambda session: jobs.inventory_svc.update_inventory(
                session, stock_and_sales.id, Decimal("4"), None, False, "盘点", "tester"
            ),
        ):
            with SessionLocal() as other, pytest.raises(DBAPIError) as exc:
                other.execute(text("SET LOCAL lock_timeout = '150ms'"))
                recalculate(other)
            assert exc.value.orig.sqlstate == "55P03"
