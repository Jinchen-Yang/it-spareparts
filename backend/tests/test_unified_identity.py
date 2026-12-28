"""统一模式的 PostgreSQL 身份契约。pytest 独占库不创建集群级角色。"""

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import auth
from app.api import unified
from app.config import get_settings
from app.db import engine
from app.models.system import SysAuditLog, SysUser

COOKIE = "itsp_shop_sid"
PASSWORD = "test-password"
PEOPLE = "/api/unified/people"
ME = "/api/unified/me"


@pytest.fixture
def site(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    script = (Path(__file__).parents[2] / "ops/unified/sql/10_identity.sql").read_text("utf-8")
    script = script.replace("SET LOCAL ROLE unified_owner;", "")
    for role in ("unified_owner", "itsp_app", "shop_app"):
        script = script.replace(f" TO {role};", " TO CURRENT_USER;")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA unified")
        conn.exec_driver_sql("CREATE SCHEMA shop")
        conn.exec_driver_sql("""
            CREATE TABLE shop.users (
                id uuid PRIMARY KEY, username varchar(64) UNIQUE NOT NULL,
                password_hash text NOT NULL, display_name varchar(100) NOT NULL,
                role varchar(16) NOT NULL, active boolean NOT NULL,
                can_view_purchase boolean NOT NULL, created_at timestamptz NOT NULL
            );
            CREATE TABLE shop.auth_session (user_id uuid NOT NULL);
            CREATE TABLE shop.audit_log (
                id uuid PRIMARY KEY, actor_id uuid, action text, entity text, entity_id uuid,
                detail jsonb, created_at timestamptz
            );
            CREATE TABLE shop.manual_research_request (
                request_id uuid PRIMARY KEY, actor_id uuid, status text
            );
            CREATE TABLE shop.agent_job (
                id uuid PRIMARY KEY, manual_request_id uuid, status text, error text,
                finished_at timestamptz, lease_token uuid, locked_until timestamptz, updated_at timestamptz
            );
            CREATE TABLE shop.agent_run (
                job_id uuid, status text, error text, finished_at timestamptz
            );
        """)
        conn.exec_driver_sql(script.replace("BEGIN;", "").replace("COMMIT;", ""))
    try:
        db.add_all([
            SysUser(username=name, role=role, password_hash=auth.hash_password(PASSWORD))
            for name, role in (("chief", "admin"), ("member", "readonly"), ("other", "readonly"))
        ])
        db.commit()
        app = FastAPI()
        app.include_router(auth.router, prefix="/api")
        app.include_router(unified.router, prefix="/api")
        yield app
    finally:
        db.rollback()
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA unified CASCADE")
            conn.exec_driver_sql("DROP SCHEMA shop CASCADE")


def login(site, username):
    client = TestClient(site, base_url="https://testserver")
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    cookie = response.headers["set-cookie"].lower()
    assert all(item in cookie for item in ("httponly", "path=/", "secure", "samesite=lax"))
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    return client


def person(admin, username="member"):
    rows = admin.get(PEOPLE).json()["people"]
    return next(row for row in rows if row["username"] == username)


def update(admin, row, **values):
    body = {
        "itsp": True, "shop": True, "version": row["version"],
        "shop_user_id": row["shop_user"]["id"] if row["shop_user"] else None,
        "shop_role": "user", "can_view_purchase": False,
    }
    return admin.put(f"{PEOPLE}/{row['id']}", json=body | values)


def principal(db, client):
    digest = hashlib.sha256(client.cookies[COOKIE].encode()).hexdigest()
    return db.scalar(text("SELECT unified.shop_principal(:digest)"), {"digest": digest})


def test_no_ambient_access_or_shared_or_unregistered_login(site, db):
    client = TestClient(site)
    response = client.post("/api/auth/login", json={
        "username": "admin", "password": get_settings().admin_password,
    })
    assert response.status_code == 401
    for params in ({"authn": "sys_user"}, {"authn": "shared"}, {"fallback": True}):
        forged = auth._make_token("admin", "chief", None, **params)[0]
        client.headers["Authorization"] = f"Bearer {forged}"
        assert client.get(PEOPLE).status_code == 401
    user = login(site, "member")
    member_id = db.scalar(select(SysUser.id).where(SysUser.username == "member"))
    assert user.get(ME).json() == {
        "id": member_id,
        "itsp": True, "shop": True, "shop_admin": False, "manage": False,
    }
    assert user.get(PEOPLE).status_code == 403
    member_shop_id = principal(db, user)
    assert member_shop_id is not None
    assert db.execute(
        text("SELECT role, can_view_purchase FROM shop.users WHERE id = :id"),
        {"id": member_shop_id},
    ).one() == ("user", False)
    admin = login(site, "chief")
    revoked = update(admin, person(admin), shop=False)
    assert revoked.status_code == 200, revoked.text
    relogin = login(site, "member")
    assert relogin.get(ME).json()["shop"] is False
    assert principal(db, relogin) is None


def test_shop_only_password_rotation_and_logout(site, db):
    admin = login(site, "chief")
    old = login(site, "member")
    target = person(admin)
    result = update(admin, target, itsp=False, shop_role="admin")
    assert result.status_code == 200, result.text
    assert update(admin, target).status_code == 409
    assert old.get(ME).status_code == 401
    assert principal(db, old) is None
    user = login(site, "member")
    assert user.get(ME).json() == {
        "id": target["id"], "itsp": False, "shop": True, "shop_admin": True, "manage": False,
    }
    assert user.get("/api/auth/session-permissions").status_code == 403
    assert user.get(PEOPLE).status_code == 403
    assert str(principal(db, user)) == result.json()["shop_user"]["id"]
    assert update(admin, result.json(), shop=False).status_code == 409
    another = login(site, "member")
    bearer, cookie = user.headers["Authorization"], user.cookies[COOKIE]
    changed = user.post("/api/auth/change-password", json={
        "current_password": PASSWORD, "new_password": "other-password",
    })
    assert changed.status_code == 200, changed.text
    assert another.get(ME).status_code == 401 and principal(db, another) is None
    assert user.cookies[COOKIE] != cookie
    assert user.get(ME).status_code == 401
    user.headers["Authorization"] = "Bearer " + changed.json()["token"]
    assert user.headers["Authorization"] != bearer
    assert user.get(ME).status_code == 200 and principal(db, user)
    cookie = user.cookies[COOKIE]
    signed_out = user.post("/api/unified/logout")
    assert signed_out.status_code == 204 and "set-cookie" not in signed_out.headers
    assert user.cookies[COOKIE] == cookie
    assert user.get(ME).status_code == 401 and principal(db, user) is None


def test_explicit_mapping_machine_and_module_guards(site, db):
    previous_id, machine_id = uuid4(), uuid4()
    db.execute(text("""
        INSERT INTO shop.users VALUES
          (:previous, 'member', 'secret-hash', '原账号', 'user', true, false, now()),
          (:machine, 'itsp-catalog', '!', '机器', 'user', false, false, now())
    """), {"previous": previous_id, "machine": machine_id})
    db.commit()
    admin = login(site, "chief")
    target = person(admin)
    page = admin.get(PEOPLE)
    assert "secret-hash" not in page.text
    assert [row["id"] for row in page.json()["available"]] == [str(previous_id)]
    assert update(admin, target, shop_user_id=str(machine_id)).status_code == 409
    assert update(admin, target).status_code == 409
    assert update(admin, target, itsp=False, shop=False).status_code == 422
    assert update(admin, person(admin, "chief"), itsp=False).status_code == 409
    result = update(admin, target, shop_user_id=str(previous_id), can_view_purchase=True)
    assert result.status_code == 200, result.text
    assert update(admin, person(admin, "other"), shop_user_id=str(previous_id)).status_code == 409
    assert update(admin, result.json(), shop_user_id=None).status_code == 409
    user = login(site, "member")
    assert principal(db, user) == previous_id
    assert update(admin, result.json(), shop=False).status_code == 200
    assert principal(db, user) is None and user.get(ME).status_code == 401
    row = person(admin)
    assert not row["shop"] and not row["shop_user"]["can_view_purchase"]
    assert row["itsp"] and row["shop_user"]["id"] == str(previous_id)
    assert len(db.scalars(select(SysAuditLog).where(
        SysAuditLog.action == "unified_membership"
    )).all()) == 2


def test_session_pairing_expiry_and_global_disable(site, db):
    admin = login(site, "chief")
    target = person(admin)
    assert update(admin, target).status_code == 200
    first, second = login(site, "member"), login(site, "member")
    assert first.headers["Authorization"] != second.headers["Authorization"]
    assert first.cookies[COOKIE] != second.cookies[COOKIE]
    assert TestClient(site).get(ME, headers=first.headers).status_code == 401
    assert first.get(ME, headers=second.headers).status_code == 401
    db.execute(text("UPDATE unified.sessions SET expires_at = now() - interval '1 minute'"))
    db.commit()
    assert first.get(ME).status_code == 401 and principal(db, first) is None
    fresh = login(site, "member")
    db.execute(text("UPDATE sys_user SET is_active = false WHERE id = :id"), {"id": target["id"]})
    db.commit()
    assert fresh.get(ME).status_code == 401 and principal(db, fresh) is None


def test_http_cookie_and_preauth_change(site, db):
    client = TestClient(site)
    response = client.post("/api/auth/login", json={
        "username": "chief", "password": PASSWORD,
    }, headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 200
    assert "secure" not in response.headers["set-cookie"].lower().split("; ")[1:]
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    assert client.get(ME).json()["manage"]
    changed = client.post("/api/auth/change-password-unauth", json={
        "username": "chief", "current_password": PASSWORD, "new_password": "other-password",
    })
    assert changed.json() == {"changed": True}
    assert client.get(ME).status_code == 401
    assert principal(db, client) is None


def test_different_sessions_revoke_independently(site, db):
    admin = login(site, "chief")
    assert update(admin, person(admin)).status_code == 200
    first, second = login(site, "member"), login(site, "member")
    assert first.post("/api/unified/logout").status_code == 204
    assert first.get(ME).status_code == 401
    assert second.get(ME).status_code == 200
    assert principal(db, second)


def test_racing_admins_cannot_drop_both_shop_admins(site, db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    chief = login(site, "chief")
    assert update(chief, person(chief), shop_role="admin").status_code == 200
    assert update(chief, person(chief, "other"), shop_role="admin").status_code == 200
    clients = [login(site, "chief"), login(site, "chief")]
    targets = [person(chief, name) for name in ("member", "other")]
    start = Barrier(2)

    def disable(pair):
        client, target = pair
        start.wait(timeout=5)
        return update(client, target, shop=False).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(disable, zip(clients, targets)))
    assert sorted(outcomes) == [200, 409]
    assert db.scalar(text("SELECT count(*) FROM shop.users WHERE active AND role = 'admin'")) == 1


def test_bootstrap_only_without_a_named_itsp_admin(site, db):
    from app import permissions, seed_users
    from app.services.unified_admin import create_admin

    with pytest.raises(SystemExit, match="统一"):
        seed_users.main()
    with pytest.raises(ValueError, match="已有"):
        create_admin(db, "new-chief", "陈经理", PASSWORD)
    db.rollback()
    db.execute(text("UPDATE sys_user SET is_active = false WHERE role = 'admin'"))
    db.commit()
    with pytest.raises(ValueError, match="已存在"):
        create_admin(db, "other", "陈经理", PASSWORD)
    db.rollback()
    with pytest.raises(ValueError, match="实名"):
        create_admin(db, "boss", "陈经理", PASSWORD)
    create_admin(db, "new-chief", "陈经理", PASSWORD)
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM shop.users")) == 0
    access = login(site, "new-chief").get(ME).json()
    assert access["manage"] and access["shop"] and not access["shop_admin"]
    created = db.get(SysUser, access["id"])
    assert created.role == created.template_code == "admin"
    assert created.template_version >= 1 and created.perm_overrides is None
    assert created.permissions == permissions.effective_for_user(created)
    row = db.scalar(select(SysAuditLog).where(SysAuditLog.action == "unified_bootstrap"))
    assert row.entity_id == access["id"] and PASSWORD not in str(row.after_json)
    assert db.scalar(text("SELECT count(*) FROM shop.users")) == 1


def test_bootstrap_unavailable_in_standalone_mode(db, monkeypatch):
    from app.services.unified_admin import create_admin

    monkeypatch.setattr(get_settings(), "unified_mode", False)
    with pytest.raises(ValueError, match="统一"):
        create_admin(db, "new-chief", "陈经理", PASSWORD)


@pytest.mark.parametrize("action", ["disable", "delete", "revoke"])
def test_deactivation_is_atomic_with_shop_research_and_grants(site, db, action):
    from app.api import accounts

    site.include_router(accounts.router, prefix="/api")
    admin = login(site, "chief")
    row = update(admin, person(admin), can_view_purchase=True).json()
    actor = row["shop_user"]["id"]
    member = login(site, "member")
    for state in ("queued", "running", "done"):
        args = {"actor": actor, "request": uuid4(), "job": uuid4(), "state": state}
        db.execute(text("""
            INSERT INTO shop.manual_research_request VALUES (:request, :actor, :state)
        """), args)
        db.execute(text("""
            INSERT INTO shop.agent_job
                (id, manual_request_id, status, lease_token, locked_until)
            VALUES (:job, :request, :state, gen_random_uuid(), now())
        """), args)
        if state != "queued":
            for status in (["waiting_cloud", "running", "failed"] if state == "running" else ["done"]):
                db.execute(text("""
                    INSERT INTO shop.agent_run (job_id, status) VALUES (:job, :run)
                """), {**args, "run": status})
    db.execute(text("INSERT INTO shop.auth_session VALUES (:id)"), {"id": actor})
    db.commit()
    path = "/api/accounts/member"
    if action == "delete":
        response = admin.delete(path)
    elif action == "disable":
        response = admin.put(path + "/active", json={"is_active": False})
    else:
        response = update(admin, row, shop=False)
    assert response.status_code == 200, response.text
    assert principal(db, member) is None
    assert not db.scalar(text(
        "SELECT EXISTS(SELECT FROM unified.active_shop_users WHERE id = CAST(:actor AS uuid))"
    ), {"actor": actor})
    assert db.execute(text(
        "SELECT active, can_view_purchase FROM shop.users WHERE id = CAST(:actor AS uuid)"
    ), {"actor": actor}).one() == (False, False)
    assert not db.scalar(text("SELECT count(*) FROM shop.auth_session"))
    chief_shop_id = person(admin, "chief")["shop_user"]["id"]
    assert db.scalar(text("""
        SELECT count(*) FROM shop.audit_log WHERE action='user.purchase_revoke'
          AND detail->>'reason'='deactivated' AND detail->>'itsp_operator'='chief'
          AND actor_id = CAST(:chief AS uuid)
    """), {"chief": chief_shop_id}) == 1
    if action == "delete":
        assert admin.post(path + "/restore").status_code == 200
    if action == "revoke":
        assert update(admin, person(admin)).status_code == 200
    else:
        assert admin.put(path + "/active", json={"is_active": True}).status_code == 200
    assert db.execute(text(
        "SELECT active, can_view_purchase FROM shop.users WHERE id = CAST(:actor AS uuid)"
    ), {"actor": actor}).one() == (True, False)
    assert db.scalar(text(
        "SELECT EXISTS(SELECT FROM unified.active_shop_users WHERE id = CAST(:actor AS uuid))"
    ), {"actor": actor})
    assert db.scalar(text("""
        SELECT count(*) FROM shop.agent_job j JOIN shop.manual_research_request r
          ON j.manual_request_id = r.request_id
        WHERE j.status='cancelled' AND r.status='cancelled' AND j.lease_token IS NULL
          AND j.finished_at IS NOT NULL AND j.locked_until IS NULL AND j.error IS NOT NULL
    """)) == 2
    assert sorted(db.scalars(text("SELECT status FROM shop.agent_run"))) == [
        "done", "expired", "expired", "failed",
    ]
    assert principal(db, member) is None
    assert str(principal(db, login(site, "member"))) == actor


def test_inactive_user_preconfigured_and_renamed(site, db):
    from app.api import accounts

    site.include_router(accounts.router, prefix="/api")
    admin = login(site, "chief")
    path = "/api/accounts/member"
    assert admin.put(path + "/active", json={"is_active": False}).status_code == 200
    old_id = uuid4()
    db.execute(text("""
        INSERT INTO shop.users VALUES (:id, 'original', '!', '旧名称', 'user', true, true, now())
    """), {"id": old_id})
    job = uuid4()
    db.execute(text("""
        INSERT INTO shop.manual_research_request VALUES (:id, :actor, 'running')
    """), {"id": job, "actor": old_id})
    db.execute(text("""
        INSERT INTO shop.agent_job (id, manual_request_id, status) VALUES (:id, :id, 'running')
    """), {"id": job})
    db.commit()
    target = person(admin)
    assert update(admin, target, itsp=False, can_view_purchase=True).status_code == 422
    assert update(admin, target, itsp=False, shop_user_id=str(old_id)).status_code == 409
    row = update(admin, target, itsp=False, shop_user_id=str(old_id), can_view_purchase=True).json()
    assert row["pending"] and row["shop"] and not row["itsp"] and row["shop_user"]["active"]
    assert not db.scalar(text(
        "SELECT count(*) FROM unified.active_shop_users WHERE id = :id"
    ), {"id": old_id})
    assert db.scalar(text(
        "SELECT can_view_purchase FROM shop.users WHERE id = :id"
    ), {"id": old_id})
    assert update(admin, row, shop=False).status_code == 409
    assert admin.put(path, json={"display_name": "陈经理"}).status_code == 200
    assert admin.put(path + "/active", json={"is_active": True}).status_code == 200
    assert not person(admin)["pending"]
    assert db.scalar(text("SELECT status FROM shop.agent_job")) == "running"
    assert db.scalar(text(
        "SELECT can_view_purchase FROM shop.users WHERE id = :id"
    ), {"id": old_id})
    assert not db.scalar(text("SELECT count(*) FROM shop.audit_log"))
    assert db.execute(text(
        "SELECT id, username, display_name, active FROM shop.users WHERE id = :id"
    ), {"id": old_id}).one() == (old_id, "original", "陈经理", True)
    member = login(site, "member")
    assert principal(db, member) == old_id and not member.get(ME).json()["itsp"]


def test_inactive_binding_requires_confirmation_and_separate_enable(site, db, monkeypatch):
    previous, bridge = uuid4(), uuid4()
    monkeypatch.setattr(get_settings(), "nocodb_bridge_actor_id", bridge)
    db.execute(text("""
        INSERT INTO shop.users VALUES
            (:previous, 'previous', '!', '离职', 'user', false, true, now()),
            (:bridge, 'custom-bridge', '!', '桥接', 'admin', true, false, now())
    """), {"previous": previous, "bridge": bridge})
    db.commit()
    admin = login(site, "chief")
    available = admin.get(PEOPLE).json()["available"]
    assert [u["id"] for u in available] == [str(previous)]
    target = person(admin)
    assert update(admin, target, shop_user_id=str(bridge)).status_code == 409
    assert update(admin, target, shop_user_id=str(previous)).status_code == 409
    args = {"shop_user_id": str(previous), "shop": False}
    assert update(admin, target, **args).status_code in (409, 422)
    bound = update(admin, target, **args, confirm_inactive=True)
    assert bound.status_code == 200, bound.text
    row = bound.json()
    assert not row["shop"] and not row["shop_user"]["active"]
    assert not row["shop_user"]["can_view_purchase"]
    assert update(admin, row).status_code == 200
    assert principal(db, login(site, "member")) == previous


def test_stale_logout_does_not_clear_new_cookie(site, db):
    admin = login(site, "chief")
    assert update(admin, person(admin)).status_code == 200
    first, second = login(site, "member"), login(site, "member")
    late = second.post("/api/unified/logout", headers=first.headers)
    assert late.status_code == 204 and "set-cookie" not in late.headers
    assert principal(db, first) is None and principal(db, second) is not None
    assert first.post("/api/unified/logout").status_code == 401


def test_shared_seeded_admin_cannot_manage_people_or_block_bootstrap(site, db):
    from app.api import accounts, role_templates
    from app.services.unified_admin import create_admin

    site.include_router(accounts.router, prefix="/api")
    site.include_router(role_templates.router, prefix="/api")
    db.execute(text("UPDATE sys_user SET is_active = false WHERE username = 'chief'"))
    db.add(SysUser(username="boss", role="admin", password_hash=auth.hash_password(PASSWORD)))
    db.commit()
    legacy = login(site, "boss")
    assert legacy.get(ME).json()["itsp"] and not legacy.get(ME).json()["manage"]
    assert legacy.get("/api/auth/session-permissions").status_code == 200
    assert legacy.get(PEOPLE).status_code == 403
    assert legacy.get("/api/accounts").status_code == 403
    assert legacy.put("/api/accounts/member/password", json={"password": "new-choice"}).status_code == 403
    assert legacy.get("/api/role-templates").status_code == 403
    assert legacy.post("/api/role-templates", json={
        "code": "new-role", "name": "测试", "base_role": "readonly", "permissions": {},
    }).status_code == 403
    create_admin(db, "new-chief", "新主管", PASSWORD)
    db.commit()
    admin = login(site, "new-chief")
    assert admin.get(ME).json()["manage"] and accounts._active_admin_count(db) == 1
    assert "boss" not in {p["username"] for p in admin.get(PEOPLE).json()["people"]}
    boss_id = db.scalar(select(SysUser.id).where(SysUser.username == "boss"))
    assert update(admin, {"id": boss_id, "shop_user": None, "version": 0}).status_code == 403
    assert db.scalar(text("SELECT count(*) FROM shop.users")) == 1


def test_builtin_admin_unlocked_and_default_shop_provisioning(site, db):
    from app.api import accounts, role_templates

    site.include_router(accounts.router, prefix="/api")
    site.include_router(role_templates.router, prefix="/api")
    admin_shop_id = uuid4()
    db.execute(text("""
        INSERT INTO shop.users VALUES
          (:id, 'admin', '!', '商城管理员', 'admin', true, false, now())
    """), {"id": admin_shop_id})
    db.add(SysUser(username="admin", role="admin", password_hash=auth.hash_password(PASSWORD)))
    db.commit()
    admin = login(site, "admin")
    me = admin.get(ME).json()
    assert me["itsp"] and me["shop"] and me["shop_admin"] and me["manage"]
    assert principal(db, admin) == admin_shop_id
    assert admin.get(PEOPLE).status_code == 200
    assert admin.get("/api/accounts").status_code == 200
    assert admin.get("/api/role-templates").status_code == 200
    created = admin.post("/api/accounts", json={
        "username": "staff01", "password": PASSWORD, "role": "readonly", "display_name": "新员工",
    })
    assert created.status_code == 201, created.text
    staff_row = person(admin, "staff01")
    assert staff_row["itsp"] and staff_row["shop"] and staff_row["shop_user"]["role"] == "user"
    staff = login(site, "staff01")
    assert str(principal(db, staff)) == staff_row["shop_user"]["id"]
    assert staff.get(ME).json()["shop"] and not staff.get(ME).json()["shop_admin"]


def test_deactivation_rolls_back_if_audit_fails(site, db):
    from app.api import accounts
    from sqlalchemy.exc import IntegrityError

    site.include_router(accounts.router, prefix="/api")
    admin = login(site, "chief")
    assert update(admin, person(admin), can_view_purchase=True).status_code == 200
    user = login(site, "member")
    db.execute(text("""
        ALTER TABLE shop.audit_log ADD CONSTRAINT simulate_failure
        CHECK (action <> 'user.purchase_revoke')
    """))
    db.commit()
    with pytest.raises(IntegrityError):
        admin.put("/api/accounts/member/active", json={"is_active": False})
    assert person(admin)["is_active"] and principal(db, user)
    assert db.execute(text(
        "SELECT active, can_view_purchase FROM shop.users WHERE username = 'member'"
    )).one() == (True, True)
    assert not db.scalar(text("SELECT count(*) FROM sys_audit_log WHERE action='account_set_active'"))
