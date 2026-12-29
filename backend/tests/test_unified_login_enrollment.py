"""D-0088 一次性存量登记。仅用合成账号验证切换和排除边界。"""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app import auth, permissions
from app.api.accounts import _acct_snapshot
from app.models.system import SysAccessLog, SysAuditLog, SysUser
from tests import test_unified_identity as identity
from tests.test_unified_identity import ME, PASSWORD
from tests.unified_login_fixtures import (
    CUTOVER,
    SHOP_PASSWORD,
    attempt,
    install,
    old_pair,
    signed_in,
    transition,
)

site = identity.site


def exclusion_counts(db):
    return dict(db.execute(text("SELECT reason, total FROM unified.login_transition_exclusions")).all())


def test_keep_main_if_either_login_record_or_explicit_change_since_cutover(site, db):
    # 最后登录时间和安全日志可能有一侧缺失，不能仅以内表其中一项为准。
    by_time = old_pair(db)
    by_log = old_pair(db, username="other", display="何示例")
    reset = old_pair(db, username="reset", display="杨示例")
    changed = old_pair(db, username="changed", display="李示例")
    candidate = old_pair(db, username="candidate", display="华示例")
    db.get(SysUser, by_time.uid).last_login_at = CUTOVER
    for pair, action, at in (
        (by_log, "login_success", CUTOVER),
        (candidate, "login_failed", CUTOVER),
        (candidate, "login_success", CUTOVER - timedelta(seconds=1)),
    ):
        db.add(SysAccessLog(username=pair.username, action=action, created_at=at, resource="auth"))
    for pair, action in ((reset, "account_reset_password"), (changed, "account_change_password")):
        db.add(SysAuditLog(entity_type="sys_user", entity_id=pair.uid, action=action,
                           operated_by="fixture", operated_at=CUTOVER))
    db.commit()
    install(db)
    install(db)
    for pair in (by_time, by_log, reset, changed):
        assert transition(db, pair) == ("main", True, True, False)
        assert attempt(site, pair, SHOP_PASSWORD) == 401
        assert signed_in(site, pair).get(ME).json()["login_notice"]
    assert transition(db, candidate) == (None, False, False, False)
    assert attempt(site, candidate, SHOP_PASSWORD) == 200


@pytest.mark.parametrize("action", ["account_update", "account_bulk_update", "account_template_sync"])
def test_access_revoked_before_enrollment_keeps_main_only_and_preserves_denial(site, db, action):
    """两人均未在统一入口登录过，只有切换后的撤权阻止旧密码参与首登。"""
    recent = old_pair(db)
    historic = old_pair(db, username="other", display="何示例")
    key = permissions.INVENTORY_ANALYTICS_PAGE
    for pair, at in ((recent, CUTOVER), (historic, CUTOVER - timedelta(seconds=1))):
        user = db.get(SysUser, pair.uid)
        user.template_code = "readonly"
        user.template_version = 1
        user.template_perms = {key: True}
        before = _acct_snapshot(user)
        if action == "account_template_sync":
            user.template_version = 2
            user.template_perms = {key: False}
        else:
            user.perm_overrides = {key: False}
        user.token_version += 1
        db.add(SysAuditLog(entity_type="sys_user", entity_id=user.id, action=action,
                           before_json=before, after_json=_acct_snapshot(user),
                           operated_by="fixture", operated_at=at))
    db.commit()
    install(db)
    install(db)
    assert transition(db, recent) == ("main", True, True, False)
    assert attempt(site, recent, SHOP_PASSWORD) == 401
    retained = signed_in(site, recent)
    assert retained.get(ME).json()["login_notice"] is True
    assert transition(db, historic) == (None, False, False, False)
    chosen = signed_in(site, historic, SHOP_PASSWORD)
    for client in (retained, chosen):
        assert client.get("/api/auth/session-permissions").json()[key] is False


def test_nonpersonal_names_and_ambiguous_identities_do_not_enter_the_batch(site, db):
    excluded = [
        old_pair(db, username="admin", display="管理样本"),
        old_pair(db, username="boss", display="保留样本"),
        old_pair(db, username="itsp-catalog", display="同步样本"),
        old_pair(db, username="admin_t1", display="测试样本"),
        old_pair(db, username="tester", display="内测-甲"),
        old_pair(db, username="empty", display="  "),
        old_pair(db, username="typo", display="黄一", shop_name="黄乙"),
        old_pair(db, username="alias", display="李甲", shop_username="shop_alias"),
        old_pair(db, username="same", display="同名甲"),
        old_pair(db, username="duplicate", display="同名乙"),
        old_pair(db, username="ambiguous", display="同名丙"),
    ]
    db.scalar(select(SysUser).where(SysUser.username == "chief")).display_name = " 同名甲 "
    # 商城独立账号姓名重复或登录名仅大小写不同，均不能按绑定顺序选择。
    for username, display in (("orphan", " 同名乙 "), ("AMBIGUOUS", "异名丁")):
        db.execute(text("""
            INSERT INTO shop.users(id,username,password_hash,display_name,role,
                                   active,can_view_purchase,created_at)
            VALUES (:id,:username,'!',:name,'user',true,false,:created)
        """), {"id": uuid4(), "username": username, "name": display, "created": CUTOVER})
    db.commit()
    install(db)
    assert not db.scalar(text("SELECT EXISTS(SELECT FROM unified.login_transition)"))
    assert exclusion_counts(db) == {
        "new_shop": 2, "nonpersonal": 5, "name_mismatch": 2, "login_mismatch": 1, "ambiguous": 3,
    }
    for pair in excluded:
        assert attempt(site, pair, SHOP_PASSWORD) == 401
        assert db.scalar(text("SELECT count(*) FROM shop.auth_session WHERE user_id=:id"),
                         {"id": pair.sid}) == 1
    assert "login_notice" not in signed_in(site, excluded[6]).get(ME).json()


