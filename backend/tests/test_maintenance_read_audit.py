"""D-0087 访问尝试跟随各自的请求，零命中跟随通过复验的结果。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app import config
from app.db import SessionLocal
from app.models.dimensions import DimPart
from app.models.system import SysAccessLog, SysAuditLog
from app.services import maintenance_read_api as api, maintenance_read_queue as queue
from app.services import part_overview, part_resolver
from tests.boss_board_helpers import boss_client

SEARCH = "/api/parts/search"
PN = "AUDITTEST987654"


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(config.get_settings(), "maintenance_read_acceleration", True)
    with boss_client(db) as logged_in:
        yield logged_in


def _check(db, *, attempts=1, misses=0, branch="resolver"):
    logs = db.scalars(select(SysAccessLog).where(SysAccessLog.action == "search")).all()
    assert len(logs) == attempts
    for row in logs:
        assert row.username == "board-boss" and row.resource == "parts"
        assert row.detail == {"q": PN, "branch": branch}
    assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.action == "search_miss",
    )) == misses


@pytest.mark.parametrize("accelerate", [False, True])
def test_get_projects_rejected_text_is_never_part_of_access_log(db, client, monkeypatch, accelerate):
    monkeypatch.setattr(config.get_settings(), "maintenance_read_acceleration", accelerate)
    response = client.get("/api/maintenance/boss-board/projects", params={
        "q": "测试项目私密词", "page": 2, "page_size": 15, "sort": "orders",
    })
    assert response.status_code == 422 and response.json()["detail"]["code"] == "use_search_endpoint"
    assert "测试项目私密词" not in response.text
    row = db.scalars(select(SysAccessLog).where(SysAccessLog.action == "boss_board_projects")).one()
    assert row.username == "board-boss" and row.resource == "maintenance"
    assert row.detail == {"page": 2, "page_size": 15, "sort": "orders"}


@pytest.mark.parametrize("accelerate", [False, True])
def test_browse_failure_keeps_the_independent_attempt(db, client, monkeypatch, accelerate):
    monkeypatch.setattr(config.get_settings(), "maintenance_read_acceleration", accelerate)

    def timed_out(reader, *args, **kwargs):
        # 查询开始时访问已在独立事务中提交，回滚读取不能丢失记录。
        _check(reader, branch="structured")
        reader.rollback()
        raise HTTPException(504, "模拟查询超时")

    monkeypatch.setattr(part_overview, "search_parts", timed_out)
    response = client.get(SEARCH, params={"q": PN, "browse": True})
    assert response.status_code == 504
    _check(db, branch="structured")


def test_timeout_after_authentication_records_attempt_without_miss(db, client, monkeypatch):
    async def no_capacity(key, load, **kwargs):
        # 入口已放行，查询线程槽位仍不足。使用真实等待超时分支。
        monkeypatch.setattr(queue._state(), "heavy", asyncio.Semaphore(0))
        return await queue.cached_read(key, load, **kwargs)

    monkeypatch.setattr(api, "cached_read", no_capacity)
    monkeypatch.setattr(queue, "_WAIT_SECONDS", 0.05)
    response = client.get(SEARCH, params={"q": PN})
    assert response.status_code == 503 and response.headers["Retry-After"] == "1"
    _check(db)


def test_waiters_on_one_failed_load_keep_separate_attempts(db, client, monkeypatch):
    origins = []

    async def shared_failure(key, load, **kwargs):
        async def blocked():
            origins.append(key)
            async with asyncio.timeout(10):
                while queue.maintenance_read_stats()["joined"] < 2:
                    await asyncio.sleep(0.005)
            raise HTTPException(504, "模拟共享回源失败")

        return await queue.cached_read(key, blocked, **kwargs)

    monkeypatch.setattr(api, "cached_read", shared_failure)
    with ThreadPoolExecutor(3) as pool:
        responses = list(pool.map(lambda _: client.get(SEARCH, params={"q": PN}), range(3)))
    assert [r.status_code for r in responses] == [504] * 3
    assert len(origins) == 1
    _check(db, attempts=3)


@pytest.mark.parametrize("accelerate", [False, True])
def test_stale_miss_followed_by_hit_keeps_only_attempt(db, client, monkeypatch, accelerate):
    monkeypatch.setattr(config.get_settings(), "maintenance_read_acceleration", accelerate)
    resolve = part_resolver.resolve
    counts = []

    def insert_after_miss(*args, **kwargs):
        result = resolve(*args, **kwargs)
        counts.append(len(result["items"]))
        if len(counts) == 1:
            with SessionLocal.begin() as writer:
                writer.add(DimPart(pn_std=PN, description="测试型号"))
        return result

    monkeypatch.setattr(part_resolver, "resolve", insert_after_miss)
    response = client.get(SEARCH, params={"q": PN})
    assert response.status_code == 200 and response.json()["exact"]
    assert counts == [0, 1]
    _check(db)


def test_miss_commit_failure_keeps_attempt_and_refuses_response(db, client, monkeypatch):
    failed = []
    monkeypatch.setattr(api, "report_audit_failure", lambda kind, exc: failed.append((kind, type(exc))))

    def fail_miss(session, *_):
        if any(isinstance(row, SysAuditLog) and row.action == "search_miss" for row in session.new):
            raise RuntimeError("模拟零命中提交失败")

    event.listen(Session, "before_flush", fail_miss)
    try:
        response = client.get(SEARCH, params={"q": PN})
    finally:
        event.remove(Session, "before_flush", fail_miss)
    assert response.status_code == 503 and "items" not in response.json()
    assert failed == [("access", RuntimeError)]
    _check(db)


@pytest.mark.parametrize(("access", "miss"), [(False, True), (True, False), (False, False)])
def test_access_and_miss_switches_are_independent(db, client, monkeypatch, access, miss):
    monkeypatch.setattr(config, "ENABLE_ACCESS_LOG", access)
    monkeypatch.setattr(config, "SEARCH_MISS_LOG", miss)
    response = client.get(SEARCH, params={"q": PN})
    assert response.status_code == 200 and response.json()["total"] == 0
    _check(db, attempts=int(access), misses=int(miss))
