"""统一入口只认主站签发的商城会话，业务权限仍由商城账号决定。"""

import hashlib
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import cli
from app.api import auth, nocodb_access, users
from app.auth import SESSION_COOKIE, AuthDep, csrf_for_token
from app.config import Settings
from app.db import get_session
from app.models import User, now_utc
from app.schemas import UserCreate

TOKEN = "shop-token-from-itsp"
COOKIE = "itsp_shop_sid"


@pytest.fixture
def unified():
    user = User(
        id=uuid4(),
        username="staff",
        display_name="员工",
        active=True,
        role="user",
        can_view_purchase=False,
        created_at=now_utc(),
    )
    database = Mock(spec=Session)
    database.info = {"unified_mode": True}
    database.scalar.return_value = user.id
    database.get.return_value = user
    app = FastAPI()
    app.state.settings = Settings(app_env="test", unified_mode=True)
    app.dependency_overrides[get_session] = lambda: database
    for router in (auth.router, users.router, nocodb_access.router):
        app.include_router(router, prefix="/api")

    @app.post("/write")
    def write(actor: AuthDep):
        return actor.user.id

    with TestClient(app) as client:
        client.cookies.set(COOKIE, TOKEN)
        client.cookies.set(SESSION_COOKIE, "legacy-token")
        yield client, database, user


def test_unified_session_uses_digest_and_live_shop_role(unified):
    client, database, user = unified
    response = client.get("/api/auth/me")
    assert response.status_code == 200
    statement, params = database.scalar.call_args.args
    assert str(statement) == "SELECT unified.shop_principal(:digest)"
    assert params == {"digest": hashlib.sha256(TOKEN.encode()).hexdigest()}
    database.get.assert_called_once_with(User, user.id)
    assert response.json()["user"]["id"] == str(user.id)
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert client.get("/api/nocodb/access").status_code == 403
    user.role = "admin"
    assert client.get("/api/nocodb/access").status_code == 204
    database.scalar.return_value = None
    assert client.get("/api/auth/me").status_code == 401


def test_bridge_principal_is_not_a_browser_account(unified):
    client, _, user = unified
    user.role = "admin"
    client.app.state.settings.nocodb_bridge_actor_id = user.id
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/nocodb/access").status_code == 401
    client.app.state.settings.nocodb_bridge_actor_id = None
    user.username = "itsp-nocodb-bridge"
    assert client.get("/api/auth/me").status_code == 401


def test_unified_csrf_is_bound_to_shop_cookie(unified):
    client, _, user = unified
    csrf = client.get("/api/auth/me").json()["csrf_token"]
    assert client.post("/write").status_code == 403
    client.headers["X-CSRF-Token"] = csrf_for_token("legacy-token")
    assert client.post("/write").status_code == 403
    client.headers["X-CSRF-Token"] = csrf
    assert client.post("/write").json() == str(user.id)
    client.cookies.set(COOKIE, "rotated-token")
    assert client.post("/write").status_code == 403


def test_unified_read_rejects_a_different_browser_session(unified):
    client, _, user = unified
    user.role = "admin"
    csrf = client.get("/api/auth/me").json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf}
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    # 迟到的改密响应覆盖 Cookie，但旧页面仍持有之前核验过的会话。
    client.cookies.set(COOKIE, "different-browser-session")
    rejected = client.get("/api/auth/me", headers=headers)
    assert rejected.status_code == 401 and "user" not in rejected.json()
    assert client.get("/api/auth/me", headers={"X-CSRF-Token": ""}).status_code == 401
    # 首次启动、NocoDB 原生代理及直接读取仍可仅凭当前 Cookie 验证身份。
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/nocodb/access").status_code == 204


def test_unified_operator_list_stays_admin_only(unified):
    client, database, user = unified
    assert client.get("/api/users").status_code == 403
    user.role = "admin"
    database.scalar.side_effect = [user.id, 1]
    database.scalars.return_value.all.return_value = [user]
    response = client.get("/api/users")
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(user.id)


def test_unified_never_falls_back_to_local_session(unified):
    client, database, user = unified
    client.cookies.delete(COOKIE)
    assert client.get("/api/auth/me").status_code == 401
    database.scalar.assert_not_called()
    client.cookies.set(COOKIE, TOKEN)
    user.active = False
    assert client.get("/api/auth/me").status_code == 401
    database.get.return_value = None
    assert client.get("/api/auth/me").status_code == 401
    database.scalar.side_effect = SQLAlchemyError("unavailable")
    assert client.get("/api/auth/me").status_code == 503


def test_unified_admin_cannot_change_accounts_or_local_sessions(unified):
    client, database, user = unified
    user.role = "admin"
    client.headers["X-CSRF-Token"] = client.get("/api/auth/me").json()["csrf_token"]
    login = {"username": "staff", "password": "password-123"}
    for method, path, payload in (
        ("POST", "/api/auth/login", login),
        ("POST", "/api/auth/logout", None),
        ("POST", "/api/users", {**login, "display_name": "员工"}),
        ("PATCH", f"/api/users/{user.id}", {"active": False}),
        ("POST", f"/api/users/{user.id}/reset-password", {"password": "reset-123"}),
    ):
        response = client.request(method, path, json=payload)
        assert response.status_code == 403
        assert "set-cookie" not in response.headers
    database.execute.assert_not_called()
    database.commit.assert_not_called()


def test_unified_cli_refuses_before_password_prompt(monkeypatch):
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(app_env="test", unified_mode=True))
    args = ["cli", "create-admin", "--username=admin", "--display-name=A"]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: pytest.fail("不应读取密码"))
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    database = Mock(unified_mode=True)
    with pytest.raises(ValueError, match="统一"):
        cli.create_admin(
            database, UserCreate(username="admin", display_name="A", password="password-123")
        )
    database.sessions.assert_not_called()
