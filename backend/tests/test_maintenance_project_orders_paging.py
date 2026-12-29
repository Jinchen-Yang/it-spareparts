"""项目需求单只返回本页内容，稳定身份和同号标记在完整授权筛选集上判定。"""

from datetime import date

from sqlalchemy import select

from app.models.system import SysUser
from tests.boss_board_helpers import assign, boss_client, client_for, import_wbdd, make_project
from tests.test_maintenance_demand_project_scope import _assign_manager


def test_duplicate_numbers_and_same_date_have_stable_order_across_pages(db, tmp_path):
    project = make_project(db)
    orders = import_wbdd(db, tmp_path, orders=3)
    for order in orders:
        order.order_date = date(2026, 10, 20)
        order.order_no = "WBDD-SAME"
        assign(db, order, project)

    client = boss_client(db, with_cost=False)
    url = f"/api/maintenance/boss-board/projects/{project.project_id}/orders"
    ids = sorted(order.raw_order_id for order in orders)
    for page, expected in enumerate(ids, 1):
        response = client.get(url, params={"page_size": 1, "page": page})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        data = response.json()
        assert "selected_order" not in data
        assert data["total"] == 3
        assert (data["page"], data["page_size"]) == (page, 1)
        assert [row["source_order_id"] for row in data["rows"]] == [expected]
        row = data["rows"][0]
        assert row["duplicate_order_no"] is True
        assert row["known_apply_cost_inc_tax"]["state"] == "restricted"


def test_selection_is_checked_against_the_filtered_authorized_set_even_on_empty_pages(
    db, tmp_path,
):
    project = make_project(db, "我的项目")
    other = make_project(db, "其他项目")
    first, second, private = import_wbdd(db, tmp_path, orders=3)
    for index, order in enumerate([first, second, private], 1):
        order.order_date = date(2026, 10, index)
        order.order_no = "WBDD-SAME"
        order.linked_sales_order_no = "XSDD-1" if order is first else "XSDD-2"
        assign(db, order, other if order is private else project)
    client = client_for(db, username="orders-scoped", overrides={
        "page_maintenance": True, "own_maintenance_projects_only": True,
    })
    user = db.scalar(select(SysUser).where(SysUser.username == "orders-scoped"))
    _assign_manager(db, project=project, user=user, assigned_by="tester")
    url = f"/api/maintenance/boss-board/projects/{project.project_id}/orders"
    params = {"selected_source_order_id": first.raw_order_id, "page_size": 1}
    expected = {
        "source_order_id": first.raw_order_id,
        "order_no": first.order_no,
        "duplicate_order_no": True,
    }
    for page in (1, 3):
        response = client.get(url, params={**params, "page": page})
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert [row["source_order_id"] for row in data["rows"]] == (
            [second.raw_order_id] if page == 1 else []
        )
        assert data["selected_order"] == expected

    for selected in (first.raw_order_id, private.raw_order_id, "unknown"):
        data = client.get(url, params={
            "contract_no": "2", "selected_source_order_id": selected,
        }).json()
        assert data["total"] == 1
        assert data["rows"][0]["duplicate_order_no"] is False
        assert data["selected_order"] is None

    denied = client.get(
        f"/api/maintenance/boss-board/projects/{other.project_id}/orders",
        params={"selected_source_order_id": private.raw_order_id},
    )
    assert denied.status_code == 404
    assert private.raw_order_id not in denied.text


def test_selected_order_leaves_unassigned_bucket_after_assignment(db, tmp_path):
    project = make_project(db)
    order, = import_wbdd(db, tmp_path)
    client = boss_client(db)
    url = "/api/maintenance/boss-board/projects/unassigned/orders"
    params = {"selected_source_order_id": order.raw_order_id}
    before = client.get(url, params=params)
    assert before.status_code == 200
    assert before.json()["selected_order"]["source_order_id"] == order.raw_order_id
    assign(db, order, project)
    after = client.get(url, params=params)
    assert after.status_code == 200
    assert after.json() == {
        "total": 0, "page": 1, "page_size": 20, "rows": [], "selected_order": None,
    }
