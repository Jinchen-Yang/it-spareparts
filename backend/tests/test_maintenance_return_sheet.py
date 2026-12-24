"""单项目领用退回表的页面与只读下载契约。"""
from datetime import date
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

from openpyxl import load_workbook
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine
from app.models.maintenance_project import MaintenanceProjectUserAssignment
from app.models.system import SysUser
from tests.boss_board_helpers import boss_client, client_for, make_project
from tests.test_maintenance_boss_board_return_summary import _demand
from tests.test_maintenance_demand_safe_delete import _admin_client
from tests.test_maintenance_quantity_summary import _setup
from tests.test_maintenance_return_metrics import _issue, _receipt


def _line(db, order, part, qty, **kwargs):
    line = FMaintenanceLine(
        order_id=order.id, raw_line_id=str(uuid4()), part_id=part.id,
        qty=Decimal(qty) if qty is not None else None, is_active=True,
        import_batch_id=order.import_batch_id, **kwargs,
    )
    db.add(line)
    return line


def _rows(client, url, **params):
    response = client.get(url + "/return-sheet", params=params)
    assert response.status_code == 200, response.text[:300]
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_grouped_by_original_order_and_part_and_reflects_saved_facts(db):
    project, part, order, url = _setup(db)
    second = DimPart(pn_std="OTHER-DISK")
    db.add(second)
    db.flush()
    order.head_demand_qty = order.head_shipped_qty = order.head_returned_qty = 98
    line = db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id))
    line.return_qty = 2
    line.consumed_qty = line.returned_qty = line.pending_return_qty = 99
    _line(db, order, part, "2")
    _line(db, order, second, "4", description="另一款")
    _issue(db, project, part, "5", no_return=False).demand_order_no = order.order_no
    _issue(db, project, part, "1", status="corrected", no_return=True, source_order_id=order.raw_order_id)
    _issue(db, project, part, "90", status="draft", source_order_id=order.raw_order_id)
    _issue(db, project, part, "80", active=False, source_order_id=order.raw_order_id)
    _receipt(db, project, part, "70", status="voided", source_order_id=order.raw_order_id).return_type = "unused"
    _receipt(db, project, part, "2", source_order_id=order.raw_order_id).return_type = "unused"
    ret = _receipt(db, project, part, "3", source_order_id=order.raw_order_id)
    ret.return_type = "replaced"
    db.commit()
    client = _admin_client(db)
    page = _rows(client, url)
    assert page["total"] == 2
    assert page["counts"] == {"all": 2, "pending": 1, "review": 0, "complete": 0}
    row, = _rows(client, url, q="qty-ram", status="pending")["rows"]
    assert row["status"] == "partial" and row["order_id"] == order.raw_order_id
    assert row["matched_demand"] and row["review_reason"] is None
    assert [row[k] for k in ("demand_qty", "issued_qty", "returned_qty", "replaced_qty",
                             "unused_qty", "required_qty", "pending_return_qty", "exempt_qty")] == [
        "12.000", "6.000", "5.000", "3.000", "2.000", "5.000", "2.000", "1.000",
    ]
    other, = _rows(client, url, q="另一款")["rows"]
    assert other["pn"] == "OTHER-DISK" and other["status"] == "not_issued"
    assert other["returned_qty"] == other["issued_qty"] == "0.000"
    line.qty, ret.qty = Decimal(11), Decimal(5)
    db.commit()
    complete, = _rows(client, url, status="complete")["rows"]
    assert complete["demand_qty"] == "13.000" and complete["returned_qty"] == "7.000"
    assert complete["pending_return_qty"] == "0.000"
    assert not _rows(client, url, status="pending")["rows"]


