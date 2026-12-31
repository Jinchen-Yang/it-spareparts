"""D-0088 统一入口，真实 PostgreSQL 行锁、认证事务和本人通知。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import auth, main
from app.services import unified_identity
from tests import test_unified_identity as identity
from tests.test_unified_identity import COOKIE, ME, PASSWORD, PEOPLE, principal
from tests.test_unified_portal import _request
from tests.unified_login_fixtures import (
    ACK,
    CUTOVER,
    LOGIN,
    SHOP_PASSWORD,
    attempt,
    install,
    old_pair,
    signed_in,
    state,
    transition,
)

site = identity.site


@pytest.mark.parametrize("winner", ["main", "shop", "same"])
def test_first_success_keeps_only_one_password_without_changing_grants(site, db, winner):
    pair = old_pair(db, shop_password=PASSWORD if winner == "same" else SHOP_PASSWORD,
                    shop_name=" 陈示例 ")
    install(db)
    assert transition(db, pair) == (None, False, False, False)
    assert not db.scalar(text("SELECT EXISTS(SELECT FROM shop.auth_session)"))
    assert db.scalar(text("SELECT password_hash = '!' FROM shop.users WHERE id=:id"), {"id": pair.sid})

    chosen = SHOP_PASSWORD if winner == "shop" else PASSWORD
    rejected = PASSWORD if winner == "shop" else SHOP_PASSWORD
    user = signed_in(site, pair, chosen)
    assert principal(db, user) == pair.sid
    assert state(db, pair) == (1, 0, False)
    assert transition(db, pair) == ("shop" if winner == "shop" else "main", True, True, False)
    assert user.get(PEOPLE).status_code == 403
    assert user.get(ME).json() == {
        "id": pair.uid, "itsp": True, "shop": True, "manage": False, "shop_admin": False,
        "login_notice": True, "login_notice_username": pair.username,
    }
    assert db.execute(text("""
        SELECT u.role, s.role, s.can_view_purchase, s.active
        FROM public.sys_user u JOIN unified.memberships m ON m.user_id=u.id
        JOIN shop.users s ON s.id=m.shop_user_id WHERE u.id=:uid
    """), {"uid": pair.uid}).one() == ("readonly", "user", True, True)
    install(db)
    assert attempt(site, pair, rejected) == 401
    again = signed_in(site, pair, chosen)
    assert again.get(ME).json()["login_notice"]
    assert again.post(ACK).status_code == 204
    assert again.post(ACK).status_code == 204
    assert "login_notice" not in user.get(ME).json()
    install(db)
    assert transition(db, pair)[-1] is True
    assert attempt(site, pair, rejected) == 401
    assert signed_in(site, pair, chosen).get(ME).json() == {
        "id": pair.uid, "itsp": True, "shop": True, "manage": False, "shop_admin": False,
    }
    assert state(db, pair) == (1, 0, False)


def test_existing_session_survives_and_notice_is_scoped_to_the_authenticated_person(site, db):
    member = old_pair(db, shop_role="admin")
    other = old_pair(db, username="other", display="周样本")
    user = signed_in(site, member)
    # 固定时间以兼容执行测试机器的本地时钟早于切换日。
    db.execute(text("UPDATE public.sys_user SET last_login_at=:at WHERE id=:uid"),
               {"at": CUTOVER, "uid": member.uid})
    install(db)
    assert transition(db, member) == ("main", True, True, False)
    assert attempt(site, member, SHOP_PASSWORD) == 401
    assert principal(db, user) == member.sid
    assert user.get(ME).json()["shop_admin"] is True
    assert user.get(ME).json()["manage"] is False
    assert user.get(ME).json()["login_notice"] is True
    assert state(db, member)[0] == 0
    other_user = signed_in(site, other)
    assert TestClient(site).post(ACK).status_code == 401
    bearer = {"Authorization": user.headers["Authorization"]}
    assert TestClient(site).post(ACK, headers=bearer).status_code == 401
    mixed = TestClient(site, base_url="https://testserver")
    mixed.cookies.set(COOKIE, other_user.cookies[COOKIE])
    assert mixed.post(ACK, headers=bearer).status_code == 401
    assert other_user.post(ACK, json={"user_id": member.uid}).status_code == 422
    assert other_user.post(ACK, params={"user_id": member.uid}).status_code == 422
    assert other_user.post(ACK).status_code == 204
    assert transition(db, other)[-1] is True
    assert transition(db, member)[-1] is False
    assert user.post(ACK).status_code == 204
    assert transition(db, member)[-1] is True


def test_notification_guard_allows_the_exact_self_service_route_only(monkeypatch):
    monkeypatch.setattr(main, "settings", main.settings.model_copy(
        update={"unified_mode": True, "api_prefix": "/api"},
    ))
    main._require_itsp_module(_request(ACK))
    for route in (ACK + "/other", PEOPLE):
        with pytest.raises(HTTPException) as exc:
            main._require_itsp_module(_request(route))
        assert exc.value.status_code == 401


def test_failure_and_lockout_do_not_resolve_or_lose_a_password_choice(site, db):
    pair = old_pair(db)
    install(db)
    for _ in range(auth._LOGIN_MAX_FAILS):
        assert attempt(site, pair, "incorrect-synthetic-password") == 401
    assert state(db, pair) == (0, auth._LOGIN_MAX_FAILS, True)
    for password in (PASSWORD, SHOP_PASSWORD):
        assert attempt(site, pair, password) == 429
    assert transition(db, pair) == (None, False, False, False)
    db.execute(text("UPDATE public.sys_user SET locked_until=NULL WHERE id=:uid"), {"uid": pair.uid})
    db.commit()
    assert attempt(site, pair, SHOP_PASSWORD) == 200
    assert state(db, pair) == (1, 0, False)


def test_session_failure_rolls_back_resolution_and_password_replacement(site, db, monkeypatch):
    pair = old_pair(db)
    install(db)
    register = unified_identity.register

    def abort(*args, **kwargs):
        register(*args, **kwargs)
        raise RuntimeError("test session failure")

    with monkeypatch.context() as patch:
        patch.setattr(unified_identity, "register", abort)
        with pytest.raises(RuntimeError, match="test session failure"):
            attempt(site, pair, SHOP_PASSWORD)
    assert not db.scalar(text("SELECT EXISTS(SELECT FROM unified.sessions)"))
    assert state(db, pair) == (0, 0, False)
    assert transition(db, pair) == (None, False, False, False)
    assert attempt(site, pair, PASSWORD) == 200
    assert attempt(site, pair, SHOP_PASSWORD) == 401
    assert transition(db, pair) == ("main", True, True, False)


def test_simultaneous_first_logins_commit_exactly_one_winner(site, db):
    pair = old_pair(db)
    install(db)
    ready = Barrier(2)

    def sign_in(password):
        with TestClient(site, base_url="https://testserver") as client:
            ready.wait(timeout=10)
            result = client.post(LOGIN, json={"username": pair.username, "password": password})
            return result.status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(sign_in, (PASSWORD, SHOP_PASSWORD)))
    assert sorted(outcomes) == [200, 401]
    source = ("main", "shop")[outcomes.index(200)]
    assert transition(db, pair) == (source, True, True, False)
    assert state(db, pair) == (1, 1, False)
    assert db.scalar(text("SELECT count(*) FROM unified.sessions")) == 1
    install(db)
    for password, result in zip((PASSWORD, SHOP_PASSWORD), outcomes, strict=True):
        assert attempt(site, pair, password) == result
