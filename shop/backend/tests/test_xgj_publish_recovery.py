"""挂牌任务回收、异常隔离及排空。所有远端调用用本地替身。"""

from datetime import timedelta
from threading import Event
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError
from test_xgj_open_worker import make_job_due, provider_settings, seed_listing

from app.models import now_utc
from app.xgj import open_worker
from app.xgj.publish_queue import (
    MAX_ATTEMPTS,
    LeaseLost,
    claim,
    defer_failure,
    record_step,
)
from app.xianguanjia_models import XgjPublishJob


def test_worker_limits_connection_backoff_and_disposes_one_shot(monkeypatch, caplog):
    stopping = Mock()
    stopping.is_set.side_effect = [False] * 8 + [True]
    error = OperationalError("secret sql", {}, RuntimeError("secret exception"))
    monkeypatch.setattr(open_worker, "process_one", Mock(side_effect=error))
    settings = provider_settings()
    assert open_worker.run_worker(None, None, settings, stopping, once=False) == 0
    assert stopping.wait.call_args_list == [call(delay) for delay in (1, 2, 4, 8, 16, 32, 60, 60)]
    assert open_worker.run_worker(None, None, settings, Event(), once=True) == 1
    assert "secret" not in caplog.text
    assert "OperationalError" in caplog.text


def test_sigterm_finishes_current_job_and_stops_claiming(monkeypatch):
    handlers = {}
    completed = []

    def one(*_):
        assert not completed
        handlers[open_worker.signal.SIGTERM]()
        completed.append("finished")
        return uuid4()

    database = Mock()
    monkeypatch.setattr(open_worker, "get_settings", provider_settings)
    monkeypatch.setattr(open_worker, "Database", lambda _: database)
    monkeypatch.setattr(open_worker.signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(open_worker, "process_one", one)
    monkeypatch.setattr("sys.argv", ["open_worker"])
    assert open_worker.main() == 0
    assert completed == ["finished"]
    database.dispose.assert_called_once()


def test_bad_job_is_bounded_and_next_job_can_progress(postgres_database, users, caplog):
    sessions = postgres_database.sessions
    listing_id, first_id, _ = seed_listing(sessions, users)
    with sessions.begin() as session:
        first = session.get(XgjPublishJob, first_id)
        first.request = {**first.request, "qty": 1}
        other = XgjPublishJob(
            listing_id=listing_id,
            condition_bucket="good",
            request={"route": "xgj_open_api", "shop": "unknown"},
        )
        session.add(other)
        session.flush()
        other_id = other.id

    api = Mock()
    api.post.side_effect = ValueError("secret response")
    settings = provider_settings()
    assert open_worker.process_one(sessions, api, settings) == first_id
    assert open_worker.process_one(sessions, api, settings) == other_id
    with sessions() as session:
        job = session.get(XgjPublishJob, first_id)
        assert job.status == "failed" and job.result["needs_review"]
        assert job.result["phase"] == "creating"
        assert session.get(XgjPublishJob, other_id).status == "failed"
    assert open_worker.process_one(sessions, api, settings) is None
    assert "secret response" not in caplog.text
    api.post.assert_called_once()


def test_crash_limit_preserves_uncertain_remote_result(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    first = claim(sessions)
    record_step(sessions, first, {"phase": "creating"})
    for _ in range(MAX_ATTEMPTS - 1):
        make_job_due(sessions, job_id)
        assert claim(sessions).id == job_id
    with pytest.raises(LeaseLost):
        defer_failure(sessions, first)
    make_job_due(sessions, job_id)
    assert claim(sessions) is None
    with sessions() as session:
        row = session.get(XgjPublishJob, job_id)
        assert row.attempts == MAX_ATTEMPTS
        assert row.status == "failed" and row.finished_at and not row.locked_until
        assert row.result == {"dead_letter": True, "needs_review": True, "phase": "creating"}


def test_repeated_exception_reaches_dead_letter(postgres_database, users, monkeypatch):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    monkeypatch.setattr(open_worker, "dispatch", Mock(side_effect=KeyError("malformed")))
    for attempt in range(MAX_ATTEMPTS):
        make_job_due(sessions, job_id)
        assert open_worker.process_one(sessions, Mock(), provider_settings()) == job_id
        if attempt + 1 < MAX_ATTEMPTS:
            with sessions() as session:
                job = session.get(XgjPublishJob, job_id)
                assert job.status == "queued" and job.available_at > now_utc()
    assert claim(sessions) is None
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed" and job.result["dead_letter"]
        assert job.result["needs_review"] is False


def test_scheduled_poll_budget_is_independent_of_crashes(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    for number in range(MAX_ATTEMPTS + 2):
        job = claim(sessions)
        assert job.id == job_id
        result = {"phase": "wait_publish", "polls": number, "external_listing_id": "43"}
        record_step(sessions, job, result, wait=True)
        make_job_due(sessions, job_id)
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).attempts == 1


def test_expired_null_lease_is_reclaimed(postgres_database, users):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.status = "running"
        job.attempts = 1
        job.locked_until = None
        job.available_at = now_utc() - timedelta(seconds=2)
    assert claim(sessions).id == job_id
    with sessions() as session:
        assert session.get(XgjPublishJob, job_id).attempts == 2


@pytest.mark.parametrize(
    "result",
    [["unexpected"], {"external_listing_id": "43"}, {"needs_review": True, "phase": "creating"}],
)
def test_damaged_or_unresolved_receipt_never_restarts_create(postgres_database, users, result):
    sessions = postgres_database.sessions
    _, job_id, _ = seed_listing(sessions, users)
    with sessions.begin() as session:
        session.get(XgjPublishJob, job_id).result = result
    api = Mock()
    assert open_worker.process_one(sessions, api, provider_settings()) is None
    api.post.assert_not_called()
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed" and job.result["dead_letter"] and job.result["needs_review"]
