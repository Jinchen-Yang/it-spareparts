"""D-0085。约束统一身份配对以及拆分后仍受主站成员资格限制的路由。"""

from uuid import uuid4

import pytest
from fastapi import Depends
from sqlalchemy import select, text

from app import main
from app.api import maintenance_boss_board, parts
from app.models.system import SysUser
from tests import test_unified_identity as identity
from tests.test_unified_identity import ME, login, person, principal, update

site = identity.site


@pytest.mark.parametrize(("shop_login", "same_person"), [
    ("unrelated", False),
    ("memder", False),
    (" MEMBER ", True),
])
def test_default_link_uses_normalized_login_only(site, db, shop_login, same_person):
    """同名显示和一字之差都不能带入旧商城角色或采购可见性。"""
    legacy = uuid4()
    user = db.scalar(select(SysUser).where(SysUser.username == "member"))
    user.display_name = "测试员工"
    db.execute(text("""
        INSERT INTO shop.users(id, username, password_hash, display_name,
                               role, active, can_view_purchase, created_at)
        VALUES (:id, :login, '!', :display, 'admin', true, true, now())
    """), {"id": legacy, "login": shop_login, "display": user.display_name})
    db.commit()

    client = login(site, "member")
    linked = principal(db, client)
    assert linked is not None
    assert (linked == legacy) == same_person
    grants = client.get(ME).json()
    assert grants["shop"] and grants["itsp"] and not grants["manage"]
    assert grants["shop_admin"] == same_person
    role = db.execute(text(
        "SELECT role, can_view_purchase FROM shop.users WHERE id = :id"
    ), {"id": linked}).one()
    assert role == (("admin", True) if same_person else ("user", False))
    assert db.scalar(text(
        "SELECT count(*) FROM unified.memberships WHERE shop_user_id = :id"
    ), {"id": legacy}) == int(same_person)
    assert principal(db, login(site, "member")) == linked


@pytest.mark.parametrize("shop_role", ["user", "admin"])
def test_shop_only_cannot_use_moved_main_endpoints(site, db, monkeypatch, shop_role):
    monkeypatch.setattr(main, "settings", main.settings.model_copy(
        update={"unified_mode": True, "api_prefix": "/api"},
    ))
    for router in (maintenance_boss_board.router, parts.router):
        site.include_router(router, prefix="/api", dependencies=[Depends(main._require_itsp_module)])

    admin = login(site, "chief")
    member = login(site, "member")
    assert member.get("/api/parts/suggest").status_code == 200
    change = update(admin, person(admin), itsp=False, shop_role=shop_role)
    assert change.status_code == 200, change.text
    assert member.get("/api/parts/suggest").status_code == 401
    shop = login(site, "member")
    assert principal(db, shop) is not None
    assert shop.get(ME).json()["itsp"] is False
    for path in ("/parts/suggest", "/parts/master/categories", "/maintenance/boss-board/projects"):
        response = shop.get("/api" + path)
        assert response.status_code == 403, (path, response.text)
        assert response.json()["detail"] == "未开通主站权限"
