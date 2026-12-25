"""真实数据库上的账号、会话和管理员边界回归。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.config import Settings
from app.main import create_app
from app.models import AuthSession, User

pytestmark = pytest.mark.postgres
PASSWORD = "test-password-123"
COOKIE = "it_shop_next_session"


def test_login_uses_argon2_and_hashed_session_cookie(client, postgres_database, users):
    response = client.post("/api/auth/login", json={"username": " ADMIN ", "password": PASSWORD})
    assert response.status_code == 200
    data = response.json()
    assert data["user"]["id"] == str(users["admin"].id)
    assert data["user"]["role"] == "admin"
    assert data["csrf_token"]
    assert "password" not in response.text
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    token = client.cookies[COOKIE]
    assert len(token) >= 32
    with postgres_database.sessions() as session:
        user = session.get(User, users["admin"].id)
        assert user.password_hash.startswith("$argon2id$")
        assert PasswordHasher().verify(user.password_hash, PASSWORD)
        stored = session.scalar(select(AuthSession))
        strings = [
            getattr(stored, column.key)
            for column in AuthSession.__table__.columns
            if isinstance(getattr(stored, column.key), str)
        ]
        assert token not in strings
        assert hashlib.sha256(token.encode()).hexdigest() in strings
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json() == data


def test_production_session_cookie_is_secure(postgres_settings, postgres_database, users):
    settings = Settings(
        database_url=postgres_settings.database_url,
        app_env="production",
    )
    app = create_app(settings, database=postgres_database)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        assert response.status_code == 200
        assert "secure" in response.headers["set-cookie"].lower()
        assert client.get("/api/auth/me").status_code == 200


def test_login_errors_do_not_reveal_account_state(client, postgres_database, users):
    with postgres_database.sessions() as session:
        session.get(User, users["staff"].id).active = False
        session.commit()
    errors = []
    for username, password in (
        ("unknown", PASSWORD),
        ("admin", "incorrect-password"),
        ("staff", PASSWORD),
    ):
        response = client.post("/api/auth/login", json={"username": username, "password": password})
        assert response.status_code == 401
        assert COOKIE not in response.cookies
        assert password not in response.text
        errors.append(response.json())
    assert errors[0] == errors[1] == errors[2]


@pytest.mark.parametrize("path", ["/api/auth/me", "/api/users", "/api/pn"])
def test_unauthenticated_reads_return_401(client, path):
    assert client.get(path).status_code == 401


def test_unauthenticated_writes_return_401(client):
    assert client.post("/api/pn", json={"pn_display": "NEW-PN"}).status_code == 401
    assert client.post("/api/auth/logout").status_code == 401


def test_csrf_is_required_and_bound_to_session(login_client):
    first, second = login_client(), login_client()
    first.headers.pop("X-CSRF-Token")
    for token in (None, "invalid", second.headers["X-CSRF-Token"]):
        headers = {} if token is None else {"X-CSRF-Token": token}
        response = first.post("/api/pn", json={"pn_display": "CSRF-1"}, headers=headers)
        assert response.status_code == 403
    assert first.post("/api/auth/logout").status_code == 403
    first.headers["X-CSRF-Token"] = first.get("/api/auth/me").json()["csrf_token"]
    assert first.post("/api/pn", json={"pn_display": "CSRF-1"}).status_code == 201


def test_logout_revokes_stolen_cookie_and_clears_browser_cookie(login_client, client):
    authenticated = login_client()
    token = authenticated.cookies[COOKIE]
    response = authenticated.post("/api/auth/logout")
    assert response.status_code == 204
    assert not response.content
    assert COOKIE not in authenticated.cookies
    client.cookies.set(COOKIE, token)
    assert client.get("/api/auth/me").status_code == 401


def test_expired_sessions_are_rejected(login_client, postgres_database):
    authenticated = login_client()
    with postgres_database.sessions() as session:
        session.execute(
            update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )
        session.commit()
    assert authenticated.get("/api/auth/me").status_code == 401


def test_non_admin_cannot_manage_accounts(login_client, users):
    client = login_client("staff")
    assert client.get("/api/users").status_code == 403
    assert (
        client.post(
            "/api/users",
            json={"username": "new-user", "password": PASSWORD, "display_name": "新员工"},
        ).status_code
        == 403
    )
    assert (
        client.patch(f"/api/users/{users['admin'].id}", json={"active": False}).status_code == 403
    )
    assert (
        client.post(
            f"/api/users/{users['admin'].id}/reset-password", json={"password": "new-password-123"}
        ).status_code
        == 403
    )


def test_admin_creates_lists_and_updates_accounts(login_client, postgres_database):
    client = login_client()
    created = client.post(
        "/api/users",
        json={"username": " New-User ", "password": PASSWORD, "display_name": "新员工"},
    )
    assert created.status_code == 201
    user = created.json()
    assert user["username"] == "new-user"
    assert user["active"] is True
    assert user["role"] == "user"
    assert "password" not in created.text
    assert (
        client.post(
            "/api/users",
            json={"username": "NEW-USER", "password": PASSWORD, "display_name": "重复员工"},
        ).status_code
        == 409
    )
    first = client.get("/api/users", params={"page": 1, "page_size": 2}).json()
    second = client.get("/api/users", params={"page": 2, "page_size": 2}).json()
    assert (first["total"], first["page"], first["page_size"]) == (3, 1, 2)
    assert len(first["items"]) == 2
    assert len(second["items"]) == 1
    assert {item["id"] for item in first["items"]}.isdisjoint(
        item["id"] for item in second["items"]
    )
    assert (
        client.patch(f"/api/users/{user['id']}", json={"display_name": "修改姓名"}).json()[
            "display_name"
        ]
        == "修改姓名"
    )
    with postgres_database.sessions() as session:
        stored = session.scalar(select(User).where(User.username == "new-user"))
        assert stored.password_hash.startswith("$argon2id$")
        assert PasswordHasher().verify(stored.password_hash, PASSWORD)


def test_account_search_combines_filters_and_paginates_with_stable_order(
    login_client, postgres_database, password_hash
):
    with postgres_database.sessions.begin() as session:
        for index, (username, name, role, active) in enumerate(
            [
                ("ops%_one", "旧员工", "user", False),
                ("buyer", "采购 Ops%_二", "user", False),
                ("ops-other", "同组员工", "user", False),
                ("ops%_admin", "同组管理员", "admin", False),
                ("ops%_new", "新员工", "user", True),
            ],
            start=1,
        ):
            session.add(
                User(
                    id=UUID(int=index),
                    username=username,
                    display_name=name,
                    role=role,
                    active=active,
                    created_at=datetime(2030, 1, 1, tzinfo=UTC),
                    password_hash=password_hash,
                )
            )

    admin = login_client()
    params = {"q": "  OPS%_ ", "role": "user", "active": False, "page_size": 1}
    first = admin.get("/api/users", params=params).json()
    assert first["total"] == 2
    assert [u["username"] for u in first["items"]] == ["ops%_one"]
    newest = {**params, "newest_first": True}
    first = admin.get("/api/users", params=newest).json()
    second = admin.get("/api/users", params={**newest, "page": 2}).json()
    assert first["total"] == second["total"] == 2
    assert [u["username"] for u in first["items"]] == ["buyer"]
    assert [u["username"] for u in second["items"]] == ["ops%_one"]
    assert admin.get("/api/users", params={"q": "   "}).json()["total"] == 7
    assert admin.get("/api/users", params={"q": "同组", "role": "admin"}).json()["total"] == 1
    assert admin.get("/api/users", params={"active": True}).json()["total"] == 3
    for invalid in ({"q": "x" * 101}, {"role": "unknown"}, {"active": "unknown"}):
        assert admin.get("/api/users", params=invalid).status_code == 422
    assert login_client("staff").get("/api/users", params=params).status_code == 403


@pytest.mark.parametrize(
    "changes",
    [
        {"username": "ab"},
        {"username": "a" * 65},
        {"password": "short"},
        {"password": "a" * 129},
        {"display_name": ""},
        {"display_name": "a" * 101},
        {"role": "superuser"},
        {"active": False},
        {"unexpected": "value"},
    ],
)
def test_invalid_or_uncontrolled_account_fields_are_rejected(login_client, changes):
    payload = {"username": "valid-user", "password": PASSWORD, "display_name": "员工"}
    payload.update(changes)
    assert login_client().post("/api/users", json=payload).status_code == 422


def test_password_reset_revokes_all_target_sessions(login_client, users):
    admin = login_client()
    first, second = login_client("staff"), login_client("staff")
    response = admin.post(
        f"/api/users/{users['staff'].id}/reset-password", json={"password": "new-password-123"}
    )
    assert response.status_code == 204
    for client in (first, second):
        assert client.get("/api/auth/me").status_code == 401
    assert (
        first.post("/api/auth/login", json={"username": "staff", "password": PASSWORD}).status_code
        == 401
    )
    assert login_client("staff", "new-password-123").get("/api/auth/me").status_code == 200
    assert admin.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("change", [{"active": False}, {"role": "user"}])
def test_disabling_or_demoting_revokes_every_target_session(login_client, change):
    admin = login_client()
    created = admin.post(
        "/api/users",
        json={
            "username": "admin-two",
            "password": PASSWORD,
            "display_name": "另一管理员",
            "role": "admin",
        },
    )
    assert created.status_code == 201
    first, second = login_client("admin-two"), login_client("admin-two")
    response = admin.patch(f"/api/users/{created.json()['id']}", json=change)
    assert response.status_code == 200
    for client in (first, second):
        assert client.get("/api/auth/me").status_code == 401
    assert admin.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("change", [{"active": False}, {"role": "user"}])
def test_last_active_admin_cannot_be_disabled_or_demoted(login_client, users, change):
    admin = login_client()
    assert admin.patch(f"/api/users/{users['admin'].id}", json=change).status_code == 409
    me = admin.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "admin"
    assert me.json()["user"]["active"] is True


@pytest.mark.parametrize("change", [{"active": False}, {"role": "user"}])
def test_concurrent_admin_changes_preserve_one_active_admin(
    login_client, users, postgres_database, change
):
    first = login_client()
    created = first.post(
        "/api/users",
        json={
            "username": "admin-two",
            "password": PASSWORD,
            "display_name": "另一管理员",
            "role": "admin",
        },
    )
    assert created.status_code == 201
    second = login_client("admin-two")
    barrier = Barrier(2)

    def change_self(client, user_id):
        barrier.wait(timeout=10)
        return client.patch(f"/api/users/{user_id}", json=change).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [
            pool.submit(change_self, first, str(users["admin"].id)),
            pool.submit(change_self, second, created.json()["id"]),
        ]
        assert sorted(future.result(timeout=15) for future in outcomes) == [200, 409]
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(User)
                .where(User.active.is_(True), User.role == "admin")
            )
            == 1
        )


@pytest.mark.parametrize("secret", ["pw!42", "sensitive-password-" * 10])
def test_login_validation_does_not_echo_password(client, secret):
    response = client.post("/api/auth/login", json={"username": "admin", "password": secret})
    assert response.status_code == 422
    assert secret not in response.text
    assert all(set(error) == {"loc", "msg", "type"} for error in response.json()["detail"])


def test_validation_never_echoes_sensitive_extra_fields_or_reset_password(login_client, users):
    client = login_client()
    private_value = "do-not-reflect-private-value"
    cases = [
        ("/api/auth/login", {"username": "admin", "password": PASSWORD, "token": private_value}),
        ("/api/users", {"username": "extra-user", "display_name": "员工", "password": "tiny"}),
        (f"/api/users/{users['staff'].id}/reset-password", {"password": "tiny"}),
    ]
    for path, payload in cases:
        response = client.post(path, json=payload)
        assert response.status_code == 422
        assert private_value not in response.text
        assert payload["password"] not in response.text
        assert all(set(error) == {"loc", "msg", "type"} for error in response.json()["detail"])
