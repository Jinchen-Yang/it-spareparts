"""项目数量核对入口必须与进度使用同一组有效记录。"""
from uuid import uuid4

from sqlalchemy import select

from app.models.maintenance_project import MaintenanceProjectUserAssignment
from app.models.system import SysUser
from tests.boss_board_helpers import PASSWORD, boss_client, client_for, make_project
from tests.test_maintenance_demand_safe_delete import _admin_client
from tests.test_maintenance_boss_board_return_summary import _demand
from tests.test_maintenance_quantity_summary import _setup
from tests.test_maintenance_return_metrics import _issue, _receipt


def test_review_locates_records_and_removes_resolved_problems(db):
    project, part, order, url = _setup(db)
    line = _issue(db, project, part, "2", source_order_id=order.raw_order_id)
    receipt = _receipt(db, project, part, "1.25", source="rkd_import")
    receipt.review_required = True
    _receipt(db, project, part, "3", status="voided")
    db.commit()
    client = _admin_client(db)
    progress = client.get(url).json()["quantity_summary"]
    assert progress["review_required_count"] == 1
    review = client.get(url + "/quantity-review")
    assert review.status_code == 200
    items = {r["id"]: set(r["reasons"]) for r in review.json()["rows"]}
    assert items == {
        line.issue_line_id: {"requirement"},
        receipt.rkd_line_id: {"classification", "quantity", "unlinked_receipt"},
    }
    line.no_return = False
    receipt.return_type = "replaced"
    receipt.source_order_id = order.raw_order_id
    db.commit()
    progress = client.get(url).json()["quantity_summary"]
    assert progress["needs_review"] and progress["pending_return_qty"] == "0.750"
    assert client.get(url + "/quantity-review").json()["rows"][0]["reasons"] == ["quantity"]
    receipt.review_required = False
    db.commit()
    assert client.get(url + "/quantity-review").json()["rows"] == []
    assert not client.get(url).json()["quantity_summary"]["needs_review"]


def test_review_keeps_excess_on_its_order_and_hides_unauthorized_issue_lines(db):
    project, part, first, url = _setup(db)
    second = _demand(db, project, part, 2, "12")
    issue = _issue(db, project, part, "1", source_order_id=first.raw_order_id, no_return=False)
    _issue(db, project, part, "1", source_order_id=second.raw_order_id, no_return=False)
    receipt = _receipt(db, project, part, "2", source_order_id=first.raw_order_id)
    receipt.return_type = "replaced"
    db.commit()
    path = url + "/quantity-review"
    client = _admin_client(db)
    response = client.get(path)
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["rows"]
    assert {r["id"] for r in items} == {issue.issue_line_id, receipt.rkd_line_id, first.raw_order_id}
    assert all(r["reasons"] == ["excess_return"] and r["order_id"] == first.raw_order_id for r in items)
    limited_client = boss_client(db, "limited", with_cost=False)
    assert limited_client.get(path).status_code == 404
    user = db.scalar(select(SysUser).where(SysUser.username == "limited"))
    db.add(MaintenanceProjectUserAssignment(
        assignment_id=str(uuid4()), project_id=project.project_id,
        responsibility_type="viewer", user_id=user.id,
        source_manager_text=user.username, assigned_by="board-test",
        assignment_reason="限定范围", version=1,
    ))
    db.commit()
    limited = limited_client.get(path)
    assert issue.issue_line_id not in limited.text
    assert "restricted" in limited.text
    out_of_scope = client_for(db, username="other-team", overrides={
        "page_maintenance": True, "own_maintenance_projects_only": True,
    })
    assert out_of_scope.get(path).status_code == 404


def test_moved_order_links_to_original_receipt_only_in_scope_and_invalid_qty_is_repairable(db):
    project, part, order, url = _setup(db)
    other = make_project(db, "旧项目")
    receipt = _receipt(db, other, part, "2", source_order_id=order.raw_order_id)
    receipt.return_type = "unused"
    broken = _receipt(db, project, part, "NaN", source_order_id=order.raw_order_id)
    broken.return_type = "replaced"
    _issue(db, project, part, "1", no_return=False, source_order_id=order.raw_order_id)
    db.commit()
    client = _admin_client(db)
    progress = client.get(url).json()["quantity_summary"]
    assert progress["needs_review"] and progress["ownership_conflicts"] == 1
    visible = {r["id"]: r for r in client.get(url + "/quantity-review").json()["rows"]}
    assert visible[receipt.rkd_line_id]["project_id"] == other.project_id
    assert visible[broken.rkd_line_id]["qty"] is None
    assert "invalid_receipt" in visible[broken.rkd_line_id]["reasons"]
    assert "ownership" in visible[order.raw_order_id]["reasons"]