def test_inactive_shop_only_unbound_and_new_accounts_keep_their_prior_scope(site, db):
    cases = [
        ("itsp_off", "UPDATE unified.memberships SET itsp=false WHERE user_id=:uid"),
        ("shop_off", "UPDATE unified.memberships SET shop=false WHERE user_id=:uid"),
        ("pending", "UPDATE unified.memberships SET pending=true WHERE user_id=:uid"),
        ("no_link", "DELETE FROM unified.memberships WHERE user_id=:uid"),
        ("deleted", "UPDATE public.sys_user SET deleted_at=:at WHERE id=:uid"),
        ("disabled", "UPDATE public.sys_user SET is_active=false WHERE id=:uid"),
        ("former", "UPDATE shop.users SET active=false WHERE id=:sid"),
        ("new_main", "UPDATE public.sys_user SET created_at=:at WHERE id=:uid"),
        ("new_shop", "UPDATE shop.users SET created_at=:at WHERE id=:sid"),
        ("placeholder", "UPDATE shop.users SET password_hash='!' WHERE id=:sid"),
    ]
    records = {}
    for n, (username, statement) in enumerate(cases):
        pair = old_pair(db, username=username, display=f"例外{n}")
        db.execute(text(statement), {"at": CUTOVER, "uid": pair.uid, "sid": pair.sid})
        records[username] = pair
    db.commit()
    install(db)
    assert exclusion_counts(db) == {
        "module_restricted": 3, "unbound": 1, "inactive": 3,
        "new_main": 1, "new_shop": 1, "no_legacy_password": 1,
    }
    for pair in records.values():
        assert transition(db, pair) is None
        assert attempt(site, pair, SHOP_PASSWORD) == 401
    shop_only = signed_in(site, records["itsp_off"])
    assert shop_only.get(ME).json() == {
        "id": records["itsp_off"].uid, "itsp": False, "shop": True, "manage": False,
        "shop_admin": False,
    }
    assert shop_only.get("/api/auth/session-permissions").status_code == 403
    assert signed_in(site, records["shop_off"]).get(ME).json()["shop"] is False
    assert attempt(site, records["disabled"], PASSWORD) == 401
    assert attempt(site, records["deleted"], PASSWORD) == 401
    assert not db.scalar(text("SELECT EXISTS(SELECT FROM unified.memberships WHERE user_id=:uid)"),
                         {"uid": records["no_link"].uid})


def test_empty_first_batch_stays_sealed_when_an_old_pair_is_bound_later(site, db):
    install(db)
    later = old_pair(db)
    old_pair(db, username="admin", display="封存后例外")
    install(db)
    assert exclusion_counts(db) == {}
    assert transition(db, later) is None
    assert attempt(site, later, SHOP_PASSWORD) == 401
    assert "login_notice" not in signed_in(site, later).get(ME).json()


@pytest.mark.parametrize("domain", ["main_name", "shop_alias"])
def test_temporary_ambiguity_permanently_retires_the_pending_choice(site, db, domain):
    pair = old_pair(db)
    other = old_pair(db, username="other", display="周样本")
    install(db)
    assert transition(db, pair) == (None, False, False, False)
    if domain == "main_name":
        for name in (" 陈示例 ", "周样本"):
            db.get(SysUser, other.uid).display_name = name
            db.commit()
    else:
        for login in (pair.username.upper(), other.username):
            db.execute(text("UPDATE shop.users SET username=:name WHERE id=:sid"),
                       {"name": login, "sid": other.sid})
            db.commit()
    install(db)
    assert transition(db, pair) == (None, True, False, False)
    assert attempt(site, pair, SHOP_PASSWORD) == 401
    assert attempt(site, pair, PASSWORD) == 200


@pytest.mark.parametrize("change", ["version", "reset", "member", "shop", "rebind", "name"])
def test_revoking_or_changing_identity_cannot_resurrect_a_legacy_password(site, db, change):
    pair = old_pair(db)
    install(db)
    assert transition(db, pair) == (None, False, False, False)
    if change == "version":
        db.get(SysUser, pair.uid).token_version += 1
    elif change == "reset":
        db.get(SysUser, pair.uid).password_hash = auth.hash_password("reset-synthetic-password")
    elif change == "member":
        for value in (False, True):
            db.execute(text("UPDATE unified.memberships SET shop=:ok WHERE user_id=:uid"),
                       {"uid": pair.uid, "ok": value})
    elif change == "shop":
        for value in (False, True):
            db.execute(text("UPDATE shop.users SET active=:ok WHERE id=:sid"),
                       {"sid": pair.sid, "ok": value})
    elif change == "rebind":
        db.execute(text("DELETE FROM unified.memberships WHERE user_id=:uid"), {"uid": pair.uid})
        db.execute(text("""
            INSERT INTO unified.memberships(user_id,shop_user_id,itsp,shop)
            VALUES (:uid,:sid,true,true)
        """), {"uid": pair.uid, "sid": pair.sid})
    else:
        db.get(SysUser, pair.uid).display_name = "另一个人员"
    db.commit()
    install(db)
    assert transition(db, pair) == (None, True, False, False)
    assert db.scalar(text("""
        SELECT revoked_at IS NOT NULL FROM unified.login_transition WHERE user_id=:uid
    """), {"uid": pair.uid})
    assert attempt(site, pair, SHOP_PASSWORD) == 401
    expected = "reset-synthetic-password" if change == "reset" else PASSWORD
    assert "login_notice" not in signed_in(site, pair, expected).get(ME).json()
