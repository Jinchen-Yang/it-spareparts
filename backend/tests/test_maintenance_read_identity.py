"""D-0087 统一登录的项目墙读请求逐次复核会话、主站资格和项目范围。"""

from unittest.mock import patch

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.api import maintenance_boss_board
from app.config import get_settings
from app.db import engine
from app.main import _require_itsp_module
from app.models.system import SysAccessLog, SysUser
from app.services import maintenance_boss_board as board
from app.services import unified_identity
from app.services.maintenance_project_assignments import assign_primary_manager
from tests import test_unified_identity as identity
from tests.boss_board_helpers import make_project
from tests.test_unified_identity import login, person, update

site = identity.site
PROJECTS = "/api/maintenance/boss-board/projects"


def _assign(db, project_id, username, current=None):
    assignment = assign_primary_manager(
        db, project_id=project_id,
        user_id=db.scalar(select(SysUser.id).where(SysUser.username == username)),
        expected_assignment_id=current["assignment_id"] if current else None,
        expected_assignment_version=current["version"] if current else None,
        reason="合成项目范围验证", operated_by="chief",
    )
    db.commit()
    return assignment


@pytest.fixture
def assigned_project(site, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", True)
    monkeypatch.setattr(get_settings(), "maintenance_boss_dashboard_enabled", True)
    site.include_router(
        maintenance_boss_board.router, prefix="/api", dependencies=[Depends(_require_itsp_module)]
    )
    member = db.scalar(select(SysUser).where(SysUser.username == "member"))
    member.permissions = {"page_maintenance": True, "own_maintenance_projects_only": True}
    project = make_project(db, "统一登录范围内项目")
    return _assign(db, project.project_id, "member")


def _project_ids(response):
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return [row["project_id"] for row in response.json()["rows"]]


def test_cached_projects_check_session_and_log_each_request(site, db, assigned_project):
    with (
        login(site, "member") as client,
        patch.object(board, "projects", wraps=board.projects) as load,
        patch.object(unified_identity, "session_access", wraps=unified_identity.session_access) as check,
    ):
        for expected in (1, 2):
            check.reset_mock()
            assert _project_ids(client.get(PROJECTS)) == [assigned_project["project_id"]]
            assert check.called
            logs = db.scalars(select(SysAccessLog).where(
                SysAccessLog.action == "boss_board_projects",
            )).all()
            assert [(row.username, row.resource) for row in logs] == [("member", "maintenance")] * expected
        assert load.call_count == 1
        assert client.post("/api/unified/logout").status_code == 204
        assert client.get(PROJECTS).status_code == 401
        assert load.call_count == 1


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(("change", "status"), [("logout", 401), ("itsp", 403), ("disable", 401)])
def test_revoke_after_query_before_delivery(site, db, assigned_project, monkeypatch, change, status, enabled):
    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", enabled)
    if change == "itsp":
        admin = login(site, "chief")
        assert update(admin, person(admin)).status_code == 200
    first = login(site, "member")
    second = login(site, "member")
    original = board.projects
    project_id = assigned_project["project_id"]
    changed = False

    def read_then_revoke(*args, **kwargs):
        nonlocal changed
        result = original(*args, **kwargs)
        if not changed:
            assert [row["project_id"] for row in result["rows"]] == [project_id]
            # 另一个事务在计算完毕、交付前提交。撤主站时特意保持 token_version 不变。
            if change == "logout":
                sibling = TestClient(site, base_url="https://testserver")
                assert sibling.post("/api/unified/logout", headers=first.headers).status_code == 204
            else:
                with engine.begin() as conn:
                    statement = (
                        "UPDATE unified.memberships SET itsp = false WHERE user_id = :uid"
                        if change == "itsp" else
                        "UPDATE sys_user SET is_active = false WHERE id = :uid"
                    )
                    assert conn.execute(text(statement), {"uid": assigned_project["user_id"]}).rowcount == 1
            changed = True
        return result

    monkeypatch.setattr(board, "projects", read_then_revoke)
    with first:
        denied = first.get(PROJECTS)
        assert changed
        assert denied.status_code == status, denied.text
        assert project_id not in denied.text
        assert first.get(PROJECTS).status_code == status
        # 第一次请求通过了入口鉴权。第二次在入口被拒，不得补记为已授权访问。
        assert db.scalars(select(SysAccessLog.username).where(
            SysAccessLog.action == "boss_board_projects",
        )).all() == ["member"]
        if change == "logout":
            assert _project_ids(second.get(PROJECTS)) == [project_id]
        else:
            assert second.get(PROJECTS).status_code == status


@pytest.mark.parametrize("enabled", [True, False])
def test_cached_projects_lose_scope_immediately_after_reassignment(site, db, assigned_project, monkeypatch, enabled):
    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", enabled)
    project_id = assigned_project["project_id"]
    with login(site, "member") as client:
        assert _project_ids(client.get(PROJECTS)) == [project_id]
        _assign(db, project_id, "other", assigned_project)
        assert _project_ids(client.get(PROJECTS)) == []
