"""Project-manager account assignments through their public APIs (#205)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from time import monotonic, sleep

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text

from app import auth
from app.api import maintenance_manager_directory
from app.api import maintenance_project_assignments, maintenance_project_operations
from app.api import maintenance_projects
from app.auth import hash_password
from app.db import SessionLocal, get_db
from app.models.maintenance_project import (
    MaintenanceProject,
    MaintenanceProjectAlias,
    MaintenanceProjectAuditLog,
    MaintenanceProjectUserAssignment,
)
from app.models.system import SysAccessLog, SysUser
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.services import maintenance_project_assignments as assignments
from app.services import maintenance_project_catalog
from app.services import maintenance_project_operations as operations_service
from app.services import maintenance_workbook_state


_PASSWORD = "synthetic-password-123"


def _admin_client(db, *, username: str) -> TestClient:
    db.add(
        SysUser(
            username=username,
            role="admin",
            display_name="合成维保管理员",
            password_hash=hash_password(_PASSWORD),
        )
    )
    db.commit()
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.include_router(maintenance_project_assignments.router, prefix="/api")
    app.include_router(maintenance_manager_directory.router, prefix="/api")
    app.include_router(maintenance_project_operations.router, prefix="/api")
    app.include_router(maintenance_projects.router, prefix="/api")
    client = TestClient(app)
    login = client.post(
        "/api/auth/login",
        json={"username": username, "password": _PASSWORD},
    )
    assert login.status_code == 200, login.text
    client.headers["Authorization"] = f"Bearer {login.json()['token']}"
    return client


def _role_client(db, *, username: str, role: str) -> TestClient:
    db.add(
        SysUser(
            username=username,
            role=role,
            display_name=f"合成{role}账号",
            password_hash=hash_password(_PASSWORD),
        )
    )
    db.commit()
    return _existing_user_client(db, username=username)


def _existing_user_client(db, *, username: str) -> TestClient:
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.include_router(maintenance_project_assignments.router, prefix="/api")
    app.include_router(maintenance_manager_directory.router, prefix="/api")
    app.include_router(maintenance_project_operations.router, prefix="/api")
    app.include_router(maintenance_projects.router, prefix="/api")
    client = TestClient(app)
    login = client.post(
        "/api/auth/login",
        json={"username": username, "password": _PASSWORD},
    )
    assert login.status_code == 200, login.text
    client.headers["Authorization"] = f"Bearer {login.json()['token']}"
    return client


def test_source_manager_text_never_auto_maps_and_explicit_assignment_reaches_card(db):
    project = MaintenanceProject(
        project_id="project-manager-explicit-map",
        project_code="PM-EXPLICIT-MAP",
        display_name="合成负责人映射项目",
        project_manager_id="同名来源负责人",
        lifecycle_status="missing",
    )
    first = SysUser(
        username="manager_candidate_first",
        role="purchaser",
        display_name="同名来源负责人",
        password_hash=hash_password(_PASSWORD),
    )
    second = SysUser(
        username="manager_candidate_second",
        role="purchaser",
        display_name="同名来源负责人",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, first, second])
    db.commit()
    client = _admin_client(db, username="manager_assignment_admin")

    before = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": "PM-EXPLICIT-MAP"},
    )
    assert before.status_code == 200, before.text
    assert before.json()["rows"][0]["manager_assignment"] is None
    assert {
        task["owner"]
        for task in before.json()["rows"][0]["task_summary"]["rows"]
    } == {None}

    assigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": first.id,
            "expected_assignment_id": None,
            "expected_assignment_version": None,
            "reason": "经项目主档确认后显式指定主负责人",
        },
    )

    assert assigned.status_code == 201, assigned.text
    assert assigned.json() == {
        "assignment_id": assigned.json()["assignment_id"],
        "project_id": project.project_id,
        "responsibility_type": "primary_manager",
        "user_id": first.id,
        "username": first.username,
        "display_name": first.display_name,
        "account_status": "active",
        "source_manager_text": "同名来源负责人",
        "version": 1,
        "assigned_at": assigned.json()["assigned_at"],
        "archived_at": None,
    }
    db.refresh(project)
    assert project.project_manager_id == "同名来源负责人"

    after = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": "PM-EXPLICIT-MAP"},
    )
    assert after.status_code == 200, after.text
    assert after.json()["rows"][0]["manager_assignment"] == assigned.json()
    assert {
        task["owner"]
        for task in after.json()["rows"][0]["task_summary"]["rows"]
    } == {first.username}


def test_manager_account_search_is_post_only_and_keeps_same_name_candidates_distinct(db):
    first = SysUser(
        username="manager_search_first",
        role="purchaser",
        display_name="合成同名负责人",
        password_hash=hash_password(_PASSWORD),
    )
    second = SysUser(
        username="manager_search_second",
        role="purchaser",
        display_name="合成同名负责人",
        password_hash=hash_password(_PASSWORD),
    )
    inactive = SysUser(
        username="manager_search_inactive",
        role="purchaser",
        display_name="合成同名负责人",
        password_hash=hash_password(_PASSWORD),
        is_active=False,
    )
    db.add_all([first, second, inactive])
    db.commit()
    client = _admin_client(db, username="manager_search_admin")

    get_response = client.get(
        "/api/maintenance/project-manager-assignments/search",
        params={"q": "合成同名负责人"},
    )
    assert get_response.status_code == 405

    response = client.post(
        "/api/maintenance/project-manager-assignments/search",
        json={"q": "合成同名负责人", "page": 1, "page_size": 20},
    )

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert {
        (row["user_id"], row["username"], row["display_name"], row["is_active"])
        for row in response.json()["rows"]
    } == {
        (first.id, first.username, first.display_name, True),
        (second.id, second.username, second.display_name, True),
    }


def test_reassign_and_archive_preserve_history_reasons_and_optimistic_lock(db):
    project = MaintenanceProject(
        project_id="project-manager-reassignment",
        project_code="PM-REASSIGNMENT",
        display_name="合成负责人改派项目",
        project_manager_id="来源负责人原文",
        lifecycle_status="missing",
    )
    first = SysUser(
        username="manager_reassignment_first",
        role="purchaser",
        display_name="第一负责人",
        password_hash=hash_password(_PASSWORD),
    )
    second = SysUser(
        username="manager_reassignment_second",
        role="purchaser",
        display_name="第二负责人",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, first, second])
    db.commit()
    client = _admin_client(db, username="manager_reassignment_admin")

    created = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": first.id,
            "reason": "首次确认主负责人",
        },
    )
    assert created.status_code == 201, created.text

    stale = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": second.id,
            "expected_assignment_id": created.json()["assignment_id"],
            "expected_assignment_version": 99,
            "reason": "使用过期版本尝试改派",
        },
    )
    assert stale.status_code == 409

    reassigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": second.id,
            "expected_assignment_id": created.json()["assignment_id"],
            "expected_assignment_version": 1,
            "reason": "项目交接后改派主负责人",
        },
    )
    assert reassigned.status_code == 201, reassigned.text
    assert reassigned.json()["user_id"] == second.id
    assert reassigned.json()["assignment_id"] != created.json()["assignment_id"]

    archived = client.post(
        "/api/maintenance/project-manager-assignments/"
        f"{reassigned.json()['assignment_id']}/archive",
        json={
            "version": 1,
            "reason": "项目暂停，暂时归档负责人关系",
        },
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"] is not None
    assert archived.json()["version"] == 2

    history = list(
        db.scalars(
            select(MaintenanceProjectUserAssignment)
            .where(MaintenanceProjectUserAssignment.project_id == project.project_id)
            .order_by(MaintenanceProjectUserAssignment.assigned_at)
        )
    )
    assert len(history) == 2
    assert history[0].user_id == first.id
    assert history[0].archive_reason == "项目交接后改派主负责人"
    assert history[1].user_id == second.id
    assert history[1].archive_reason == "项目暂停，暂时归档负责人关系"
    assert all(row.archived_at is not None for row in history)

    audits = list(
        db.scalars(
            select(MaintenanceProjectAuditLog)
            .where(
                MaintenanceProjectAuditLog.project_id == project.project_id,
                MaintenanceProjectAuditLog.entity_type == "manager_assignment",
            )
            .order_by(MaintenanceProjectAuditLog.id)
        )
    )
    assert [row.action for row in audits] == ["assign", "reassign", "archive"]
    assert [row.reason for row in audits] == [
        "首次确认主负责人",
        "项目交接后改派主负责人",
        "项目暂停，暂时归档负责人关系",
    ]
    assert {row.operated_by for row in audits} == {"manager_reassignment_admin"}


def test_reassign_can_sync_salesperson_from_account_in_the_same_revision(db):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-sync",
        project_code="PM-SALESPERSON-SYNC",
        display_name="负责人销售同步项目",
        project_manager_id="来源负责人原文",
        salesperson="原销售",
        lifecycle_status="ongoing",
    )
    first = SysUser(
        username="manager_salesperson_sync_first",
        role="purchaser",
        display_name="第一负责人",
        salesperson_name="第一销售",
        password_hash=hash_password(_PASSWORD),
    )
    second = SysUser(
        username="manager_salesperson_sync_second",
        role="purchaser",
        display_name="第二负责人",
        salesperson_name="目标销售姓名",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, first, second])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_sync_admin")

    created = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={"user_id": first.id, "reason": "首次映射负责人"},
    )
    assert created.status_code == 201, created.text
    db.refresh(project)
    assert project.salesperson == "原销售"
    assert project.version == 1

    reassigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": second.id,
            "expected_assignment_id": created.json()["assignment_id"],
            "expected_assignment_version": created.json()["version"],
            "sync_salesperson": True,
            "reason": "负责人交接并同步销售人员",
        },
    )

    assert reassigned.status_code == 201, reassigned.text
    db.refresh(project)
    assert project.salesperson == "目标销售姓名"
    assert project.salesperson_override_active is True
    assert project.project_manager_id == "来源负责人原文"
    assert project.version == 2
    state = db.get(MaintenanceProjectWorkbookState, project.project_id)
    assert state is not None
    assert state.revision == 2

    project_audits = list(
        db.scalars(
            select(MaintenanceProjectAuditLog).where(
                MaintenanceProjectAuditLog.project_id == project.project_id,
                MaintenanceProjectAuditLog.entity_type == "project",
            )
        )
    )
    assert len(project_audits) == 1
    assert project_audits[0].action == "update"
    assert project_audits[0].reason == "负责人交接并同步销售人员"
    assert project_audits[0].before_json["salesperson"] == "原销售"
    assert project_audits[0].after_json["salesperson"] == "目标销售姓名"
    assert project_audits[0].before_json["salesperson_override_active"] is False
    assert project_audits[0].after_json["salesperson_override_active"] is True
    assert project_audits[0].before_json["version"] == 1
    assert project_audits[0].after_json["version"] == 2


def test_salesperson_sync_falls_back_to_manager_display_name(db):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-fallback",
        project_code="PM-SALESPERSON-FALLBACK",
        display_name="负责人销售回退项目",
        salesperson="原销售",
        lifecycle_status="ongoing",
    )
    manager = SysUser(
        username="manager_salesperson_fallback",
        role="purchaser",
        display_name="显示姓名负责人",
        salesperson_name=None,
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, manager])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_fallback_admin")

    assigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": manager.id,
            "sync_salesperson": True,
            "reason": "映射负责人并按显示姓名同步销售",
        },
    )

    assert assigned.status_code == 201, assigned.text
    db.refresh(project)
    assert project.salesperson == "显示姓名负责人"
    assert project.version == 2
    state = db.get(MaintenanceProjectWorkbookState, project.project_id)
    assert state is not None
    assert state.revision == 1


def test_salesperson_sync_falls_back_to_manager_username(db):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-username",
        project_code="PM-SALESPERSON-USERNAME",
        display_name="负责人账号名回退项目",
        salesperson=None,
        lifecycle_status="ongoing",
    )
    manager = SysUser(
        username="manager_salesperson_username",
        role="purchaser",
        display_name=None,
        salesperson_name=None,
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, manager])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_username_admin")

    assigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": manager.id,
            "sync_salesperson": True,
            "reason": "映射负责人并按账号名同步销售",
        },
    )

    assert assigned.status_code == 201, assigned.text
    db.refresh(project)
    assert project.salesperson == "manager_salesperson_username"
    assert project.version == 2


def test_sync_false_and_stale_sync_request_preserve_existing_salesperson(db):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-preserve",
        project_code="PM-SALESPERSON-PRESERVE",
        display_name="负责人销售保留项目",
        salesperson="必须保留的销售",
        salesperson_override_active=True,
        lifecycle_status="ongoing",
    )
    first = SysUser(
        username="manager_salesperson_preserve_first",
        role="purchaser",
        display_name="第一负责人",
        salesperson_name="第一销售",
        password_hash=hash_password(_PASSWORD),
    )
    second = SysUser(
        username="manager_salesperson_preserve_second",
        role="purchaser",
        display_name="第二负责人",
        salesperson_name="第二销售",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, first, second])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_preserve_admin")

    created = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={"user_id": first.id, "reason": "旧客户端不传同步字段"},
    )
    assert created.status_code == 201, created.text

    stale = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": second.id,
            "expected_assignment_id": created.json()["assignment_id"],
            "expected_assignment_version": 99,
            "sync_salesperson": True,
            "reason": "陈旧请求不得留下销售变更",
        },
    )
    assert stale.status_code == 409, stale.text
    db.refresh(project)
    assert project.salesperson == "必须保留的销售"
    assert project.salesperson_override_active is True
    assert project.version == 1

    reassigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": second.id,
            "expected_assignment_id": created.json()["assignment_id"],
            "expected_assignment_version": created.json()["version"],
            "sync_salesperson": False,
            "reason": "明确只改负责人不改销售",
        },
    )
    assert reassigned.status_code == 201, reassigned.text
    db.refresh(project)
    assert project.salesperson == "必须保留的销售"
    assert project.salesperson_override_active is True
    assert project.version == 1
    state = db.get(MaintenanceProjectWorkbookState, project.project_id)
    assert state is not None
    assert state.revision == 2
    assert db.scalar(
        select(MaintenanceProjectAuditLog.id).where(
            MaintenanceProjectAuditLog.project_id == project.project_id,
            MaintenanceProjectAuditLog.entity_type == "project",
        )
    ) is None


def test_sync_same_salesperson_does_not_bump_project_version(db):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-noop",
        project_code="PM-SALESPERSON-NOOP",
        display_name="负责人销售无变化项目",
        salesperson="相同销售",
        lifecycle_status="ongoing",
    )
    manager = SysUser(
        username="manager_salesperson_noop",
        role="purchaser",
        display_name="负责人显示名",
        salesperson_name="相同销售",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, manager])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_noop_admin")

    assigned = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={
            "user_id": manager.id,
            "sync_salesperson": True,
            "reason": "负责人映射时销售已一致",
        },
    )

    assert assigned.status_code == 201, assigned.text
    db.refresh(project)
    assert project.salesperson == "相同销售"
    assert project.salesperson_override_active is False
    assert project.version == 1
    state = db.get(MaintenanceProjectWorkbookState, project.project_id)
    assert state is not None
    assert state.revision == 1
    assert db.scalar(
        select(MaintenanceProjectAuditLog.id).where(
            MaintenanceProjectAuditLog.project_id == project.project_id,
            MaintenanceProjectAuditLog.entity_type == "project",
        )
    ) is None


def test_salesperson_sync_and_manager_assignment_roll_back_together(db, monkeypatch):
    project = MaintenanceProject(
        project_id="project-manager-salesperson-atomic",
        project_code="PM-SALESPERSON-ATOMIC",
        display_name="负责人销售原子项目",
        salesperson="事务前销售",
        lifecycle_status="ongoing",
    )
    manager = SysUser(
        username="manager_salesperson_atomic",
        role="purchaser",
        display_name="事务目标负责人",
        salesperson_name="事务目标销售",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, manager])
    db.commit()
    client = _admin_client(db, username="manager_salesperson_atomic_admin")

    def fail_revision(*_args, **_kwargs):
        raise RuntimeError("synthetic workbook revision failure")

    monkeypatch.setattr(
        maintenance_workbook_state,
        "bump_locked_workbook_revision",
        fail_revision,
    )

    with pytest.raises(RuntimeError, match="synthetic workbook revision failure"):
        client.post(
            f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
            json={
                "user_id": manager.id,
                "sync_salesperson": True,
                "reason": "验证负责人和销售同事务回滚",
            },
        )

    db.expire_all()
    restored = db.get(MaintenanceProject, project.project_id)
    assert restored is not None
    assert restored.salesperson == "事务前销售"
    assert restored.version == 1
    assert db.scalar(
        select(MaintenanceProjectUserAssignment.assignment_id).where(
            MaintenanceProjectUserAssignment.project_id == project.project_id
        )
    ) is None
    assert db.scalar(
        select(MaintenanceProjectAuditLog.id).where(
            MaintenanceProjectAuditLog.project_id == project.project_id
        )
    ) is None
    assert db.get(MaintenanceProjectWorkbookState, project.project_id) is None


def test_project_manager_scope_filters_cards_and_denies_guessed_project_ids(db):
    own_project = MaintenanceProject(
        project_id="project-manager-own",
        project_code="PM-OWN",
        display_name="合成本人维保项目",
        project_manager_id="来源负责人甲",
        lifecycle_status="missing",
    )
    other_project = MaintenanceProject(
        project_id="project-manager-other",
        project_code="PM-OTHER",
        display_name="合成他人维保项目",
        project_manager_id="来源负责人乙",
        lifecycle_status="missing",
    )
    manager = SysUser(
        username="scoped_project_manager",
        role="purchaser",
        display_name="合成项目经理",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([own_project, other_project, manager])
    db.commit()
    admin = _admin_client(db, username="scope_assignment_admin")
    assigned = admin.post(
        f"/api/maintenance/projects/stable/{own_project.project_id}/manager-assignment",
        json={"user_id": manager.id, "reason": "确认本人项目范围"},
    )
    assert assigned.status_code == 201, assigned.text
    client = _existing_user_client(db, username=manager.username)

    directory = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={
            "q": "",
            "owner_scope": "me",
            "lifecycle": "all",
            "page": 1,
            "page_size": 24,
        },
    )
    assert directory.status_code == 200, directory.text
    assert directory.json()["owner_scope"] == "me"
    assert [row["project_id"] for row in directory.json()["rows"]] == [
        own_project.project_id
    ]

    master_directory = client.post(
        "/api/maintenance/projects/stable/search",
        json={"q": "PM-", "page": 1, "page_size": 50},
    )
    assert master_directory.status_code == 200, master_directory.text
    assert [row["project_id"] for row in master_directory.json()["rows"]] == [
        own_project.project_id
    ]

    escalated = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": "", "owner_scope": "all", "lifecycle": "all"},
    )
    assert escalated.status_code == 403

    own_workspace = client.get(
        f"/api/maintenance/projects/stable/{own_project.project_id}/workspace",
        params={"as_of": "2026-08-09"},
    )
    assert own_workspace.status_code == 200, own_workspace.text
    assert own_workspace.json()["project"]["project_id"] == own_project.project_id
    assert own_workspace.json()["project"]["manager_assignment"]["user_id"] == manager.id

    guessed = client.get(
        f"/api/maintenance/projects/stable/{other_project.project_id}/workspace",
        params={"as_of": "2026-08-09"},
    )
    assert guessed.status_code == 403

    guessed_overview = client.get(
        f"/api/maintenance/projects/stable/{other_project.project_id}",
        params={"as_of": "2026-08-09"},
    )
    assert guessed_overview.status_code == 403


def test_task_board_keeps_incomplete_project_and_filters_generated_tasks_in_post_body(db):
    project = MaintenanceProject(
        project_id="project-task-card-incomplete",
        project_code="PM-TASK-INCOMPLETE",
        display_name="合成缺数据任务卡",
        project_manager_id="来源负责人原文",
        lifecycle_status="missing",
    )
    db.add(project)
    db.commit()
    client = _admin_client(db, username="task_card_admin")

    # 2026-08-25：「项目经理月度更新」任务退役（工作簿入口不存在，死胡同
    # 提示）——类型筛选为空；无过滤时项目仍在，卡片标签与任务列表不再
    # 出现月度/验收截止日/业务配置项。
    response = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={
            "q": "PM-TASK-INCOMPLETE",
            "task_type": "项目经理月度更新",
            "as_of": "2026-08-09",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 0

    unfiltered = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": "PM-TASK-INCOMPLETE", "as_of": "2026-08-09"},
    )
    assert unfiltered.status_code == 200, unfiltered.text
    assert unfiltered.json()["total"] == 1
    card = unfiltered.json()["rows"][0]
    assert card["project_id"] == project.project_id
    assert card["manager_assignment"] is None
    assert card["missing_data_labels"] == [
        "负责人待映射",
        "维保期限待补",
        "合同额待补",
        "成本待补",
        "验收附件待上传",
    ]
    assert card["attachment_status"] == "missing"
    assert not [
        row for row in card["task_summary"]["rows"]
        if row["task_type"] == "项目经理月度更新"
    ]

    task_rules = {row["rule_key"] for row in card["task_summary"]["rows"]}
    # 2026-08-25：截止日类（missing_due）与审批类（pending_review，审批入口
    # 已删）任务退役——不再生成；未提交验收的提醒保留（新口径下唯一保留
    # 的验收提醒），标题已无「期」概念。
    assert "acceptance:missing_due" not in task_rules
    assert "acceptance:pending_review" not in task_rules
    report_due = next(
        row for row in card["task_summary"]["rows"]
        if row["rule_key"] == "acceptance:report_due"
    )
    assert report_due["title"] == "提交验收报告"

    invalid_range = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={
            "q": "",
            "due_from": "2026-09-01",
            "due_to": "2026-08-31",
        },
    )
    assert invalid_range.status_code == 422


def test_inactive_assigned_account_is_labeled_and_loses_own_project_scope(db):
    project = MaintenanceProject(
        project_id="project-inactive-manager",
        project_code="PM-INACTIVE-MANAGER",
        display_name="合成停用负责人项目",
        project_manager_id="原始负责人",
        lifecycle_status="ongoing",
    )
    manager = SysUser(
        username="inactive_scoped_manager",
        role="purchaser",
        display_name="合成待停用负责人",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, manager])
    db.commit()
    admin = _admin_client(db, username="inactive_assignment_admin")
    assigned = admin.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={"user_id": manager.id, "reason": "先建立合成负责关系"},
    )
    assert assigned.status_code == 201, assigned.text

    manager.is_active = False
    db.commit()
    card_response = admin.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": project.project_code},
    )
    assert card_response.status_code == 200, card_response.text
    assignment = card_response.json()["rows"][0]["manager_assignment"]
    assert assignment["username"] == manager.username
    assert assignment["account_status"] == "inactive"


def test_boss_defaults_to_all_projects_without_explicit_assignment(db):
    project = MaintenanceProject(
        project_id="project-boss-all-scope",
        project_code="PM-BOSS-ALL",
        display_name="合成老板全量范围项目",
        lifecycle_status="ongoing",
    )
    target = SysUser(
        username="boss_scope_mapping_target",
        role="purchaser",
        display_name="合成老板不可映射候选人",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([project, target])
    db.commit()
    client = _role_client(db, username="boss_all_scope", role="boss")

    response = client.post(
        "/api/maintenance/projects/stable/operations/search",
        json={"q": project.project_code},
    )

    assert response.status_code == 200, response.text
    assert response.json()["owner_scope"] == "all"
    assert [row["project_id"] for row in response.json()["rows"]] == [
        project.project_id
    ]
    # 目录搜索 2026-08-21 起对维保页面权限开放（boss 恒有 page_maintenance）
    assert client.post(
        "/api/maintenance/project-manager-assignments/search",
        json={"q": target.username},
    ).status_code == 200
    assert client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={"user_id": target.id, "reason": "老板只读全量不代表可改授权关系"},
    ).status_code == 403


def test_custom_action_permission_cannot_delegate_manager_mapping_outside_admin(db):
    project = MaintenanceProject(
        project_id="project-mapping-admin-only",
        project_code="PM-ADMIN-ONLY",
        display_name="合成仅管理员映射项目",
        lifecycle_status="ongoing",
    )
    target = SysUser(
        username="mapping_admin_only_target",
        role="purchaser",
        display_name="合成候选负责人",
        password_hash=hash_password(_PASSWORD),
    )
    delegated = SysUser(
        username="delegated_mapping_operator",
        role="purchaser",
        display_name="合成被授权非管理员",
        password_hash=hash_password(_PASSWORD),
        permissions={
            "page_maintenance": True,
            "data_purchase_cost": True,
            "data_profit": True,
            "action_maintenance_project_manage": True,
        },
    )
    db.add_all([project, target, delegated])
    db.commit()
    client = _existing_user_client(db, username=delegated.username)

    account_search = client.post(
        "/api/maintenance/project-manager-assignments/search",
        json={"q": target.display_name},
    )
    assignment = client.post(
        f"/api/maintenance/projects/stable/{project.project_id}/manager-assignment",
        json={"user_id": target.id, "reason": "尝试通过自定义 action 扩权"},
    )

    # 2026-08-21 客户反馈：负责人目录搜索迁稳定版（page_maintenance 门）——
    # 有维保页面权限的非管理员可搜索候选账号（只读目录：账号/显示名/在职状态）。
    # 改派/归档仍是 admin 专属，本测试的护栏就是下面这条。
    assert account_search.status_code == 200
    assert assignment.status_code == 403
    assert db.scalar(
        select(MaintenanceProjectUserAssignment.assignment_id).where(
            MaintenanceProjectUserAssignment.project_id == project.project_id
        )
    ) is None


def test_manager_account_overlong_search_is_generic_and_not_audited(db):
    client = _admin_client(db, username="manager_search_privacy_admin")
    sentinel = "MANAGER-PRIVATE-SENTINEL-" + "x" * 256

    response = client.post(
        "/api/maintenance/project-manager-assignments/search",
        json={"q": sentinel},
    )

    assert response.status_code == 422
    assert sentinel not in response.text
    assert "PRIVATE-SENTINEL" not in response.text
    db.expire_all()
    assert db.scalar(
        select(SysAccessLog.id).where(
            SysAccessLog.username == "manager_search_privacy_admin",
            SysAccessLog.action
            == "maintenance_project_manager_account_search",
        )
    ) is None


def test_task_summary_prioritizes_overdue_before_higher_severity_without_due_date():
    overdue = operations_service._task(
        project_id="project-task-order",
        rule_key="collection:overdue-synthetic",
        severity="info",
        title="合成逾期任务",
        detail="用于验证排序",
        due_date=date(2026, 8, 8),
    )
    critical_without_due = operations_service._task(
        project_id="project-task-order",
        rule_key="cost_ratio:red-synthetic",
        severity="critical",
        title="合成无期限紧急任务",
        detail="用于验证排序",
    )

    summary = operations_service._task_summary(
        [critical_without_due, overdue],
        as_of=date(2026, 8, 9),
    )

    assert summary["primary"]["task_id"] == overdue["task_id"]
    assert summary["primary"]["is_overdue"] is True
    assert summary["overdue_count"] == 1


def test_task_filter_paginates_in_sql_and_only_builds_the_requested_page(db):
    client = _admin_client(db, username="task_filter_paging_admin")
    db.add_all(
        MaintenanceProject(
            project_id=f"project-task-page-{index:03d}",
            project_code=f"TASK-PAGE-{index:03d}",
            display_name=f"合成任务分页项目 {index:03d}",
            lifecycle_status="ongoing",
        )
        for index in range(32)
    )
    db.commit()
    db.expunge_all()
    loaded_project_ids: list[str] = []

    def record_project_load(project, _context) -> None:
        loaded_project_ids.append(project.project_id)

    event.listen(MaintenanceProject, "load", record_project_load)
    try:
        response = client.post(
            "/api/maintenance/projects/stable/operations/search",
            json={
                "q": "",
                "task_status": "pending",
                "as_of": "2026-08-09",
                "page": 1,
                "page_size": 1,
            },
        )
    finally:
        event.remove(MaintenanceProject, "load", record_project_load)

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 32
    assert [row["project_id"] for row in response.json()["rows"]] == [
        "project-task-page-000"
    ]
    assert loaded_project_ids == ["project-task-page-000"]


def test_project_viewer_sync_and_visibility(db):
    """2026-08-25：项目级可见账号（基础信息编辑·多选）——viewer 挂靠计入
    行级隔离可见集；PATCH visible_usernames 整组同步（差量+审计+账号校验）。"""
    target = MaintenanceProject(
        project_id="project-viewer-target",
        project_code="PM-VIEW",
        display_name="合成可见性项目",
        project_manager_id="来源负责人",
        lifecycle_status="missing",
    )
    viewer = SysUser(
        username="scoped_project_viewer",
        role="purchaser",
        display_name="合成可见账号",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([target, viewer])
    db.commit()

    admin = _admin_client(db, username="viewer_sync_admin")
    # PATCH 仅带 visible_usernames（不改主档字段）也应可用
    patched = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={
            "version": 1,
            "visible_usernames": [viewer.username],
            "reason": "基础信息编辑·多选可见账号",
        },
    )
    assert patched.status_code == 200, patched.text
    assert [row["username"] for row in patched.json()["visible_usernames"]] == [
        viewer.username
    ]

    # overview 回显
    overview = admin.get(
        f"/api/maintenance/projects/stable/{target.project_id}",
        params={"as_of": "2026-08-09"},
    )
    assert overview.status_code == 200, overview.text
    assert overview.json()["project"]["visible_usernames"] == [viewer.username]

    # viewer 账号（无负责人挂靠、行级隔离口径下）现在能看到该项目
    client = _existing_user_client(db, username=viewer.username)
    directory = client.post(
        "/api/maintenance/projects/stable/search",
        json={"q": "PM-VIEW", "page": 1, "page_size": 50},
    )
    assert directory.status_code == 200, directory.text
    assert [row["project_id"] for row in directory.json()["rows"]] == [
        target.project_id
    ]
    workspace = client.get(
        f"/api/maintenance/projects/stable/{target.project_id}/workspace",
        params={"as_of": "2026-08-09"},
    )
    assert workspace.status_code == 200, workspace.text

    # 整组同步：清空 → 可见性随之消失（首次 PATCH 后版本已抬高，需带新版本）
    cleared = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={"version": 2, "visible_usernames": [], "reason": "清空可见账号"},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["visible_usernames"] == []

    # 账号不存在 → 400 整组拒绝（带当前版本 3；旧版本会先撞 409）
    bad = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={"version": 3, "visible_usernames": ["ghost-user"],
              "reason": "校验失败路径"},
    )
    assert bad.status_code == 400
    assert "ghost-user" in bad.json()["detail"]


def test_viewer_only_patch_enforces_optimistic_lock(db):
    """2026-08-25 评审阻塞点：viewer-only PATCH 不校验项目版本会静默覆盖名单。"""
    target = MaintenanceProject(
        project_id="project-viewer-lock",
        project_code="PM-VLOCK",
        display_name="可见账号乐观锁项目",
        project_manager_id="来源负责人",
        lifecycle_status="missing",
    )
    db.add(target)
    db.commit()
    admin = _admin_client(db, username="viewer_lock_admin")

    stale = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={"version": 1, "visible_usernames": [], "reason": "陈旧版本"},
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["version"] == 1  # 相同空名单是 no-op：+0

    repeated_noop = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={"version": 1, "visible_usernames": [], "reason": "重复空名单"},
    )
    assert repeated_noop.status_code == 200, repeated_noop.text
    assert repeated_noop.json()["version"] == 1


def _viewer_patch_case(db):
    target = MaintenanceProject(
        project_id="project-viewer-transaction",
        project_code="PM-VTX",
        display_name="可见账号事务项目",
        lifecycle_status="missing",
    )
    viewer = SysUser(
        username="transaction_viewer",
        role="purchaser",
        display_name="合成可见账号",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([target, viewer])
    db.flush()
    maintenance_workbook_state.get_or_create_workbook_state(
        db, project_id=target.project_id
    )
    db.commit()
    return _admin_client(db, username="viewer_tx_admin"), target, viewer.username


def _wait_for_workbook_lock(holder, request):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        if request.done():
            response = request.result()
            pytest.fail(f"请求未等待工作簿锁就返回 {response.status_code} {response.text}")
        # 持锁事务不提交，主动清除 pg_stat_activity 的事务内快照。
        holder.execute(text("SELECT pg_stat_clear_snapshot()"))
        if holder.scalar(text("""
            SELECT pid FROM pg_stat_activity
            WHERE datname = current_database()
              AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
              AND query ILIKE '%maintenance_project_workbook_state%'
        """)) is not None:
            return
        sleep(0.01)
    pytest.fail("未观察到请求等待当前事务持有的工作簿锁")


def _scoped_project_case(db, *, username="scoped_patch_manager"):
    admin, target, viewer = _viewer_patch_case(db)
    project_id = target.project_id
    path = f"/api/maintenance/projects/stable/{project_id}"
    manager = SysUser(
        username=username,
        role="purchaser",
        display_name="合成受限项目负责人",
        password_hash=hash_password(_PASSWORD),
        permissions={
            "page_maintenance": True,
            "data_purchase_cost": True,
            "data_profit": True,
            "action_maintenance_project_manage": True,
            "own_maintenance_projects_only": True,
        },
    )
    db.add(manager)
    db.commit()
    client = _existing_user_client(db, username=manager.username)
    assigned = admin.post(
        f"{path}/manager-assignment",
        json={"user_id": manager.id, "reason": "授予项目范围"},
    )
    assert assigned.status_code == 201, assigned.text
    return admin, client, project_id, manager, assigned.json()["assignment_id"], viewer


@contextmanager
def _waiting_project_write(client, project_id, payload, *, lifecycle=None):
    path = f"/api/maintenance/projects/stable/{project_id}"
    method = "PATCH"
    if lifecycle:
        method = "POST"
        path += f"/{lifecycle}"

    # 先退出持锁事务再等待线程，观察失败时也会释放锁。
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            holder.execute(text("SET LOCAL lock_timeout = '3s'"))
            maintenance_workbook_state.lock_workbook_states(holder, project_ids=[project_id])
            request = pool.submit(client.request, method, path, json=payload)
            _wait_for_workbook_lock(holder, request)
            yield holder, request


def _archive_manager(holder, assignment_id):
    archived = assignments.archive_primary_manager(
        holder, assignment_id=assignment_id, version=1,
        reason="等待期间撤销负责人关系", operated_by="viewer_tx_admin",
    )
    assert archived["version"] == 2
    assert archived["archived_at"] is not None


def _project_write_snapshot(session, project_id):
    # 读数据库实际列值，避免 ORM 缓存掩盖并发提交。名单和审计包含全部历史行。
    return {
        model: session.execute(
            select(model.__table__)
            .where(model.project_id == project_id)
            .order_by(*model.__table__.primary_key)
        ).all()
        for model in (
            MaintenanceProject, MaintenanceProjectAlias, MaintenanceProjectWorkbookState,
            MaintenanceProjectUserAssignment, MaintenanceProjectAuditLog,
        )
    }


def _wait_for_account_lock(holder, request):
    # 持锁事务只锁一个账号。显式行锁和外键检查都会等待该事务结束。
    deadline = monotonic() + 10
    while monotonic() < deadline:
        if request.done():
            response = request.result()
            pytest.fail(f"未等账号锁就返回 {response.status_code} {response.text}")
        if holder.scalar(text("""
            SELECT pid FROM pg_locks
            WHERE locktype = 'transactionid' AND NOT granted
              AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
        """)) is not None:
            return
        sleep(0.01)
    pytest.fail("未观察到项目名单修改等待账号锁")


def test_viewer_patch_rejects_account_created_while_waiting_for_operator_lock(db):
    _, client, project_id, manager, _, _ = _scoped_project_case(db)
    viewer = "late_created_viewer"
    before = _project_write_snapshot(db, project_id)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            assert holder.get(SysUser, manager.id, with_for_update=True) is not None
            request = pool.submit(
                client.patch, f"/api/maintenance/projects/stable/{project_id}",
                json={"version": 1, "visible_usernames": [viewer], "reason": "新增可见账号"},
            )
            _wait_for_account_lock(holder, request)
            # 账号锁定查询的快照中没有该账号。后续名单查询即使可见，也不能接纳未锁定的账号。
            db.add(SysUser(
                username=viewer, role="purchaser", display_name="等待期间新建账号",
                password_hash=hash_password(_PASSWORD),
            ))
            db.commit()

    response = request.result()
    assert response.status_code == 400, response.text
    assert viewer in response.json()["detail"]
    assert _project_write_snapshot(db, project_id) == before


def test_viewer_patch_locks_accounts_in_bulk_order_and_rechecks_active_status(db):
    _, client, project_id, manager, _, viewer = _scoped_project_case(
        db, username="z_scoped_patch_manager"
    )
    operator = manager.username
    # 账号批量管理按数据库用户名升序 FOR UPDATE。两个非管理员中可见账号在前。
    assert db.scalars(
        select(SysUser.username)
        .where(SysUser.username.in_([viewer, operator]))
        .order_by(SysUser.username)
    ).all() == [viewer, operator]
    before = _project_write_snapshot(db, project_id)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            account = holder.scalar(
                select(SysUser).where(SysUser.username == viewer).with_for_update()
            )
            assert account.is_active
            request = pool.submit(
                client.patch, f"/api/maintenance/projects/stable/{project_id}",
                json={"version": 1, "visible_usernames": [viewer], "reason": "新增可见账号"},
            )
            _wait_for_account_lock(holder, request)

            # 若请求已反向持有操作员共享锁，NOWAIT 会立即报错，避免制造真实死锁。
            assert holder.scalar(
                select(SysUser.username).where(SysUser.username == operator)
                .with_for_update(nowait=True)
            ) == operator
            account.is_active = False
            account.token_version += 1

    response = request.result()
    assert response.status_code == 400, response.text
    assert viewer in response.json()["detail"]
    assert db.scalar(select(SysUser.is_active).where(SysUser.username == viewer)) is False
    assert _project_write_snapshot(db, project_id) == before


def _archived_project_patch_case(db):
    admin, client, project_id, _, _, viewer = _scoped_project_case(db)
    path = f"/api/maintenance/projects/stable/{project_id}"
    archived = admin.post(
        f"{path}/archive", json={"version": 1, "reason": "项目结束归档"},
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["version"] == 2
    assert archived.json()["is_active"] is False
    return client, path, project_id, viewer


def test_archived_project_manager_can_patch_viewers_only_without_restoring(db):
    client, path, project_id, viewer = _archived_project_patch_case(db)
    changed = client.patch(
        path,
        json={"version": 2, "visible_usernames": [viewer], "reason": "归档后补充查阅账号"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["is_active"] is False
    assert changed.json()["version"] == 3
    assert changed.json()["visible_usernames"] == [
        {"username": viewer, "display_name": "合成可见账号"}
    ]

    overview = client.get(path)
    assert overview.status_code == 200, overview.text
    project = overview.json()["project"]
    assert project["is_active"] is False
    assert project["version"] == 3
    assert project["visible_usernames"] == [viewer]
    saved = _project_write_snapshot(db, project_id)
    # 指定负责人、归档、单改名单分别提升一次工作簿版本。
    assert saved[MaintenanceProjectWorkbookState][0].revision == 3

    stale = client.patch(
        path, json={"version": 2, "visible_usernames": [], "reason": "旧版本尝试清空名单"},
    )
    assert stale.status_code == 409, stale.text
    assert _project_write_snapshot(db, project_id) == saved


def test_archived_project_rejects_mixed_patch_without_saving_viewers(db):
    client, path, project_id, viewer = _archived_project_patch_case(db)
    before = _project_write_snapshot(db, project_id)
    rejected = client.patch(
        path,
        json={
            "version": 2,
            "project_note": "归档后禁止修改的备注",
            "visible_usernames": [viewer],
            "reason": "同时修改归档项目的资料和可见账号",
        },
    )
    assert rejected.status_code == 400, rejected.text
    assert "归档" in rejected.json()["detail"]
    assert _project_write_snapshot(db, project_id) == before


@pytest.mark.parametrize("change", ["master", "viewers", "mixed", "archive", "restore"])
def test_project_patch_rechecks_scope_after_waiting_for_workbook_lock(db, change):
    admin, client, project_id, _, assignment_id, viewer = _scoped_project_case(db)
    version = 1
    if change == "restore":
        archived = admin.post(
            f"/api/maintenance/projects/stable/{project_id}/archive",
            json={"version": 1, "reason": "先归档项目，再验证恢复权限"},
        )
        assert archived.status_code == 200, archived.text
        version = 2
    payload = {"version": version, "reason": "负责人修改项目"}
    if change in ("master", "mixed"):
        payload["project_note"] = "撤权后不可写入"
    if change in ("viewers", "mixed"):
        payload["visible_usernames"] = [viewer]
    lifecycle = change if change in ("archive", "restore") else None
    with _waiting_project_write(
        client, project_id, payload, lifecycle=lifecycle
    ) as (holder, request):
        _archive_manager(holder, assignment_id)
        assert holder.get(MaintenanceProject, project_id).version == version
        assert holder.get(MaintenanceProjectWorkbookState, project_id).revision == version + 1
        expected = _project_write_snapshot(holder, project_id)

    response = request.result()
    assert response.status_code == 403, response.text
    assert _project_write_snapshot(db, project_id) == expected


def test_project_patch_accepts_remaining_viewer_scope_after_waiting_for_workbook_lock(db):
    admin, client, project_id, manager, assignment_id, _ = _scoped_project_case(db)
    granted = admin.patch(
        f"/api/maintenance/projects/stable/{project_id}",
        json={"version": 1, "visible_usernames": [manager.username], "reason": "保留可见账号"},
    )
    assert granted.status_code == 200, granted.text
    payload = {"version": 2, "project_note": "仍可修改", "reason": "仍有项目范围和编辑权限"}
    with _waiting_project_write(client, project_id, payload) as (holder, request):
        _archive_manager(holder, assignment_id)

    response = request.result()
    assert response.status_code == 200, response.text
    db.expire_all()
    project = db.get(MaintenanceProject, project_id)
    assert (project.version, project.project_note) == (3, "仍可修改")
    assert db.get(MaintenanceProjectWorkbookState, project_id).revision == 4
    assert db.get(MaintenanceProjectUserAssignment, assignment_id).archived_at is not None
    assert [row["username"] for row in assignments.project_viewers(db, project_id=project_id)] == [
        manager.username
    ]


def test_project_patch_rejects_revoked_token_after_waiting_for_workbook_lock(db):
    _, client, project_id, manager, _, viewer = _scoped_project_case(db)
    payload = {
        "version": 1, "project_note": "旧登录不可写入",
        "visible_usernames": [viewer], "reason": "联合修改",
    }
    expected = _project_write_snapshot(db, project_id)
    old_token_version = manager.token_version
    with _waiting_project_write(client, project_id, payload) as (holder, request):
        holder.get(SysUser, manager.id).token_version += 1

    response = request.result()
    assert response.status_code == 401, response.text
    db.refresh(manager)
    assert manager.token_version == old_token_version + 1
    assert _project_write_snapshot(db, project_id) == expected


def test_viewer_only_patch_rechecks_preloaded_project_version_under_lock(db):
    admin, target, username = _viewer_patch_case(db)
    # 仅此请求复用已读主档的会话。保留对象强引用，确保加锁时仍有旧版本。
    admin.app.dependency_overrides[get_db] = lambda: db
    db.refresh(target)
    project_id = target.project_id
    assert target.version == 1
    with SessionLocal.begin() as writer:
        updated = maintenance_project_catalog.update_project(
            writer,
            project_id=project_id,
            version=1,
            updates={"project_note": "另一会话已提交"},
            reason="并发修改项目备注",
            operated_by="viewer_tx_admin",
        )
        assert updated["version"] == 2
    assert target.version == 1

    stale = admin.patch(
        f"/api/maintenance/projects/stable/{project_id}",
        json={"version": 1, "visible_usernames": [username], "reason": "旧版本提交"},
    )
    assert stale.status_code == 409, stale.text
    db.refresh(target)
    assert target.version == 2
    assert target.project_note == "另一会话已提交"
    assert db.get(MaintenanceProjectWorkbookState, project_id).revision == 1
    assert db.scalar(select(MaintenanceProjectUserAssignment).where(
        MaintenanceProjectUserAssignment.project_id == project_id
    )) is None
    assert db.scalars(select(MaintenanceProjectAuditLog.entity_type).where(
        MaintenanceProjectAuditLog.project_id == project_id
    )).all() == ["project"]


def test_mixed_project_patch_rolls_back_master_and_audit_on_invalid_viewer(db):
    admin, target, username = _viewer_patch_case(db)
    project_id = target.project_id
    rejected = admin.patch(
        f"/api/maintenance/projects/stable/{project_id}",
        json={
            "version": 1,
            "display_name": "应回滚的新名称",
            "visible_usernames": [username, "ghost-user"],
            "reason": "混合修改中包含无效账号",
        },
    )
    assert rejected.status_code == 400, rejected.text
    assert "ghost-user" in rejected.json()["detail"]
    db.refresh(target)
    assert target.display_name == "可见账号事务项目"
    assert target.version == 1
    assert db.get(MaintenanceProjectWorkbookState, project_id).revision == 0
    assert db.scalar(select(MaintenanceProjectUserAssignment).where(
        MaintenanceProjectUserAssignment.project_id == project_id
    )) is None
    assert db.scalar(select(MaintenanceProjectAuditLog).where(
        MaintenanceProjectAuditLog.project_id == project_id
    )) is None


def test_mixed_project_patch_rolls_back_on_commit_failure(db):
    admin, target, viewer = _viewer_patch_case(db)
    project_id = target.project_id
    viewer_id = db.scalar(select(SysUser.id).where(SysUser.username == viewer))
    before = _project_write_snapshot(db, project_id)

    def fail_before_commit(session):
        session.flush()
        rows = _project_write_snapshot(session, project_id)
        project, = rows[MaintenanceProject]
        assert (project.display_name, project.version) == ("提交前新名称", 2)
        assert rows[MaintenanceProjectWorkbookState][0].revision == 1
        assignment, = rows[MaintenanceProjectUserAssignment]
        assert (assignment.user_id, assignment.responsibility_type, assignment.archived_at) == (
            viewer_id, "viewer", None
        )
        assert sorted(row.entity_type for row in rows[MaintenanceProjectAuditLog]) == [
            "project", "viewer_assignment"
        ]
        raise RuntimeError("模拟项目联合更新提交故障")

    with SessionLocal() as writer:
        admin.app.dependency_overrides[get_db] = lambda: writer
        event.listen(writer, "before_commit", fail_before_commit)
        with pytest.raises(RuntimeError, match="模拟项目联合更新提交故障"):
            admin.patch(
                f"/api/maintenance/projects/stable/{project_id}",
                json={
                    "version": 1,
                    "display_name": "提交前新名称",
                    "visible_usernames": [viewer],
                    "reason": "验证提交前全部回滚",
                },
            )
        assert not writer.in_transaction()
    assert _project_write_snapshot(db, project_id) == before


def test_mixed_project_and_viewer_patch_applies_both_and_bumps_once(db):
    target = MaintenanceProject(
        project_id="project-viewer-mixed",
        project_code="PM-VMIX",
        display_name="混合修改前",
        project_manager_id="来源负责人",
        lifecycle_status="missing",
    )
    viewer = SysUser(
        username="mixed_project_viewer",
        role="purchaser",
        display_name="混合修改可见账号",
        password_hash=hash_password(_PASSWORD),
    )
    db.add_all([target, viewer])
    db.commit()
    admin = _admin_client(db, username="viewer_mixed_admin")

    changed = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={
            "version": 1,
            "display_name": "混合修改后",
            "visible_usernames": [viewer.username],
            "reason": "同次保存基础信息与可见账号",
        },
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["display_name"] == "混合修改后"
    assert changed.json()["version"] == 2
    assert [row["username"] for row in changed.json()["visible_usernames"]] == [
        viewer.username
    ]
    db.expire_all()
    assert db.get(MaintenanceProject, target.project_id).version == 2
    assert db.get(
        MaintenanceProjectWorkbookState, target.project_id
    ).revision == 1

    noop = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={
            "version": 2,
            "display_name": "混合修改后",
            "visible_usernames": [viewer.username],
            "reason": "完全相同重放",
        },
    )
    assert noop.status_code == 200, noop.text
    assert noop.json()["version"] == 2
    assert [row["username"] for row in noop.json()["visible_usernames"]] == [
        viewer.username
    ]
    db.expire_all()
    assert db.get(
        MaintenanceProjectWorkbookState, target.project_id
    ).revision == 1

    # 同时带基本字段与 viewer，但只有 viewer 发生变化：仍只 +1。
    viewers_only_changed = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={
            "version": 2,
            "display_name": "混合修改后",
            "visible_usernames": [],
            "reason": "混合提交中仅可见账号变化",
        },
    )
    assert viewers_only_changed.status_code == 200, viewers_only_changed.text
    assert viewers_only_changed.json()["version"] == 3
    assert viewers_only_changed.json()["visible_usernames"] == []
    db.expire_all()
    assert db.get(
        MaintenanceProjectWorkbookState, target.project_id
    ).revision == 2

    # 反向真值组合：基本字段改、viewer 名单不改，也只 +1。
    master_only_changed = admin.patch(
        f"/api/maintenance/projects/stable/{target.project_id}",
        json={
            "version": 3,
            "display_name": "混合修改最终值",
            "visible_usernames": [],
            "reason": "混合提交中仅基本字段变化",
        },
    )
    assert master_only_changed.status_code == 200, master_only_changed.text
    assert master_only_changed.json()["version"] == 4
    assert master_only_changed.json()["visible_usernames"] == []
    db.expire_all()
    assert db.get(
        MaintenanceProjectWorkbookState, target.project_id
    ).revision == 3