def test_no_part_or_no_order_is_kept_separate_and_wrong_pn_cannot_cancel_debt(db):
    project, part, order, url = _setup(db)
    other = DimPart(pn_std="DISK")
    db.add(other)
    db.flush()
    _issue(db, project, part, "3", no_return=False, source_order_id=order.raw_order_id)
    _receipt(db, project, other, "2", source_order_id=order.raw_order_id).return_type = "replaced"
    _receipt(db, project, None, "1", pn=part.pn_std, source_order_id=order.raw_order_id).return_type = "replaced"
    _receipt(db, project, part, "1").return_type = "unused"
    _issue(db, project, part, "7", no_return=False)
    db.commit()
    client = _admin_client(db)
    rows = _rows(client, url)["rows"]
    assert len(rows) == 4
    matched, = (r for r in rows if r["matched_demand"])
    assert matched["returned_qty"] == "0.000" and matched["issued_qty"] == "3.000"
    assert matched["pending_return_qty"] == "3.000"
    assert matched["status"] == "none"
    review = _rows(client, url, status="review")["rows"]
    assert len(review) == 3
    assert all(r["demand_qty"] is None and r["pending_return_qty"] is None and r["review_reason"] for r in review)
    unlinked, = (r for r in review if not r["order_id"])
    assert unlinked["issued_qty"] == "7.000" and unlinked["unused_qty"] == "1.000"


def test_same_number_orders_unknown_return_type_and_exempt(db):
    project, part, order, url = _setup(db)
    second = _demand(db, project, part, 2, "8")
    second.order_no = order.order_no
    _issue(db, project, part, "2", no_return=True, source_order_id=order.raw_order_id)
    _issue(db, project, part, "3", no_return=False, source_order_id=second.raw_order_id)
    ambiguous = _issue(db, project, part, "6", no_return=False)
    ambiguous.demand_order_no = order.order_no
    ret = _receipt(db, project, part, "1.25", source_order_id=second.raw_order_id)
    db.commit()
    client = _admin_client(db)
    rows = {r["order_id"]: r for r in _rows(client, url)["rows"]}
    assert set(rows) == {order.raw_order_id, second.raw_order_id, None}
    assert rows[None]["issued_qty"] == "6.000"
    assert rows[order.raw_order_id]["duplicate_order_no"]
    assert rows[order.raw_order_id]["status"] == "review"
    assert rows[order.raw_order_id]["pending_return_qty"] is None
    assert "领用关联" in rows[order.raw_order_id]["review_reason"]
    ambiguous.is_active = False
    db.commit()
    exempt, = _rows(client, url, status="exempt")["rows"]
    assert exempt["order_id"] == order.raw_order_id
    before = rows[second.raw_order_id]
    assert before["can_review_order"]
    assert before["unclassified_qty"] == "1.250" and before["returned_qty"] == "1.250"
    assert before["pending_return_qty"] is None and before["status"] == "review"
    response = client.get(url + "/return-sheet.xlsx", params={"status": "review"})
    book = load_workbook(BytesIO(response.content))
    header, row = list(book["领用退回表"].values)
    result = dict(zip(header, row))
    assert result["退回数量"] == result["未分类实收"] == 1.25
    assert result["待返旧件"] is None
    book.close()
    ret.return_type = "unused"
    db.commit()
    after, = _rows(client, url, status="none")["rows"]
    assert after["returned_qty"] == "1.250" and after["pending_return_qty"] == "3.000"