def test_only_the_corresponding_receipt_kind_is_shown_for_excess(db):
    project, part, order, url = _setup(db)
    _issue(db, project, part, "6", source_order_id=order.raw_order_id, no_return=False)
    replaced = _receipt(db, project, part, "1", source_order_id=order.raw_order_id)
    replaced.return_type = "replaced"
    unused = _receipt(db, project, part, "5", source_order_id=order.raw_order_id)
    unused.return_type = "unused"
    db.commit()
    rows = _admin_client(db).get(url + "/quantity-review").json()["rows"]
    assert [row["id"] for row in rows if row["kind"] == "receipt"] == [unused.rkd_line_id]


def test_duplicate_order_numbers_remain_distinguishable_in_review(db):
    project, part, first, url = _setup(db)
    second = _demand(db, project, part, 1, "10")
    for order in (first, second):
        _issue(db, project, part, "1", source_order_id=order.raw_order_id)
    db.commit()
    rows = _admin_client(db).get(url + "/quantity-review").json()["rows"]
    assert {row["order_id"] for row in rows} == {first.raw_order_id, second.raw_order_id}
    assert all(row["duplicate_order_no"] for row in rows)


def test_two_mismatched_frozen_lines_cannot_cancel_each_other_out(db):
    from decimal import Decimal

    from app.models.dimensions import DimPart
    from app.models.maintenance_bad_return import MaintenanceReturnObligation
    from app.models.maintenance_project_operations import MaintenanceSiteIssueLine
    from tests.test_maintenance_bad_returns_api import _category, _client, _confirm_issue, _delivery_source
    project, _, order, url = _setup(db)
    client = _client(db, username="confirm-obligations")
    category = _category(db, major="服务器配件", minor="电源")
    lines = []
    for i in (2, 3):
        source = _delivery_source(db, project=project, delivery_line_id=f"qty-review-{i}", quantity="5")
        db.get(DimPart, source.part_id).category_id = category.id
        lines.append({"delivery_line_id": source.delivery_line_id, "quantity": str(i)})
    db.commit()
    doc = _confirm_issue(client, project_id=project.project_id, lines=lines, suffix="mismatch")
    for frozen in db.scalars(select(MaintenanceReturnObligation).where(
            MaintenanceReturnObligation.issue_id == doc["issue_id"])):
        line = db.get(MaintenanceSiteIssueLine, frozen.issue_line_id)
        line.warehouse_demand_order_id, line.demand_order_no = order.raw_order_id, order.order_no
        line.quantity = Decimal(5) - frozen.source_quantity
    db.commit()
    api = _admin_client(db)
    card = api.get(url).json()["quantity_summary"]
    single = api.get(url + "/orders").json()["rows"][0]["return_summary"]["quantity_summary"]
    for item in (card, single):
        assert item["needs_review"] and item["pending_return_qty"] is None
        assert item["requirement_mismatch_count"] == 2
    rows = api.get(url + "/quantity-review").json()["rows"]
    assert len(rows) == 2 and all(row["reasons"] == ["requirement_mismatch"] for row in rows)


def test_review_wall_uses_direct_project_access_but_keeps_demand_directory_scope(db):
    project, part, order, url = _setup(db)
    _issue(db, project, part, "2", source_order_id=order.raw_order_id)
    db.commit()
    client = boss_client(db, "review-sales")

    def wall():
        rows = client.get("/api/maintenance/boss-board/projects").json()["rows"]
        return next(row for row in rows if row["project_id"] == project.project_id)

    assert wall()["can_review_quantities"] is False
    assert client.get(url + "/quantity-review").status_code == 404
    user = db.scalar(select(SysUser).where(SysUser.username == "review-sales"))
    user.salesperson_name = project.salesperson = "项目销售甲"
    db.commit()
    token = client.post("/api/auth/login", json={"username": user.username, "password": PASSWORD}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    assert wall()["can_review_quantities"] is True
    result = client.get(url + "/quantity-review")
    assert result.status_code == 200
    assert result.json()["can_view_demands"] is False
    assert result.json()["rows"][0]["reasons"] == ["requirement"]
