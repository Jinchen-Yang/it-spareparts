"""D-0079 需求去向与旧件返还分别核算，项目和单据同步读取有效事实。"""

from decimal import Decimal

from sqlalchemy import event, select

from app.config import get_settings
from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine
from app.services.maintenance_quantity_summary import project_quantities
from tests.boss_board_helpers import boss_client, make_project
from tests.test_maintenance_boss_board_return_summary import _demand
from tests.test_maintenance_demand_safe_delete import _admin_client
from tests.test_maintenance_return_metrics import _issue, _receipt


def _setup(db):
    project = make_project(db, "维保数量核对")
    part = DimPart(pn_std="QTY-RAM")
    db.add(part)
    db.commit()
    order = _demand(db, project, part, 1, "10")
    return project, part, order, f"/api/maintenance/boss-board/projects/{project.project_id}"


def test_project_quantities_batch_conflicts_do_not_multiply_or_leak_receipts(db, monkeypatch):
    """同一原单跨项目多笔实收只记一次冲突。单项目查询也须发现范围外的冲突。"""
    low, high = sorted(
        (make_project(db, "跨项目甲"), make_project(db, "跨项目乙")),
        key=lambda project: project.project_id,
    )
    part = DimPart(pn_std="QTY-BATCH")
    db.add(part)
    db.commit()
    for owner, other in ((low, high), (high, low)):
        order = _demand(db, owner, part, 1, "10")
        _receipt(db, owner, part, "1", source_order_id=order.raw_order_id).return_type = "unused"
        _receipt(db, other, part, "2", source_order_id=order.raw_order_id).return_type = "unused"
        _receipt(db, other, part, "3", source_order_id=order.raw_order_id).return_type = "unused"
    clean = _demand(db, low, part, 2, "7")
    _receipt(db, high, part, "90", source_order_id=clean.raw_order_id, status="voided")
    _receipt(db, high, part, "8").return_type = "unused"
    db.commit()
    ids = [low.project_id, high.project_id]
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if " AS ownership_conflict" in statement:
            statements.append(statement)

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        result = project_quantities(db, ids, wbdd_ready=True)
        # 语句总数不变也可能发生 SQL 内部逐单重复扫描。
        assert len(statements) == 1 and "EXISTS" not in statements[0]
        for pid, demand, received, unlinked in (
            (ids[0], "17.000", "6.000", "5.000"),
            (ids[1], "10.000", "14.000", "13.000"),
        ):
            summary = result[pid]
            assert summary["ownership_conflicts"] == 1 and summary["pending_return_qty"] is None
            assert summary["demand_qty"] == demand
            assert summary["unused_qty"] == received
            assert summary["unlinked_receipt_qty"] == unlinked
            assert project_quantities(db, [pid], wbdd_ready=True) == {pid: summary}

        statements.clear()
        monkeypatch.setattr(get_settings(), "maintenance_batch_receipt_conflicts", False)
        assert project_quantities(db, ids, wbdd_ready=True) == result
        assert len(statements) == 1 and "EXISTS" in statements[0]
    finally:
        event.remove(connection, "before_cursor_execute", capture)


def test_project_wall_card_and_orders_share_actual_cumulative_quantities(db):
    project, part, order, url = _setup(db)
    order.head_demand_qty = order.head_shipped_qty = order.head_returned_qty = 98
    line = db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id))
    line.returned_qty = line.pending_return_qty = line.consumed_qty = 99
    _issue(db, project, part, "5", no_return=False).demand_order_no = order.order_no
    _issue(db, project, part, "1", status="corrected", no_return=True, source_order_id=order.raw_order_id)
    _issue(db, project, part, "80", status="draft")
    _issue(db, project, part, "70", active=False)
    _receipt(db, project, part, "2", source_order_id=order.raw_order_id, occurred_at=None).return_type = "unused"
    _receipt(db, project, part, "3", source_order_id=order.raw_order_id, condition="成品").return_type = "replaced"
    _receipt(db, project, part, "90", status="voided")
    db.commit()
    expected = {
        "demand_qty": "10.000", "issued_qty": "6.000", "unused_qty": "2.000",
        "remaining_demand_qty": "2.000", "required_qty": "5.000", "exempt_qty": "1.000",
        "replaced_qty": "3.000", "pending_return_qty": "2.000", "unclassified_qty": "0.000",
        "pending_requirement_qty": "0.000", "unlinked_issue_qty": "0.000",
        "unlinked_receipt_qty": "0.000", "needs_review": False,
        "review_required_count": 0, "requirement_mismatch_count": 0, "ownership_conflicts": 0, "pending_order_count": 1,
    }
    client = boss_client(db)
    wall = client.get("/api/maintenance/boss-board/projects", params={
        "date_from": "2025-01-01", "date_to": "2025-01-31",
    }).json()["rows"]
    assert next(p for p in wall if p["project_id"] == project.project_id)["quantity_summary"] == expected
    assert client.get(url).json()["quantity_summary"] == expected
    summary = client.get(f"{url}/orders").json()["rows"][0]["return_summary"]
    assert summary["quantity_summary"] == expected
    assert summary["remaining_qty"] == "5.000"  # 原有收货容量
    admin = _admin_client(db)
    hit = admin.post("/api/maintenance/demands/search", json={"q": order.order_no}).json()["items"][0]
    detail = admin.get(f"/api/maintenance/demands/orders/{order.raw_order_id}/lines").json()
    assert hit["return_summary"] == detail["return_summary"] == summary


