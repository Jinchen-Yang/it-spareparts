"""D-0085：主站管理权限不得越过子公司账号边界。"""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import accounts, role_templates
from app.auth import verify_password
from app.config import get_settings
from app.models.system import SysAuditLog, SysUser
from app.services import unified_identity
from tests.test_unified_identity import login, person, principal, site, update  # noqa: F401


ADMIN = {"sub": "head", "role": "admin", "authn": "sys_user"}
MANAGER = {"sub": "clerk", "role": "readonly", "authn": "sys_user"}


@pytest.fixture()
def memberships(monkeypatch):
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    members = {}
    default = {"itsp": True, "shop": False, "shop_admin": False, "shop_user_id": None}
    monkeypatch.setattr(unified_identity, "membership", lambda db, user_id: members.get(user_id, default))
    monkeypatch.setattr(
        unified_identity,
        "ensure_default_shop_membership",
        lambda db, user_id, *, allow_privileged_bind=True: None,
    )
    return members


def _person(db, username="employee"):
    person = SysUser(username=username, role="readonly", template_code="readonly",
                     template_version=1, password_hash="unchanged")
    db.add(person)
    db.commit()
    return person


def _shop(*, itsp=True, enabled=True, admin=False):
    return {"itsp": itsp, "shop": enabled, "shop_user_id": uuid4(), "shop_admin": admin}


def test_create_inactive_from_first_commit(db, memberships):
    account = accounts.create_account(accounts.CreateAccount(
        username="newcomer", password="secret1", is_active=False), db, ADMIN)
    assert account["is_active"] is False
    assert db.scalar(select(SysUser.is_active)) is False
    assert db.scalar(select(SysAuditLog.after_json))["is_active"] is False


@pytest.mark.parametrize("enabled", [True, False])
def test_module_manager_cannot_control_even_suspended_shop_link(db, memberships, enabled):
    person = _person(db)
    memberships[person.id] = _shop(enabled=enabled)
    for operation, body in [
        (accounts.reset_password, accounts.PasswordReset(password="secret2")),
        (accounts.update_account, accounts.UpdateAccount(role="sales")),
        (accounts.update_account, accounts.UpdateAccount(salesperson_name="张三")),
        (accounts.update_account, accounts.UpdateAccount(display_name="张三")),
        (accounts.set_active, accounts.ActiveToggle(is_active=False)),
    ]:
        with pytest.raises(HTTPException) as denied:
            operation(person.username, body, db, MANAGER)
        assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        accounts.delete_account(person.username, db, MANAGER)
    assert denied.value.status_code == 403
    db.refresh(person)
    assert person.password_hash == "unchanged" and person.token_version == 0
    assert person.is_active and person.deleted_at is None
    assert db.scalar(select(SysAuditLog.id)) is None

    person.is_active = False
    person.deleted_at = datetime.now(timezone.utc)
    db.commit()
    with pytest.raises(HTTPException) as denied:
        accounts.restore_account(person.username, db, MANAGER)
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        accounts.set_active(person.username, accounts.ActiveToggle(is_active=True), db, MANAGER)
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as deleted:
        accounts.set_active(person.username, accounts.ActiveToggle(is_active=True), db, ADMIN)
    assert deleted.value.status_code == 400


def test_shop_only_requires_itsp_before_admin_promotion(db, memberships):
    person = _person(db)
    memberships[person.id] = _shop(itsp=False)
    with pytest.raises(HTTPException) as denied:
        accounts.update_account(person.username, accounts.UpdateAccount(role="admin"), db, ADMIN)
    assert denied.value.status_code == 400
    assert person.role == "readonly"
    accounts.reset_password(person.username, accounts.PasswordReset(password="secret2"), db, ADMIN)
    assert verify_password("secret2", person.password_hash) and person.token_version == 1
    memberships[person.id]["itsp"] = True
    accounts.update_account(person.username, accounts.UpdateAccount(role="admin"), db, ADMIN)
    assert person.role == "admin" and person.token_version == 2


