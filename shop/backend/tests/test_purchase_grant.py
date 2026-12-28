"""采购价查看授权：管理员授予/撤销写审计，接口层过滤并对同一会话立即生效。"""

import time
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app.models import AuditLog, User
from app.services import price_reference

pytestmark = pytest.mark.postgres
PASSWORD = "test-password-123"
PURCHASE_SECRETS = ("13579.2468", "USD", "2025-06-07", "采购私有来源")


def upstream_result():
    return price_reference.PriceReferenceResult.model_validate(
        {
            "pn": "GRANT-PN",
            "prices": [
                {
                    "kind": "purchase",
                    "amount": "13579.2468",
                    "currency": "USD",
                    "occurred_at": "2025-06-07T08:09:10Z",
                    "source": "采购私有来源",
                },
                {
                    "kind": "sale",
                    "amount": "888.00",
                    "currency": "CNY",
                    "occurred_at": "2026-10-01T00:00:00Z",
                    "source": "销售历史",
                },
            ],
        }
    )


@pytest.fixture
def pn_with_prices(login_client, test_app):
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "GRANT-PN"})
    assert created.status_code == 201, created.text
    result = upstream_result()

    class Provider:
        def get_prices(self, pn):
            assert pn == "GRANT-PN"
            return result

    test_app.state.price_provider = Provider()
    return admin, created.json()["id"]


def audit_actions(postgres_database, staff_id):
    with postgres_database.sessions() as session:
        logs = session.scalars(
            select(AuditLog).where(AuditLog.entity == "user", AuditLog.entity_id == staff_id)
        ).all()
        return [(log.action, log.actor_id, log.detail) for log in logs]


def test_admin_grants_and_revokes_with_audit(login_client, postgres_database, users):
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    assert granted.json()["can_view_purchase"] is True
    revoked = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": False})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["can_view_purchase"] is False
    # 值未变化时不重复写审计。
    again = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": False})
    assert again.status_code == 200
    actions = audit_actions(postgres_database, staff_id)
    assert sorted(action for action, _, _ in actions) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]
    assert all(actor == users["admin"].id for _, actor, _ in actions)
    assert actions[0][2]["username"] == "staff"
    assert all("can_view_purchase" not in detail for _, _, detail in actions)