def test_uncertain_receipts_corrections_voids_and_new_demand_are_reflected(db):
    project, part, order, url = _setup(db)
    issue = _issue(db, project, part, "5", source_order_id=order.raw_order_id)
    receipt = _receipt(db, project, part, "3", source_order_id=order.raw_order_id, source="rkd_import")
    db.commit()
    client = boss_client(db)
    original = client.get(url).json()["quantity_summary"]
    assert original["unclassified_qty"] == "3.000"
    assert original["pending_requirement_qty"] == "5.000"
    assert original["needs_review"]
    assert original["pending_return_qty"] is original["remaining_demand_qty"] is None
    receipt.return_type = "replaced"
    issue.no_return = False
    issue.quantity = Decimal("4")
    db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id)).qty = 12
    db.commit()
    updated = client.get(url).json()["quantity_summary"]
    assert (updated["pending_return_qty"], updated["remaining_demand_qty"]) == ("1.000", "8.000")
    assert not updated["needs_review"]
    issue.is_active = False
    db.commit()
    excess = client.get(url).json()["quantity_summary"]
    assert excess["needs_review"] and excess["pending_return_qty"] is None
    assert excess["replaced_qty"] == "3.000"
    receipt.line_status = "voided"
    receipt.voided_at = receipt.occurred_at
    receipt.voided_by = "test"
    db.commit()
    final = client.get(url).json()["quantity_summary"]
    assert final["remaining_demand_qty"] == "12.000"
    assert final["pending_return_qty"] == final["issued_qty"] == final["replaced_qty"] == "0.000"


def test_only_unambiguous_own_project_links_count_on_a_specific_order(db):
    project, part, order, url = _setup(db)
    other = make_project(db, "不同维保项目")
    other_order = _demand(db, other, part, 1, "98")
    _issue(db, other, part, "98", no_return=False).demand_order_no = order.order_no
    _issue(db, project, part, "2", no_return=False).demand_order_no = order.order_no
    _issue(db, project, part, "1", no_return=True, source_order_id=other_order.raw_order_id)
    _issue(db, project, part, "1", no_return=False)
    _receipt(db, project, part, "1").return_type = "replaced"
    db.commit()
    client = boss_client(db)
    card = client.get(url).json()["quantity_summary"]
    assert (card["issued_qty"], card["pending_return_qty"]) == ("4.000", "2.000")
    assert (card["unlinked_issue_qty"], card["unlinked_receipt_qty"]) == ("2.000", "1.000")
    single = client.get(f"{url}/orders").json()["rows"][0]["return_summary"]["quantity_summary"]
    assert (single["issued_qty"], single["replaced_qty"]) == ("2.000", "0.000")
    # 同一项目内另有同号单，分页不能将仅有单号的领用算在任何一张单上。
    _demand(db, project, part, 1, "2")
    page = client.get(f"{url}/orders", params={"page_size": 1}).json()
    assert page["rows"][0]["return_summary"]["quantity_summary"]["issued_qty"] == "0.000"
    assert client.get(url).json()["quantity_summary"]["unlinked_issue_qty"] == "4.000"


def test_one_order_cannot_hide_a_different_orders_excess(db):
    project, part, first, url = _setup(db)
    second = _demand(db, project, part, 2, "12")
    _issue(db, project, part, "1", no_return=False, source_order_id=first.raw_order_id)
    _issue(db, project, part, "1", no_return=False, source_order_id=second.raw_order_id)
    _receipt(db, project, part, "2", source_order_id=first.raw_order_id).return_type = "replaced"
    db.commit()
    client = boss_client(db)
    progress = client.get(url).json()["quantity_summary"]
    assert progress["replaced_qty"] == progress["required_qty"] == "2.000"
    assert progress["needs_review"] and progress["pending_return_qty"] is None
    assert progress["remaining_demand_qty"] == "20.000"
    _issue(db, project, part, "10", no_return=True, source_order_id=first.raw_order_id)
    db.commit()
    progress = client.get(url).json()["quantity_summary"]
    assert progress["remaining_demand_qty"] is None
    assert progress["issued_qty"] == "12.000"


def test_zero_demand_and_corrupt_historical_receipt_do_not_claim_completion(db):
    project, part, order, url = _setup(db)
    db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id)).qty = 0
    db.commit()
    client = boss_client(db)
    progress = client.get(url).json()["quantity_summary"]
    assert progress["demand_qty"] == "0.000"
    assert progress["remaining_demand_qty"] is None and progress["needs_review"]
    _receipt(db, project, part, "NaN", source_order_id=order.raw_order_id, occurred_at=None).return_type = "unused"
    db.commit()
    progress = client.get(url).json()["quantity_summary"]
    assert progress["unused_qty"] is progress["remaining_demand_qty"] is None
