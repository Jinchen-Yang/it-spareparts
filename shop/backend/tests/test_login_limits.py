"""随机用户名同样受密码校验并发上限保护，失败后名额能够恢复。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.auth import login_verification_slot


def test_limit_releases_slots_after_an_exception():
    with pytest.raises(RuntimeError), login_verification_slot():
        raise RuntimeError("模拟校验失败")
    with login_verification_slot(), login_verification_slot():
        with pytest.raises(HTTPException) as error, login_verification_slot():
            pytest.fail("超过上限不应进入计算")
        assert error.value.status_code == 429
        assert error.value.headers == {"Retry-After": "1"}


@pytest.mark.postgres
def test_random_username_burst_is_bounded_and_login_recovers(test_app, monkeypatch):
    entered = Event()
    release = Event()
    lock = Lock()
    calls = 0

    def blocked_verification(_password_hash, _password):
        nonlocal calls
        with lock:
            calls += 1
            if calls == 2:
                entered.set()
        assert release.wait(10), "并发测试未及时释放"
        return False

    monkeypatch.setattr("app.auth.verify_password", blocked_verification)

    def attempt(username):
        with TestClient(test_app) as client:
            return client.post(
                "/api/auth/login", json={"username": username, "password": "invalid-password"}
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(attempt, f"unknown-{index}") for index in range(2)]
        try:
            assert entered.wait(10), "应有两次密码校验进入计算"
            rejected = attempt("another-unknown")
            assert rejected.status_code == 429
            assert rejected.headers["Retry-After"] == "1"
            assert calls == 2
        finally:
            release.set()
        assert [future.result(timeout=10).status_code for future in pending] == [401, 401]
    assert attempt("retry-unknown").status_code == 401
    assert calls == 3