def test_xlsx_is_all_filtered_rows_numeric_safe_and_same_order(db):
    project, part, order, url = _setup(db)
    line = db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id))
    line.description = "=1+2"
    order.linked_sales_order_no = "XSDD-2025"
    order.salesperson = "合成销售"
    other = _demand(db, project, part, 2, "8")
    _demand(db, project, part, 3, "7")
    for o in (order, other):
        _issue(db, project, part, "2", no_return=False, source_order_id=o.raw_order_id)
    _receipt(db, project, part, "0.75", source_order_id=order.raw_order_id).return_type = "replaced"
    _receipt(db, project, part, "1.5", source_order_id=order.raw_order_id).return_type = "unused"
    db.commit()
    client = _admin_client(db)
    params = {"q": "QTY-RAM", "status": "pending"}
    assert _rows(client, url, q="xsdd-2025")["total"] == 1
    first = _rows(client, url, page_size=1, **params)
    assert len(first["rows"]) == 1 and first["total"] == 2
    response = client.get(url + "/return-sheet.xlsx", params=params)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-export-row-count"] == "2"
    assert "attachment" in response.headers["content-disposition"]
    book = load_workbook(BytesIO(response.content))
    sheet = book["领用退回表"]
    header, *records = list(sheet.values)
    assert header[1:13] == ("维保单号", "制单日期", "XSDD", "需求类型", "仓库", "销售人员",
                            "业务类型", "PN", "描述", "需求数量", "领用数量", "退回数量")
    assert len(records) == 2 and records[0][1] == first["rows"][0]["order_no"]
    record, = (dict(zip(header, values)) for values in records if values[1] == order.order_no)
    assert record["销售人员"] == "合成销售" and record["描述"] == "'=1+2"
    assert [record[k] for k in ("需求数量", "领用数量", "退回数量", "已返旧件", "未使用退回", "待返旧件")] == [
        10, 2, 2.25, 0.75, 1.5, 1.25,
    ]
    assert not any(c.data_type == "f" for row in sheet for c in row)
    assert sheet.auto_filter.ref and sheet.freeze_panes == "C2"
    assert sheet["A2"].fill.patternType == "solid"
    book.close()


def test_scope_and_conflicts_are_identical_for_display_and_download(db):
    _, part, order, url = _setup(db)
    other = make_project(db, "别的项目")
    _receipt(db, other, part, "3", source_order_id=order.raw_order_id).return_type = "replaced"
    db.commit()
    denied = client_for(db, username="sheet-out", overrides={
        "page_maintenance": True, "own_maintenance_projects_only": True,
    })
    for suffix in ("/return-sheet", "/return-sheet.xlsx"):
        assert denied.get(url + suffix).status_code == 404
    client = _admin_client(db)
    row, = _rows(client, url)["rows"]
    assert row["status"] == "review" and row["pending_return_qty"] is None
    assert row["returned_qty"] == "0.000"
    assert other.project_id not in str(row)


def test_active_demand_only_sort_by_date_and_no_empty_phantom_line(db):
    project, part, order, url = _setup(db)
    line = db.scalar(select(FMaintenanceLine).where(FMaintenanceLine.order_id == order.id))
    line.is_active = False
    _issue(db, project, part, "3", no_return=False, source_order_id=order.raw_order_id)
    later = _demand(db, project, part, 2, "8")
    earlier = _demand(db, project, part, 3, "7")
    later.order_date, earlier.order_date = date(2026, 2, 1), date(2026, 1, 1)
    _line(db, earlier, part, None)
    db.commit()
    client = _admin_client(db)
    rows = _rows(client, url)["rows"]
    assert [row["order_id"] for row in rows] == [earlier.raw_order_id, later.raw_order_id, order.raw_order_id]
    assert rows[0]["demand_qty"] is None and rows[0]["status"] == "review"
    assert rows[-1]["issued_qty"] == "3.000" and not rows[-1]["matched_demand"]


def test_unresolved_issue_cannot_make_a_candidate_look_settled(db):
    project, part, order, url = _setup(db)
    _issue(db, project, part, "1", no_return=False, source_order_id=order.raw_order_id)
    _receipt(db, project, part, "1", source_order_id=order.raw_order_id).return_type = "replaced"
    ambiguous = _issue(db, project, part, "2", no_return=False, source_order_id=order.raw_order_id)
    ambiguous.demand_order_no = "WBDD-CONFLICT"
    db.commit()
    client = _admin_client(db)
    row, = _rows(client, url, q=order.order_no)["rows"]
    assert row["status"] == "review" and row["pending_return_qty"] is None
    assert row["issued_qty"] == "1.000"
    ambiguous.demand_order_no = order.order_no
    db.commit()
    row, = _rows(client, url, status="partial")["rows"]
    assert row["issued_qty"] == "3.000" and row["pending_return_qty"] == "2.000"


