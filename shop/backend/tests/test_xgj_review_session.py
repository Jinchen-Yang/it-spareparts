"""核对平台商品期间，退出、改密或撤权不能再用原请求写结论。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import UUID

import pytest
import test_xgj_publish_review as review_cases
from sqlalchemy import event, select, text, update

from app.auth import SESSION_COOKIE, UNIFIED_COOKIE, csrf_for_token, hash_token
from app.cycle_sell_models import CycleSellListing
from app.models import AuditLog, AuthSession, User, now_utc
from app.xianguanjia_models import XgjPublishJob

pytestmark = pytest.mark.postgres
uncertain = review_cases.uncertain


def _during_read(scenario, change):
    admin, url, payload, provider, _ = scenario
    reading, resume = Event(), Event()

    def delayed(*_):
        reading.set()
        assert resume.wait(20)
        return provider.return_value

    provider.side_effect = delayed
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(admin.post, url, json=payload)
        try:
            assert reading.wait(10)
            change()
        finally:
            resume.set()
        response = pending.result(timeout=15)
    provider.assert_called_once_with("product/detail", {"product_id": 43})
    return response


def _assert_pending(scenario):
    _, _, payload, _, sessions = scenario
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        assert job.status == "failed"
        assert job.result == {"phase": "creating", "needs_review": True}
        assert listing.external_listing_id is None and listing.publish_status == "held"
        assert not session.scalar(select(AuditLog).where(AuditLog.action == "xgj.listing_review"))


@pytest.mark.parametrize(
    ("change", "status"),
    [("logout", 401), ("password", 401), ("expire", 401), ("disable", 409), ("demote", 409)],
)
def test_standalone_session_must_still_authorize_review(
    uncertain, login_client, users, change, status
):
    admin, _, _, _, sessions = uncertain
    actor = users["admin"].id
    other_login = login_client()

    def revoke():
        if change == "logout":
            assert admin.post("/api/auth/logout").status_code == 204
            # 同一管理员的另一个有效登录不能代替原登录。
            assert other_login.get("/api/auth/me").status_code == 200
        elif change == "password":
            reset = other_login.post(
                f"/api/users/{actor}/reset-password", json={"password": "new-password-123"}
            )
            assert reset.status_code == 204
        else:
            with sessions.begin() as session:
                if change == "expire":
                    session.execute(
                        update(AuthSession)
                        .where(AuthSession.token_hash == hash_token(admin.cookies[SESSION_COOKIE]))
                        .values(expires_at=now_utc() - timedelta(seconds=1))
                    )
                elif change == "disable":
                    session.get(User, actor).active = False
                else:
                    session.get(User, actor).role = "user"

    response = _during_read(uncertain, revoke)
    assert response.status_code == status, response.text
    _assert_pending(uncertain)


@pytest.fixture
def unified_review(uncertain, postgres_settings, postgres_database, users):
    """只在每例新建的测试 schema 模拟主站会话到商城 UUID 的数据库契约。"""
    admin, _, _, _, sessions = uncertain
    postgres_settings.unified_mode = True
    postgres_database.configure_inventory(postgres_settings)
    token = "review-unified-test"
    admin.cookies.set(UNIFIED_COOKIE, token)
    admin.headers["X-CSRF-Token"] = csrf_for_token(token)
    checks = []

    @event.listens_for(postgres_database.engine, "before_cursor_execute", retval=True)
    def isolated(conn, cursor, statement, params, context, many):
        name = "unified.shop_principal("
        if name in statement:
            checks.append(conn)
            statement = statement.replace(name, postgres_database.test_schema + ".shop_principal(")
        return statement, params

    with sessions.begin() as session:
        session.execute(text("CREATE TABLE review_logins (digest text PRIMARY KEY, actor uuid)"))
        session.execute(
            text("""
                CREATE FUNCTION shop_principal(text) RETURNS uuid LANGUAGE sql AS $$
                    SELECT actor FROM review_logins WHERE digest = $1
                $$
            """)
        )
        session.execute(
            text("INSERT INTO review_logins VALUES (:digest, :actor)"),
            {"digest": hash_token(token), "actor": users["admin"].id},
        )
    return checks


@pytest.mark.parametrize("change", ["logout", "different_admin", "unavailable"])
def test_unified_review_rechecks_session_without_standalone_fallback(
    uncertain, unified_review, users, change
):
    _, _, _, _, sessions = uncertain

    def revoke():
        with sessions.begin() as session:
            if change == "logout":
                session.execute(text("DELETE FROM review_logins"))
            elif change == "different_admin":
                another = session.get(User, users["staff"].id)
                another.role = "admin"
                session.execute(text("UPDATE review_logins SET actor=:id"), {"id": another.id})
            else:
                session.execute(text("DROP FUNCTION shop_principal(text)"))

    response = _during_read(uncertain, revoke)
    assert response.status_code == (503 if change == "unavailable" else 401), response.text
    assert len(unified_review) == 2
    assert unified_review[0] is not unified_review[1]
    _assert_pending(uncertain)


@pytest.mark.parametrize("outcome", ["verify", "not_created"])
def test_unified_live_admin_rechecked_for_both_decisions(uncertain, unified_review, users, outcome):
    admin, url, payload, provider, sessions = uncertain
    if outcome == "not_created":
        payload.update(outcome=outcome, product_id=None)
    response = admin.post(url, json=payload)
    assert response.status_code == 200, response.text
    assert len(unified_review) == 2
    assert provider.call_count == int(outcome == "verify")
    with sessions() as session:
        audit = session.scalars(
            select(AuditLog).where(AuditLog.action == "xgj.listing_review")
        ).one()
        assert audit.actor_id == users["admin"].id
        assert audit.entity_id == UUID(payload["job_id"])
