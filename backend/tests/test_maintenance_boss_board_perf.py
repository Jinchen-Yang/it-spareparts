"""M3-4：看板 SQL 计数门（plan v1.3 §2.5）——查询数与项目规模无关（禁 N+1）。

模仿 tests/test_maintenance_roundtrip_performance.py 的 _count_sql 计数法。
"""
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest
from sqlalchemy import event

from app.config import get_settings
from app.db import engine
from app.models.maintenance_project import MaintenanceProject
from tests.boss_board_helpers import assign, boss_client, import_wbdd, make_project


@pytest.fixture(autouse=True)
def _flag_on():
    settings = get_settings()
    original = settings.maintenance_boss_dashboard_enabled
    settings.maintenance_boss_dashboard_enabled = True
    try:
        yield
    finally:
        settings.maintenance_boss_dashboard_enabled = original


@dataclass
class _SqlCount:
    selects: int = 0
    total: int = 0
    statements: list = field(default_factory=list)


@contextmanager
def count_sql():
    counter = _SqlCount()

    def before(conn, cursor, statement, parameters, context, executemany):
        verb = statement.strip().split(None, 1)[0].upper() if statement.strip() else ""
        counter.total += 1
        if verb == "SELECT":
            counter.selects += 1
        counter.statements.append(verb)

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", before)


def _seed_projects(db, n: int, prefix: str) -> list[MaintenanceProject]:
    projects = [
        MaintenanceProject(project_id=str(uuid.uuid4()),
                           project_code=f"{prefix}-{i:04d}",
                           display_name=f"{prefix}-{i:04d}",
                           lifecycle_status="ongoing")
        for i in range(n)
    ]
    db.add_all(projects)
    db.commit()
    return projects


@pytest.mark.parametrize(("start", "end"), [(1, 20), (100, 1000)])
def test_projects_list_query_count_is_independent_of_project_count(db, start, end):
    """同一 page_size 下，单页内增长和跨页增长均不增加 SELECT 数。"""
    _seed_projects(db, start, "initial")
    client = boss_client(db)
    with count_sql() as small:
        resp = client.get("/api/maintenance/boss-board/projects",
                          params={"page_size": 20})
    assert resp.status_code == 200
    small_selects = small.selects

    _seed_projects(db, end - start, "added")
    with count_sql() as large:
        resp = client.get("/api/maintenance/boss-board/projects",
                          params={"page_size": 20})
    assert resp.status_code == 200
    assert len(resp.json()["rows"]) <= 21          # 20 项目 + 未归属桶
    assert large.selects == small_selects, (small_selects, large.selects)
    assert large.selects <= 40


def test_projects_list_query_count_is_independent_of_page_size(db, tmp_path):
    """同一数据集下，page_size 20 与 100 的 SELECT 数相同（逐行无额外查询）。"""
    _seed_projects(db, 200, "PS")
    client = boss_client(db)
    with count_sql() as small:
        client.get("/api/maintenance/boss-board/projects", params={"page_size": 20})
    with count_sql() as big:
        client.get("/api/maintenance/boss-board/projects", params={"page_size": 100})
    assert big.selects == small.selects, (small.selects, big.selects)


def test_drilldown_query_counts_bounded(db, tmp_path):
    proj = make_project(db)
    orders = import_wbdd(db, tmp_path, orders=5, lines_per_order=4)
    for order in orders:
        assign(db, order, proj)
    client = boss_client(db)
    with count_sql() as od:
        resp = client.get(
            f"/api/maintenance/boss-board/projects/{proj.project_id}/orders",
            params={"page_size": 20})
    assert resp.status_code == 200 and resp.json()["total"] == 5
    # 单据行的逐单成本/行数查询与页大小成正比，但每单常数条，设上限防回归
    assert od.selects <= 30, od.selects
    with count_sql() as ln:
        resp = client.get(
            f"/api/maintenance/boss-board/orders/{orders[0].raw_order_id}/lines",
            params={"page_size": 20})
    assert resp.status_code == 200 and resp.json()["total"] == 4
    assert ln.selects <= 12, ln.selects


def test_summary_and_health_query_counts_bounded(db, tmp_path):
    import_wbdd(db, tmp_path, orders=3, lines_per_order=2)
    client = boss_client(db)
    with count_sql() as summary:
        client.get("/api/maintenance/boss-board/summary")
    assert summary.selects <= 20, summary.selects
    with count_sql() as health:
        client.get("/api/maintenance/boss-board/health")
    assert health.selects <= 20, health.selects


def test_cost_ratio_reuses_the_costs_calculated_for_sorting(db):
    """按成本率排序不应对本页项目重复查询同一批申请成本。"""
    _seed_projects(db, 4, "WALL")
    client = boss_client(db)
    statements = []

    def before(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if "maintenance_manual_cost_override" in sql and "group by" in sql:
            statements.append("cost")
        if "from maintenance_project_contract " in " ".join(sql.split()):
            statements.append("contract")

    event.listen(engine, "before_cursor_execute", before)
    try:
        counts = {}
        for sort in ("name", "cost_ratio"):
            statements.clear()
            response = client.get("/api/maintenance/boss-board/projects",
                                  params={"page_size": 2, "sort": sort})
            assert response.status_code == 200 and response.json()["total"] == 4
            counts[sort] = {metric: statements.count(metric) for metric in ("cost", "contract")}
        assert counts["cost_ratio"] == counts["name"]
        assert all(counts["name"].values())
    finally:
        event.remove(engine, "before_cursor_execute", before)


@pytest.mark.parametrize("cost,profit", [(False, False), (True, False), (False, True)])
def test_wall_does_not_read_hidden_card_amounts(db, monkeypatch, cost, profit):
    """无金额权限时跳过不参与排序和展示的成本、回款查询。"""
    from app.services import maintenance_boss_board as board

    def forbidden(*args, **kwargs):
        pytest.fail("无权显示的金额不应参与本页查询")

    _seed_projects(db, 2, "HIDDEN")
    if not cost:
        monkeypatch.setattr(board, "_card_cost_ex_tax", forbidden)
        monkeypatch.setattr(board, "_card_expense_and_requisition_costs", forbidden)
    # 仅勾选利润而缺少成本权限时，runtime_safe 也会关闭利润权限。
    if not (cost and profit):
        monkeypatch.setattr(board, "_card_collections", forbidden)
    client = boss_client(db, with_cost=cost, with_profit=profit)
    response = client.get("/api/maintenance/boss-board/projects", params={"sort": "name"})
    assert response.status_code == 200
    assert response.json()["total"] == 2
    for row in response.json()["rows"]:
        for field in ("expense_cost_inc_tax", "requisition_cost_inc_tax"):
            assert (row[field]["state"] == "restricted") is (not cost)
        assert row["collection_preview_inc_tax"]["state"] == "restricted"
        assert row["cost_ratio_pct"]["state"] == "restricted"
        assert row["card_status"] is None
