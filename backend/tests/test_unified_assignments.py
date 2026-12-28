"""D-0085。全局在职与能在主站接单是两个条件，历史关系仍保留。"""

import pytest
from fastapi import HTTPException
from sqlalchemy import Boolean, Column, Integer, MetaData, Table
from sqlalchemy.schema import CreateSchema

from app.config import get_settings
from app.models.maintenance_project import MaintenanceProject
from app.models.system import SysUser
from app.services import maintenance_project_assignments as projects
from app.services import maintenance_repair_orders as repairs
from app.services import maintenance_source_assignments as sources
from app.services.workflow import registry, work_items


@pytest.fixture
def staff(db, monkeypatch):
    # 只在当前测试事务建身份投影，回滚后独立模式不应依赖统一库。
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    db.execute(CreateSchema("unified"))
    access = Table(
        "memberships", MetaData(), Column("user_id", Integer, primary_key=True),
        Column("itsp", Boolean, nullable=False), schema="unified",
    )
    access.create(db.connection())
    people = [
        SysUser(username=name, password_hash="!", role="readonly", salesperson_name="同名",
                is_active=name != "inactive",
                permissions={"page_repair_order_technician": True,
                             "page_repair_order_supervisor": True})
        for name in ("shop", "both", "main", "inactive")
    ]
    db.add_all(people)
    db.flush()
    db.execute(access.insert(), [{"user_id": people[0].id, "itsp": False},
                                 {"user_id": people[1].id, "itsp": True}])
    return people


@pytest.fixture
def project(db):
    project = MaintenanceProject(
        project_id="module-assignment", project_code="MA-001", display_name="指派测试",
        project_manager_id="同名", salesperson="同名", lifecycle_status="missing",
    )
    db.add(project)
    db.flush()
    return project


def assign(db, project, user):
    return projects.assign_primary_manager(
        db, project_id=project.project_id, user_id=user.id, reason="测试", operated_by="main",
        expected_assignment_id=None, expected_assignment_version=None,
    )


def test_project_search_manual_assignment_and_viewers(db, staff, project):
    shop, both, main, _ = staff
    page = projects.search_active_users(db, q_text=None, page=1, page_size=20)
    assert page["total"] == 2
    assert {p["username"] for p in page["rows"]} == {"main", "both"}
    with pytest.raises(projects.MaintenanceProjectAssignmentError):
        assign(db, project, shop)
    with pytest.raises(projects.MaintenanceProjectAssignmentError):
        projects.sync_project_viewers(db, project_id=project.project_id,
                                      usernames=[main.username, shop.username],
                                      operated_by=main.username, reason="测试")
    assert projects.project_viewers(db, project_id=project.project_id) == []
    assign(db, project, both)


def test_backfill_skips_lower_id_shop_only_namesake(db, staff, project):
    shop, both, *_ = staff
    assert shop.id < both.id
    result = sources._backfill_project_owner(
        db, project=project, salesperson="同名", operated_by="main",
    )
    assert result["assignment_created"]
    row = projects.active_assignment_views(db, project_ids=[project.project_id])[project.project_id]
    assert row["user_id"] == both.id


def test_backfill_retains_old_assignment_and_standalone_behavior(db, staff, project, monkeypatch):
    shop = staff[0]
    monkeypatch.setattr(get_settings(), "unified_mode", False)
    assign(db, project, shop)
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    result = sources._backfill_project_owner(
        db, project=project, salesperson="同名", operated_by="main",
    )
    assert not result["assignment_created"]
    row = projects.active_assignment_views(db, project_ids=[project.project_id])[project.project_id]
    assert row["user_id"] == shop.id


def test_repair_people_and_write_validation(db, staff):
    shop, both, main, _ = staff
    people = repairs.session_payload(db, main)["technicians"]
    assert {p["username"] for p in people} == {"main", "both"}
    with pytest.raises(HTTPException) as exc:
        repairs._authorized_person(db, shop.username, {"technician"})
    assert exc.value.status_code == 422
    assert repairs._authorized_person(db, both.username, {"technician"}).id == both.id


def test_former_viewer_can_be_retained_or_removed_but_not_readded(db, staff, project, monkeypatch):
    shop, both, main, _ = staff

    def sync(*people):
        return projects.sync_project_viewers(
            db, project_id=project.project_id, usernames=[p.username for p in people],
            operated_by=main.username, reason="测试",
        )

    monkeypatch.setattr(get_settings(), "unified_mode", False)
    sync(shop)
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    viewers, changed = sync(shop, both)
    assert changed and {p["username"] for p in viewers} == {"shop", "both"}
    sync(both)
    with pytest.raises(projects.MaintenanceProjectAssignmentError):
        sync(shop, both)


@pytest.fixture
def pool():
    key = "module-test"
    registry.register(key, registry.SubjectSpec(
        pool_permission="page_repair_order_technician",
        supervisor_permission="page_repair_order_supervisor",
        can_view_subject=lambda *_: True, summarize=lambda *_: {},
    ))
    try:
        yield key
    finally:
        registry.unregister(key)


def test_workflow_candidates_and_assignment(db, staff, pool):
    shop, both, main, _ = staff
    rows = work_items.candidates(db, main.id, pool)["items"]
    assert {row["id"] for row in rows} == {main.id, both.id}
    with pytest.raises(registry.Forbidden):
        work_items.open_items(db, (pool, 1), [shop.id], pool, main.id)
    [item] = work_items.open_items(db, (pool, 1), [both.id], pool, main.id)
    with pytest.raises(registry.Forbidden):
        work_items.transfer(db, item.id, main.id, shop.id, "测试", item.version)
    assert item.assignee_id == both.id


def test_workflow_reopening_does_not_send_new_work_to_former_staff(db, staff, pool, monkeypatch):
    shop, _, main, _ = staff
    monkeypatch.setattr(get_settings(), "unified_mode", False)
    [item] = work_items.open_items(db, (pool, 1), [shop.id], pool, main.id)
    work_items.complete(db, item.id, shop.id, item.version)
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    with pytest.raises(registry.Forbidden):
        work_items.reopen(db, item.id, main.id, item.version)
    assert item.status == "done" and item.assignee_id == shop.id
