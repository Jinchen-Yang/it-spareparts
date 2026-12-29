"""D-0085。用独占空库验证原商城 UUID、模块资格与各自角色的边界。"""

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.models.system import SysUser
from app.services import unified_identity
from tests import test_unified_identity as identity
from tests.test_unified_identity import ME, PEOPLE, login, person, principal, update

site = identity.site


def legacy_shop(db, name, *, role="user", purchase=False, active=True):
    shop_id = uuid4()
    db.execute(text("""
        INSERT INTO shop.users(id, username, password_hash, display_name,
                               role, active, can_view_purchase, created_at)
        VALUES (:id, :name, '!', '同名样本', :role, :active, :purchase, now())
    """), {"id": shop_id, "name": name, "role": role, "active": active, "purchase": purchase})
    db.commit()
    return shop_id


def shop_grants(db, shop_id):
    return db.execute(text("""
        SELECT role, can_view_purchase, active FROM shop.users WHERE id = :id
    """), {"id": shop_id}).one()


@pytest.mark.parametrize(("username", "purchase", "manage"), [
    ("chief", False, True),
    ("member", True, False),
])
def test_matching_ordinary_shop_account_keeps_its_own_grants(site, db, username, purchase, manage):
    """主站管理员也可以只是商城普通员工。已有采购授权与主站管理权独立。"""
    original = legacy_shop(db, username, purchase=purchase)
    client = login(site, username)
    modules = client.get(ME).json()
    assert modules["itsp"] and modules["shop"] and not modules["shop_admin"]
    assert modules["manage"] is manage
    assert client.get(PEOPLE).status_code == (200 if manage else 403)
    assert principal(db, client) == original
    assert shop_grants(db, original) == ("user", purchase, True)


def test_ambiguous_normalized_logins_use_uuid_order_and_require_manual_review(site, db):
    """记录现行选择行为。UUID 顺序无法证明谁是本人，这类配对应另行核对。"""
    lower_id, higher_id = sorted((uuid4(), uuid4()))
    # 先插入字面完全相同的普通账号，后插入 UUID 更小的另一条管理员记录。
    db.execute(text("""
        INSERT INTO shop.users(id, username, password_hash, display_name,
                               role, active, can_view_purchase, created_at)
        VALUES (:higher_id, 'member', '!', '甲', 'user', true, false, now()),
               (:lower_id, 'MEMBER', '!', '乙', 'admin', true, false, now())
    """), {"higher_id": higher_id, "lower_id": lower_id})
    db.commit()
    assert db.scalar(text("""
        SELECT count(*) FROM unified.shop_directory d
        WHERE d.active AND lower(btrim(d.username)) = 'member'
          AND NOT EXISTS (SELECT FROM unified.memberships m WHERE m.shop_user_id = d.id)
    """)) == 2

    client = login(site, "member")
    assert principal(db, client) == lower_id
    modules = client.get(ME).json()
    assert modules["shop_admin"] and not modules["manage"]
    assert db.scalars(text("SELECT shop_user_id FROM unified.memberships")).all() == [lower_id]
    assert shop_grants(db, higher_id) == ("user", False, True)


def test_shop_only_owner_keeps_the_uuid_when_namesake_signs_in(site, db):
    original = legacy_shop(db, "member", purchase=True)
    admin = login(site, "chief")
    result = update(admin, person(admin, "other"), itsp=False,
                    shop_user_id=str(original), can_view_purchase=True)
    assert result.status_code == 200, result.text
    owner = login(site, "other")
    namesake = login(site, "member")
    created = principal(db, namesake)
    assert created is not None and created != original
    assert shop_grants(db, created) == ("user", False, True)
    assert principal(db, owner) == original
    assert not owner.get(ME).json()["itsp"]
    assert owner.get("/api/auth/session-permissions").status_code == 403
    assert shop_grants(db, original) == ("user", True, True)


@pytest.mark.parametrize("excluded", ["inactive", "bridge"])
def test_unavailable_same_login_never_contributes_shop_grants(site, db, monkeypatch, excluded):
    active = excluded == "bridge"
    original = legacy_shop(db, "member", role="admin", active=active)
    if active:
        monkeypatch.setattr(get_settings(), "nocodb_bridge_actor_id", original)
    client = login(site, "member")
    created = principal(db, client)
    assert created is not None and created != original
    assert not client.get(ME).json()["shop_admin"]
    assert shop_grants(db, created) == ("user", False, True)
    assert shop_grants(db, original) == ("admin", False, active)


def test_explicit_typo_pair_takes_priority_even_after_shop_disable(site, db):
    """人工确认的历史身份应优先于另一个登录名恰好相同的候选。"""
    confirmed = legacy_shop(db, "memder", purchase=True)
    namesake = legacy_shop(db, "member", role="admin")
    admin = login(site, "chief")
    bound = update(admin, person(admin), shop_user_id=str(confirmed), can_view_purchase=True)
    assert bound.status_code == 200, bound.text
    member = login(site, "member")
    assert principal(db, member) == confirmed
    assert not member.get(ME).json()["shop_admin"]
    disabled = update(admin, bound.json(), shop=False)
    assert disabled.status_code == 200, disabled.text
    assert member.get(ME).status_code == 401
    relogin = login(site, "member")
    assert principal(db, relogin) is None
    assert not relogin.get(ME).json()["shop"]
    assert person(admin)["shop_user"]["id"] == str(confirmed)
    assert shop_grants(db, confirmed) == ("user", False, False)
    assert shop_grants(db, namesake) == ("admin", False, True)


def test_typo_found_after_default_provisioning_does_not_allow_silent_rebinding(site, db):
    original = legacy_shop(db, "memder", purchase=True)
    member = login(site, "member")
    created = principal(db, member)
    assert created is not None and created != original
    admin = login(site, "chief")
    attempt = update(admin, person(admin), shop_user_id=str(original), can_view_purchase=True)
    assert attempt.status_code == 409
    assert principal(db, login(site, "member")) == created
    assert shop_grants(db, created) == ("user", False, True)
    assert shop_grants(db, original) == ("user", True, True)


def test_reserved_logins_are_excluded_by_python_and_database(site, db):
    for name in ("boss", "itsp-catalog", "itsp-gallery-integration",
                 "itsp-follow-merge", "itsp-nocodb-bridge"):
        assert not unified_identity.is_personal_account(name)
        account = SysUser(username=name, role="readonly", password_hash="!")
        db.add(account)
        db.flush()
        unified_identity.ensure_default_shop_membership(db, account.id)
    assert db.scalar(text("SELECT count(*) FROM unified.memberships")) == 0
    assert db.scalar(text("SELECT count(*) FROM shop.users")) == 0