def test_delegated_management_still_works_for_itsp_only(db, memberships):
    person = _person(db)
    accounts.reset_password(person.username, accounts.PasswordReset(password="secret2"), db, MANAGER)
    assert person.token_version == 1


@pytest.mark.parametrize("operation", ["bulk", "sync"])
def test_recheck_link_after_preview_before_applying_batch(db, memberships, operation):
    first, second = _person(db, "a"), _person(db, "b")
    if operation == "bulk":
        def apply(**kw):
            return accounts.bulk_update(accounts.BulkBody(
                usernames=["a", "b"], operation="apply_template", template_code="sales", **kw
            ), db, MANAGER)
    else:
        def apply(**kw):
            return role_templates.sync_template("readonly", role_templates.SyncBody(**kw), db, MANAGER)

    preview = apply()
    assert preview["affected"] == 2
    memberships[second.id] = _shop()
    with pytest.raises(HTTPException) as denied:
        apply(dry_run=False, fingerprint=preview["fingerprint"])
    assert denied.value.status_code in (400, 403)
    assert db.scalar(select(SysAuditLog.id)) is None
    assert first.role == second.role == "readonly"


def test_cannot_remove_last_shop_admin_via_global_account(db, memberships, monkeypatch):
    person = _person(db)
    memberships[person.id] = _shop(admin=True)

    def protect(session, user_id):
        assert session is db and user_id == person.id
        raise HTTPException(409, "最后一位电商管理员")

    monkeypatch.setattr(unified_identity, "guard_shop_admin_removal", protect)
    with pytest.raises(HTTPException) as blocked:
        accounts.set_active(person.username, accounts.ActiveToggle(is_active=False), db, ADMIN)
    assert blocked.value.status_code == 409
    with pytest.raises(HTTPException) as blocked:
        accounts.delete_account(person.username, db, ADMIN)
    assert blocked.value.status_code == 409
    db.refresh(person)
    assert person.is_active and person.deleted_at is None and person.token_version == 0


def test_real_delegated_account_and_shop_session(site, db):
    site.include_router(accounts.router, prefix="/api")
    admin = login(site, "chief")
    delegated = admin.put("/api/accounts/other", json={
        "overrides": {"page_accounts": True, "action_account_manage": True},
    })
    assert delegated.status_code == 200, delegated.text
    manager = login(site, "other")
    assert manager.put("/api/accounts/member", json={"display_name": "小陈"}).status_code == 200

    bound = update(admin, person(admin), itsp=False, shop_role="admin")
    assert bound.status_code == 200, bound.text
    member = login(site, "member")
    assert principal(db, member)
    path = "/api/accounts/member"
    new = {"password": "changed-secret"}
    assert manager.put(path + "/password", json=new).status_code == 403
    assert admin.put(path, json={"role": "admin"}).status_code == 400
    assert admin.put(path + "/active", json={"is_active": False}).status_code == 409
    assert admin.delete(path).status_code == 409
    assert principal(db, member)
    assert admin.put(path + "/password", json=new).status_code == 200
    assert principal(db, member) is None


def test_delegated_manager_create_does_not_hijack_privileged_shop_user(site, db):
    from sqlalchemy import text

    site.include_router(accounts.router, prefix="/api")
    shop_admin_id = uuid4()
    db.execute(text("""
        INSERT INTO shop.users VALUES
          (:id, 'vipshop', '!', '商城高管', 'admin', true, false, now())
    """), {"id": shop_admin_id})
    db.commit()
    admin = login(site, "chief")
    assert admin.put("/api/accounts/other", json={
        "overrides": {"page_accounts": True, "action_account_manage": True},
    }).status_code == 200
    manager = login(site, "other")
    created = manager.post("/api/accounts", json={
        "username": "vipshop", "password": "test-password", "role": "readonly",
    })
    assert created.status_code == 201, created.text
    row = person(admin, "vipshop")
    assert row["shop"] and row["shop_user"]["role"] == "user"
    assert row["shop_user"]["id"] != str(shop_admin_id)
