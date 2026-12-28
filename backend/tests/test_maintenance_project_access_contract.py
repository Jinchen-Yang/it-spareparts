"""保护项目访问判断、旧 API 及其三个服务调用方的真实读取契约。"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api import maintenance_project_scope as scope
from app.models.maintenance_project import MaintenanceProjectUserAssignment
from app.models.system import SysUser
from app.services import maintenance_project_access as access
from app.services import maintenance_repair_orders as repair_orders
from app.services import maintenance_row_workbench as workbench
from app.services import repair_order_sources
from app.services.maintenance_repair import RepairForbidden
from tests.test_maintenance_analytics import _line, _part, _project
from tests.test_maintenance_return_metrics import _receipt


@pytest.fixture
def access_data(db):
    owner = SysUser(
        username="project-scope-owner", role="readonly", display_name="范围负责人",
        password_hash="unused", is_active=True, salesperson_name="范围销售",
    )
    outsider = SysUser(
        username="project-scope-outsider", role="readonly", display_name="无项目账号",
        password_hash="unused", is_active=True,
    )
    db.add_all([owner, outsider])
    db.flush()
    projects = {key: _project(db, f"ACCESS-{key}") for key in ("managed", "sales", "other")}
    projects["sales"].salesperson = owner.salesperson_name
    db.add(MaintenanceProjectUserAssignment(
        assignment_id=str(uuid4()), project_id=projects["managed"].project_id,
        responsibility_type="primary_manager", user_id=owner.id,
        assigned_by="test", assignment_reason="项目范围契约",
    ))
    part = _part(db, "ACCESS-CONTRACT-PN")
    receipts = {}
    for key, project in projects.items():
        _line(db, project, part, order_no=f"WBDD-ACCESS-{key}",
              order_date=date(2026, 12, 1), qty=Decimal("1"))
        receipts[key] = _receipt(db, project, part, "3")
    db.commit()
    return owner, outsider, projects, receipts


def _context(account, *, role="readonly", row_key=False):
    account.role = role
    account.permissions = {
        "page_maintenance": True, "own_maintenance_projects_only": row_key,
    }
    return repair_orders.account_context(account)


def test_shared_access_guard_distinguishes_forbidden_from_missing(db, access_data):
    owner, _, projects, _ = access_data
    ctx = _context(owner)
    assert scope.resolve_visible_project_ids is access.resolve_visible_project_ids
    with pytest.raises(access.MaintenanceProjectForbidden):
        access.enforce_maintenance_project_access(db, project_id=projects["other"].project_id, ctx=ctx)
    with pytest.raises(access.MaintenanceProjectNotFound):
        access.enforce_maintenance_project_access(db, project_id=str(uuid4()), ctx=ctx)


@pytest.mark.parametrize("guard", [
    scope.enforce_maintenance_project_access,
    scope.require_maintenance_project_access,
    workbench.enforce_maintenance_project_access,
])
def test_legacy_http_exports_keep_missing_and_forbidden_distinct(db, access_data, guard):
    owner, _, projects, _ = access_data
    ctx = _context(owner)
    with pytest.raises(HTTPException) as denied:
        guard(db=db, project_id=projects["other"].project_id, ctx=ctx)
    assert (denied.value.status_code, denied.value.detail) == (403, "无权访问该维保项目")
    for key in ("managed", "sales"):
        assert guard(db=db, project_id=projects[key].project_id, ctx=ctx) is None
    # 全量角色也先检查父项目存在，不能在抽取时提前短路为成功。
    for role in ("readonly", "admin", "boss"):
        with pytest.raises(HTTPException) as missing:
            guard(db=db, project_id=str(uuid4()), ctx=_context(owner, role=role))
        assert (missing.value.status_code, missing.value.detail) == (404, "维保项目不存在")


@pytest.mark.parametrize("role,row_key,outsider,visible", [
    pytest.param("admin", True, False, None, id="admin-full"),
    pytest.param("boss", True, False, None, id="boss-full"),
    pytest.param("readonly", False, False, ("managed",), id="assigned-directory"),
    pytest.param("readonly", True, False, ("managed", "sales"), id="scoped-union"),
    pytest.param("readonly", False, True, (), id="unassigned-empty"),
    pytest.param("readonly", True, True, (), id="scoped-empty"),
])
def test_directory_scope_reaches_workbench_repair_candidates_and_receipts(
    db, access_data, role, row_key, outsider, visible,
):
    owner, nobody, projects, receipts = access_data
    account = nobody if outsider else owner
    ctx = _context(account, role=role, row_key=row_key)
    expected_scope = None if visible is None else {projects[key].project_id for key in visible}
    expected_keys = set(projects) if visible is None else set(visible)
    assert scope.resolve_visible_project_ids(db, ctx) == expected_scope

    rows = db.execute(workbench.query(db, ctx)).all()
    assert {row[2] for row in rows} == {projects[key].project_id for key in expected_keys}
    candidates = repair_order_sources.return_candidates(db, ctx, q=None, page=1, page_size=20)
    expected_receipts = {receipts[key].rkd_line_id for key in expected_keys}
    assert candidates["total"] == len(expected_receipts)
    assert {item["receiptId"] for item in candidates["items"]} == expected_receipts

    # 成功回执仍按当前目录范围重新隐藏来源；不需另建维修单来重复其流转测试。
    response = {"id": "historical-repair-response", "version": 1, "lines": [
        {"pn": row.pn, "qty": 1, "sourceReceiptId": row.rkd_line_id,
         "sourceHeadNo": row.head_no, "sourceVersion": row.version, "sourceAvailableQty": 3}
        for row in receipts.values()
    ]}
    replay = repair_orders.replay_payload(db, response, account, "supervisor")
    for line, receipt in zip(replay["lines"], receipts.values(), strict=True):
        assert (line["pn"], line["qty"]) == (receipt.pn, 1)
        source_fields = {"sourceReceiptId", "sourceHeadNo", "sourceVersion", "sourceAvailableQty"}
        assert source_fields & line.keys() == (
            source_fields if receipt.rkd_line_id in expected_receipts else set()
        )

    # 选件增加占用与候选列表同范围；真实行锁、容量查询保留，验证不写占用事实。
    for key, receipt in receipts.items():
        args = ({receipt.rkd_line_id: receipt.version}, {receipt.rkd_line_id: 1}, {})
        if key in expected_keys:
            selected = repair_order_sources.reserve_return_sources(db, ctx, *args)
            assert set(selected) == {receipt.rkd_line_id}
        else:
            with pytest.raises(RepairForbidden, match="无权选用该维保项目的返还明细"):
                repair_order_sources.reserve_return_sources(db, ctx, *args)


@pytest.mark.parametrize("row_key", [False, True])
def test_direct_sales_project_does_not_inherit_directory_filter(db, access_data, row_key):
    owner, _, projects, _ = access_data
    ctx = _context(owner, row_key=row_key)
    sales_id = projects["sales"].project_id
    direct = workbench.query(db, ctx, project_id=sales_id, direct_project=True)
    assert {row[2] for row in db.execute(direct)} == {sales_id}
    directory = workbench.query(db, ctx, project_id=sales_id)
    assert workbench.count(db, directory) == int(row_key)
    with pytest.raises(ValueError, match="direct project query requires project_id"):
        workbench.query(db, ctx, direct_project=True)