def test_grant_visibility_applies_and_revokes_immediately(login_client, users, pn_with_prices):
    admin, pn_id = pn_with_prices
    staff = login_client("staff")
    before = staff.get(f"/api/pn/{pn_id}/price-ref")
    assert before.status_code == 200, before.text
    assert before.json()["purchase_restricted"] is True
    assert [price["kind"] for price in before.json()["prices"]] == ["sale"]
    for secret in PURCHASE_SECRETS:
        assert secret not in before.text

    granted = admin.patch(f"/api/users/{users['staff'].id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    after = staff.get(f"/api/pn/{pn_id}/price-ref")
    assert after.status_code == 200, after.text
    assert after.json()["purchase_restricted"] is False
    assert [price["kind"] for price in after.json()["prices"]] == ["purchase", "sale"]
    assert staff.get("/api/auth/me").json()["user"]["can_view_purchase"] is True

    revoked = admin.patch(f"/api/users/{users['staff'].id}", json={"can_view_purchase": False})
    assert revoked.status_code == 200, revoked.text
    final = staff.get(f"/api/pn/{pn_id}/price-ref")
    assert final.status_code == 200, final.text
    assert final.json()["purchase_restricted"] is True
    assert [price["kind"] for price in final.json()["prices"]] == ["sale"]
    for secret in PURCHASE_SECRETS:
        assert secret not in final.text
    assert staff.get("/api/auth/me").json()["user"]["can_view_purchase"] is False

    admin_view = admin.get(f"/api/pn/{pn_id}/price-ref")
    assert admin_view.status_code == 200, admin_view.text
    assert admin_view.json()["purchase_restricted"] is False
    assert [price["kind"] for price in admin_view.json()["prices"]] == ["purchase", "sale"]


def test_non_admin_cannot_grant_purchase_price(login_client, postgres_database, users):
    staff = login_client("staff")
    for target in (users["staff"].id, users["admin"].id):
        denied = staff.patch(f"/api/users/{target}", json={"can_view_purchase": True})
        assert denied.status_code == 403, denied.text
    with postgres_database.sessions() as session:
        assert session.scalars(select(AuditLog).where(AuditLog.entity == "user")).all() == []
        assert session.get(User, users["staff"].id).can_view_purchase is False


def test_create_user_with_purchase_grant_audits(login_client, postgres_database):
    admin = login_client("admin")
    created = admin.post(
        "/api/users",
        json={
            "username": "buyer",
            "password": PASSWORD,
            "display_name": "采购员",
            "can_view_purchase": True,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["can_view_purchase"] is True
    with postgres_database.sessions() as session:
        log = session.scalar(select(AuditLog).where(AuditLog.action == "user.purchase_grant"))
        assert log is not None
        assert log.entity == "user"
        assert log.detail["username"] == "buyer"
        assert log.detail["on_create"] is True
        assert session.scalar(select(User).where(User.username == "buyer")).can_view_purchase
    plain = admin.post(
        "/api/users",
        json={"username": "plain", "password": PASSWORD, "display_name": "普通员工"},
    )
    assert plain.status_code == 201, plain.text
    assert plain.json()["can_view_purchase"] is False
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(AuditLog).where(
                    AuditLog.entity == "user", AuditLog.entity_id == UUID(plain.json()["id"])
                )
            )
            is None
        )


def test_patch_without_purchase_field_keeps_grant(login_client, postgres_database, users):
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    renamed = admin.patch(f"/api/users/{staff_id}", json={"display_name": "改名员工"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["can_view_purchase"] is True
    with postgres_database.sessions() as session:
        grants = session.scalars(
            select(AuditLog).where(AuditLog.action == "user.purchase_grant")
        ).all()
        assert len(grants) == 1


def test_admin_accounts_reject_purchase_grant_flag(login_client, postgres_database, users):
    # 管理员恒可见采购价；给 admin 账号落标志会在降级后无声生效，两侧都拒绝。
    admin = login_client("admin")
    denied_patch = admin.patch(f"/api/users/{users['admin'].id}", json={"can_view_purchase": True})
    assert denied_patch.status_code == 422, denied_patch.text
    denied_create = admin.post(
        "/api/users",
        json={
            "username": "deputy",
            "password": PASSWORD,
            "display_name": "副管理员",
            "role": "admin",
            "can_view_purchase": True,
        },
    )
    assert denied_create.status_code == 422, denied_create.text
    with postgres_database.sessions() as session:
        assert session.scalars(select(AuditLog).where(AuditLog.entity == "user")).all() == []
        assert session.get(User, users["admin"].id).can_view_purchase is False
        assert session.scalar(select(User).where(User.username == "deputy")) is None


def test_demote_with_grant_allows_single_patch(login_client, postgres_database):
    # 把第二个管理员降为员工并同时授权：一次请求完成，标志随降级即时生效。
    admin = login_client("admin")
    created = admin.post(
        "/api/users",
        json={
            "username": "deputy",
            "password": PASSWORD,
            "display_name": "副管理员",
            "role": "admin",
        },
    )
    assert created.status_code == 201, created.text
    demoted = admin.patch(
        f"/api/users/{created.json()['id']}",
        json={"role": "user", "can_view_purchase": True},
    )
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "user"
    assert demoted.json()["can_view_purchase"] is True
    with postgres_database.sessions() as session:
        logs = session.scalars(
            select(AuditLog).where(AuditLog.entity_id == UUID(created.json()["id"]))
        ).all()
        assert sorted(log.action for log in logs) == ["user.purchase_grant"]


def test_promotion_to_admin_clears_grant_with_revoke_audit(
    login_client, postgres_database, users, pn_with_prices
):
    # 授权员工被提升为 admin：标志同事务清为 false 并恰写一条 revoke 审计；
    # 再降级回 user 授权不会无声恢复，price-ref 仍受限。
    _, pn_id = pn_with_prices
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text

    promoted = admin.patch(f"/api/users/{staff_id}", json={"role": "admin"})
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["role"] == "admin"
    assert promoted.json()["can_view_purchase"] is False
    actions = audit_actions(postgres_database, staff_id)
    assert sorted(action for action, _, _ in actions) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]
    revoke_detail = next(d for a, _, d in actions if a == "user.purchase_revoke")
    assert revoke_detail["reason"] == "promoted_to_admin"

    demoted = admin.patch(f"/api/users/{staff_id}", json={"role": "user"})
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "user"
    assert demoted.json()["can_view_purchase"] is False
    with postgres_database.sessions() as session:
        assert session.get(User, staff_id).can_view_purchase is False
    assert sorted(action for action, _, _ in audit_actions(postgres_database, staff_id)) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]
    staff = login_client("staff")
    view = staff.get(f"/api/pn/{pn_id}/price-ref")
    assert view.status_code == 200, view.text
    assert view.json()["purchase_restricted"] is True
    assert [price["kind"] for price in view.json()["prices"]] == ["sale"]
    for secret in PURCHASE_SECRETS:
        assert secret not in view.text


def test_promotion_with_explicit_false_writes_single_revoke(login_client, postgres_database, users):
    # 同一请求里提升 admin 并显式撤销：只写一条 revoke 审计，不重复。
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    promoted = admin.patch(
        f"/api/users/{staff_id}", json={"role": "admin", "can_view_purchase": False}
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["can_view_purchase"] is False
    actions = audit_actions(postgres_database, staff_id)
    assert sorted(action for action, _, _ in actions) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]


def test_dormant_flag_on_admin_cleared_by_update(login_client, postgres_database, users):
    # 越过接口落在 admin 账号上的休眠标志：任意更新（目标角色仍为 admin）即清除并写撤销审计。
    with postgres_database.sessions() as session:
        session.get(User, users["admin"].id).can_view_purchase = True
        session.commit()
    admin = login_client("admin")
    renamed = admin.patch(f"/api/users/{users['admin'].id}", json={"display_name": "改名管理员"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["can_view_purchase"] is False
    assert [
        (action, detail.get("reason"))
        for action, _, detail in audit_actions(postgres_database, users["admin"].id)
    ] == [("user.purchase_revoke", "admin_flag_cleanup")]


def test_dormant_flag_on_admin_cleared_by_demotion(login_client, postgres_database, pn_with_prices):
    # 越权残留在 admin 账号上的标志：直接降级也在同事务清除并恰写一条撤销审计，
    # 降级后的账号不会带着无声授权继续查看采购价。
    _, pn_id = pn_with_prices
    admin = login_client("admin")
    created = admin.post(
        "/api/users",
        json={
            "username": "deputy",
            "password": PASSWORD,
            "display_name": "副管理员",
            "role": "admin",
        },
    )
    assert created.status_code == 201, created.text
    deputy_id = UUID(created.json()["id"])
    with postgres_database.sessions() as session:
        session.get(User, deputy_id).can_view_purchase = True
        session.commit()
    demoted = admin.patch(f"/api/users/{deputy_id}", json={"role": "user"})
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "user"
    assert demoted.json()["can_view_purchase"] is False
    assert [
        (action, detail.get("reason"))
        for action, _, detail in audit_actions(postgres_database, deputy_id)
    ] == [("user.purchase_revoke", "admin_flag_cleanup")]
    deputy = login_client("deputy")
    view = deputy.get(f"/api/pn/{pn_id}/price-ref")
    assert view.status_code == 200, view.text
    assert view.json()["purchase_restricted"] is True
    assert [price["kind"] for price in view.json()["prices"]] == ["sale"]
    for secret in PURCHASE_SECRETS:
        assert secret not in view.text


def test_deactivation_clears_grant_with_revoke_audit(login_client, postgres_database, users):
    # 停用已授权员工：标志同事务清为 false 并恰写一条 reason=deactivated 的撤销审计；
    # 重新启用不自动恢复授权，也不再追加审计。
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text

    deactivated = admin.patch(f"/api/users/{staff_id}", json={"active": False})
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["active"] is False
    assert deactivated.json()["can_view_purchase"] is False
    actions = audit_actions(postgres_database, staff_id)
    assert sorted(action for action, _, _ in actions) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]
    revoke_detail = next(
        detail for action, _, detail in actions if action == "user.purchase_revoke"
    )
    assert revoke_detail["reason"] == "deactivated"

    reactivated = admin.patch(f"/api/users/{staff_id}", json={"active": True})
    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json()["active"] is True
    assert reactivated.json()["can_view_purchase"] is False
    with postgres_database.sessions() as session:
        assert session.get(User, staff_id).can_view_purchase is False
    assert sorted(action for action, _, _ in audit_actions(postgres_database, staff_id)) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]


def test_deactivate_without_grant_writes_no_audit(login_client, postgres_database, users):
    # 未授权员工停用不涉及授权变化，不写任何采购价审计。
    admin = login_client("admin")
    staff_id = users["staff"].id
    deactivated = admin.patch(f"/api/users/{staff_id}", json={"active": False})
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["can_view_purchase"] is False
    assert audit_actions(postgres_database, staff_id) == []


def test_deactivate_with_explicit_grant_rejected(login_client, postgres_database, users):
    # 同一请求停用又显式授予 true：与"admin 不能被授予"同规则 422，不落修改或审计。
    admin = login_client("admin")
    staff_id = users["staff"].id
    denied = admin.patch(
        f"/api/users/{staff_id}", json={"active": False, "can_view_purchase": True}
    )
    assert denied.status_code == 422, denied.text
    assert denied.json()["detail"] == "停用账号不能授予采购价，请先启用"
    with postgres_database.sessions() as session:
        stored = session.get(User, staff_id)
        assert stored.active is True
        assert stored.can_view_purchase is False
    assert audit_actions(postgres_database, staff_id) == []


def test_grant_on_already_inactive_user_rejected(login_client, postgres_database, users):
    # 账号本来就已停用、本次只授予：同样 422，标志与审计都不变。
    admin = login_client("admin")
    staff_id = users["staff"].id
    deactivated = admin.patch(f"/api/users/{staff_id}", json={"active": False})
    assert deactivated.status_code == 200, deactivated.text
    assert audit_actions(postgres_database, staff_id) == []

    denied = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert denied.status_code == 422, denied.text
    assert denied.json()["detail"] == "停用账号不能授予采购价，请先启用"
    with postgres_database.sessions() as session:
        stored = session.get(User, staff_id)
        assert stored.active is False
        assert stored.can_view_purchase is False
    assert audit_actions(postgres_database, staff_id) == []


def test_reactivate_and_grant_in_one_request(login_client, postgres_database, users):
    # 同一请求启用并授予仍然允许，只写一条 user.purchase_grant。
    admin = login_client("admin")
    staff_id = users["staff"].id
    deactivated = admin.patch(f"/api/users/{staff_id}", json={"active": False})
    assert deactivated.status_code == 200, deactivated.text

    granted = admin.patch(
        f"/api/users/{staff_id}", json={"active": True, "can_view_purchase": True}
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["active"] is True
    assert granted.json()["can_view_purchase"] is True
    actions = audit_actions(postgres_database, staff_id)
    assert [(action, detail.get("reason")) for action, _, detail in actions] == [
        ("user.purchase_grant", None),
    ]
    with postgres_database.sessions() as session:
        stored = session.get(User, staff_id)
        assert stored.active is True
        assert stored.can_view_purchase is True


def test_deactivate_with_explicit_revoke_attributed_to_deactivation(
    login_client, postgres_database, users
):
    # 停用请求里显式传 false 撤销：值变化仍恰写一条 revoke，并归因 reason=deactivated。
    admin = login_client("admin")
    staff_id = users["staff"].id
    granted = admin.patch(f"/api/users/{staff_id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    deactivated = admin.patch(
        f"/api/users/{staff_id}", json={"active": False, "can_view_purchase": False}
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["can_view_purchase"] is False
    actions = audit_actions(postgres_database, staff_id)
    assert sorted(action for action, _, _ in actions) == [
        "user.purchase_grant",
        "user.purchase_revoke",
    ]
    revoke_detail = next(
        detail for action, _, detail in actions if action == "user.purchase_revoke"
    )
    assert revoke_detail["reason"] == "deactivated"


def test_upgrade_0022_lock_timeout_on_users_key_share(postgres_database, users):
    # ADD COLUMN 需要 users ACCESS EXCLUSIVE；业务事务持有 FOR KEY SHARE 时，
    # 3s lock_timeout 以 55P03 失败且不推进 revision，释放后可重试。
    # 不对耗时设紧的下限/上限（CI 高负载时抖动），只保留宽松上限证明
    # 不是无限等待，行为断言以 SQLSTATE、revision 与重试结果为准。
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from conftest import ALEMBIC_CONFIG

    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        command.downgrade(config, "0021_nocodb_incremental")
        connection.commit()
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0021_nocodb_incremental"
        )
        with postgres_database.engine.begin() as business:
            business.execute(
                text("SELECT id FROM users WHERE id = :id FOR KEY SHARE"),
                {"id": users["admin"].id},
            )
            started = time.monotonic()
            with pytest.raises(OperationalError) as failure:
                command.upgrade(config, "head")
            elapsed = time.monotonic() - started
            assert failure.value.orig.sqlstate == "55P03"
            # 宽松上限：3s lock_timeout 低于 5s statement_timeout，失败必须有界。
            assert elapsed < 30
            connection.rollback()
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0021_nocodb_incremental"
            )
            assert (
                connection.scalar(
                    text(
                        "SELECT count(*) FROM information_schema.columns "
                        "WHERE table_schema = current_schema() "
                        "AND table_name = 'users' AND column_name = 'can_view_purchase'"
                    )
                )
                == 0
            )
            connection.rollback()
        command.upgrade(config, "head")
        connection.commit()
        # 分支迁移号顺延（0022 后已接 0023），重试成功的落点对比动态 head，
        # 不再钉死某个 revision 名。
        head = ScriptDirectory.from_config(config).get_current_head()
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