def test_concurrent_receipt_and_demand_change_during_download_uses_one_snapshot(db):
    project, part, order, url = _setup(db)
    _issue(db, project, part, "4", no_return=False, source_order_id=order.raw_order_id)
    receipt = _receipt(db, project, part, "1", source_order_id=order.raw_order_id)
    receipt.return_type = "replaced"
    db.commit()
    client = _admin_client(db)
    engine = db.get_bind()
    order_id, receipt_id = order.id, receipt.rkd_line_id
    seen = []

    def update_during_read(conn, cursor, sql, params, context, many):
        if seen or "FROM maintenance_site_issue_line" not in sql:
            return
        seen.append(conn.get_isolation_level())
        with Session(engine) as writer:
            writer.execute(update(FMaintenanceLine).where(FMaintenanceLine.order_id == order_id).values(qty=7))
            writer.execute(update(type(receipt)).where(type(receipt).rkd_line_id == receipt_id).values(qty=3))
            writer.commit()

    event.listen(engine, "after_cursor_execute", update_during_read)
    try:
        response = client.get(url + "/return-sheet.xlsx")
        assert response.status_code == 200
    finally:
        event.remove(engine, "after_cursor_execute", update_during_read)
    assert seen == ["REPEATABLE READ"]
    book = load_workbook(BytesIO(response.content))
    header, values = list(book.active.values)
    snapshot = dict(zip(header, values))
    assert (snapshot["需求数量"], snapshot["退回数量"]) == (10, 1)
    book.close()
    row, = _rows(client, url)["rows"]
    assert (row["demand_qty"], row["returned_qty"]) == ("7.000", "3.000")


def test_assigned_viewer_sees_totals_without_issue_details_or_costs(db):
    project, part, order, url = _setup(db)
    issue = _issue(db, project, part, "2", source_order_id=order.raw_order_id)
    db.commit()
    viewer = boss_client(db, "ledger-viewer", with_cost=False, with_profit=False)
    assert viewer.get(url + "/return-sheet").status_code == 404
    user = db.scalar(select(SysUser).where(SysUser.username == "ledger-viewer"))
    db.add(MaintenanceProjectUserAssignment(
        assignment_id=str(uuid4()), project_id=project.project_id, responsibility_type="viewer",
        user_id=user.id, source_manager_text=user.username, assigned_by="board-test",
        assignment_reason="限定范围", version=1,
    ))
    db.commit()
    row, = _rows(viewer, url)["rows"]
    assert row["status"] == "review" and row["issued_qty"] == "2.000"
    assert not row["can_review_order"]
    assert issue.issue_line_id not in str(row) and "cost" not in str(row)
    full = _admin_client(db)
    assert _rows(full, url)["rows"][0]["can_review_order"]
    workbook = load_workbook(BytesIO(viewer.get(url + "/return-sheet.xlsx").content))
    assert "成本" not in str(list(workbook.active.values))
    workbook.close()


def test_one_part_over_received_does_not_offset_another_and_invalid_qty_stays_unknown(db):
    project, part, order, url = _setup(db)
    second = DimPart(pn_std="SECOND")
    db.add(second)
    db.flush()
    _line(db, order, second, "4")
    _issue(db, project, part, "1", no_return=False, source_order_id=order.raw_order_id)
    _issue(db, project, second, "2", no_return=False, source_order_id=order.raw_order_id)
    ret = _receipt(db, project, part, "3", source_order_id=order.raw_order_id)
    ret.return_type = "replaced"
    db.commit()
    client = _admin_client(db)
    extra, = _rows(client, url, status="review")["rows"]
    assert extra["pending_return_qty"] is None and extra["returned_qty"] == "3.000"
    assert not extra["can_review_order"]
    pending, = _rows(client, url, status="pending")["rows"]
    assert pending["pn"] == "SECOND" and pending["pending_return_qty"] == "2.000"
    ret.qty = Decimal("NaN")
    db.commit()
    invalid, = _rows(client, url, status="review")["rows"]
    assert invalid["returned_qty"] is None and invalid["pending_return_qty"] is None
