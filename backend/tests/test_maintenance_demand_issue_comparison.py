from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import MaintenanceSiteIssue
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.maintenance_demands import void_fast
from tests.boss_board_helpers import boss_client, client_for, manager_client
from tests.test_maintenance_analytics import _project
from tests.test_maintenance_return_metrics import _issue
from tests.test_maintenance_site_auto_identity import _append
from tests.test_maintenance_site_issue_facts import _apply_site_workbook, _site_workbook
from tests.test_maintenance_wbdd_import_api import _upload
from tests.test_manual_site_issue_api import _create_body, _line_payload
from tests.wbdd_fixtures import COLUMNS_91, make_rows, write_workbook


SEARCH = "/api/maintenance/site-issues/search"


@pytest.fixture
def scenario(db, tmp_path):
    client = client_for(db, username="diff-admin", role="admin")
    [row] = make_rows(orders=1, lines_per_order=1)
    row.update({"销售订单": "", "需求单号": "WBDD-20260920-1",
                "需求明细.需求数量": "10", "需求明细.退货数量": "1"})

    def upload(name, **changes):
        path = write_workbook(str(tmp_path / f"{name}.xlsx"), COLUMNS_91, [{**row, **changes}])
        response = _upload(client, path)
        assert response.status_code == 200, response.text

    upload("original")
    order = db.scalar(select(FMaintenanceOrder))
    demand = db.scalar(select(FMaintenanceLine))
    assignment = db.scalar(select(MaintenanceSourceOrderAssignment).where(
        MaintenanceSourceOrderAssignment.source_order_id == order.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    ))
    if assignment is None:
        project = _project(db, "DIFF-PROJECT")
        db.add(MaintenanceSourceOrderAssignment(
            assignment_id=str(uuid4()), project_id=project.project_id,
            source_order_id=order.raw_order_id, is_active=True, created_by="synthetic",
        ))
    else:
        project = db.get(MaintenanceProject, assignment.project_id)
    part = db.get(DimPart, demand.part_id)

    def issue(qty="2", *, project=project, status="confirmed", active=True, day=12):
        line = _issue(db, project, part, qty, status=status, active=active,
                      issue_date=date(2026, 9, day), source_order_id=order.raw_order_id)
        line.source_line_id = demand.raw_line_id
        line.demand_order_no = order.order_no
        return line

    def search(project_id=project.project_id, **filters):
        response = client.post(SEARCH, json={"project_id": project_id, **filters})
        assert response.status_code == 200, response.text
        return {line["issue_line_id"]: line for issue in response.json()["rows"] for line in issue["lines"]}

    return client, project, order, demand, issue, upload, search


def test_web_create_and_edit_using_only_order_number(db, scenario):
    client, project, order, demand, _, _, search = scenario
    part = db.get(DimPart, demand.part_id)
    db.commit()
    body = _create_body([part], key="diff-web-create", quantity="2")
    body["lines"][0]["demand_order_no"] = order.order_no
    created = client.post(f"/api/maintenance/site-issues/projects/{project.project_id}/manual", json=body)
    assert created.status_code == 201, created.text
    document = created.json()
    line_id = document["lines"][0]["issue_line_id"]
    assert document["lines"][0]["source_line_id"] is None
    assert document["lines"][0]["source_order_id"] is None
    comparison = search()[line_id]["demand_comparison"]
    assert comparison["status"] == "matched"
    assert comparison["match_basis"] == "order_and_part"
    assert Decimal(comparison["issued_quantity"]) == 2
    assert Decimal(comparison["difference"]) == 8

    updated = client.patch(f"/api/maintenance/site-issues/manual/{document['issue_id']}", json={
        "project_id": project.project_id, "version": document["version"], "idempotency_key": "diff-web-edit",
        "issue_date": body["issue_date"], "reason": "数量更正",
        "lines": [_line_payload(part, "4", issue_line_id=line_id, demand_order_no=order.order_no)],
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["workflow_status"] == "corrected"
    assert updated.json()["lines"][0]["demand_order_no"] == order.order_no
    comparison = search()[line_id]["demand_comparison"]
    assert Decimal(comparison["issued_quantity"]) == 4
    assert Decimal(comparison["difference"]) == 6


def test_site_workbook_new_issue_uses_order_number_without_inventing_line_identity(db, scenario):
    _, project, order, demand, _, _, search = scenario
    part = db.get(DimPart, demand.part_id)
    db.commit()
    book, _, _, _ = _site_workbook(db, project)
    _append(book, part.pn_std, no=order.order_no, when="2026-09-20", qty=3)
    _apply_site_workbook(db, project, book)
    db.commit()

    [line] = search().values()
    assert line["source_order_id"] is None and line["source_line_id"] is None
    comparison = line["demand_comparison"]
    assert comparison["match_basis"] == "order_and_part"
    assert Decimal(comparison["issued_quantity"]) == 3
    assert Decimal(comparison["difference"]) == 7


def test_overwrite_keeps_split_issue_facts_and_uses_unfiltered_cumulative_quantity(db, scenario):
    _, _, _, _, issue, upload, search = scenario
    first = issue("2.125", day=11)
    second = issue("3.250", status="corrected")
    second.source_order_id = second.source_line_id = None
    issue("20", status="draft")
    issue("20", status="void")
    issue("20", active=False)
    db.commit()

    def check(expected, difference):
        db.refresh(first)
        db.refresh(second)
        versions = (first.version, second.version)
        response = search(issue_id=second.issue_id, page_size=1, workflow_statuses=["corrected"])
        assert list(response) == [second.issue_line_id]
        result = response[second.issue_line_id]
        assert Decimal(result["quantity"]) == Decimal("3.250")
        comparison = result["demand_comparison"]
        assert comparison["status"] == "matched"
        assert comparison["match_basis"] == "order_and_part"
        assert Decimal(comparison["demand_quantity"]) == Decimal(expected)
        assert Decimal(comparison["issued_quantity"]) == Decimal("5.375")
        assert Decimal(comparison["difference"]) == Decimal(difference)
        exact = search(issue_id=first.issue_id)[first.issue_line_id]["demand_comparison"]
        assert exact == {**comparison, "match_basis": "wbdd_line"}
        db.refresh(first)
        db.refresh(second)
        assert (first.quantity, second.quantity, first.version, second.version) == (
            Decimal("2.125"), Decimal("3.250"), *versions,
        )

    check("10", "4.625")
    upload("increased", **{"需求明细.需求数量": "12", "需求明细.序号": "88"})
    check("12", "6.625")
    upload("decreased", **{"需求明细.需求数量": "4", "需求明细.序号": "99"})
    check("4", "-1.375")
    upload("zero", **{"需求明细.需求数量": "0"})
    check("0", "-5.375")


@pytest.mark.parametrize("kind", ["source_cancelled", "line_voided", "tombstone", "quantity_unknown", "partial_unknown"])
def test_ineligible_demand_never_becomes_zero_or_mutates_issue(db, scenario, monkeypatch, kind):
    _, project, order, demand, issue, upload, search = scenario
    monkeypatch.setattr(get_settings(), "maintenance_cutover_enabled", False)
    first = issue()
    first.source_order_id = first.source_line_id = None
    if kind == "tombstone":
        other_project = _project(db, "DIFF-VOID-OTHER")
        foreign = issue(project=other_project, qty="99")
        foreign.source_order_id = foreign.source_line_id = None
    db.commit()
    if kind == "source_cancelled":
        upload("cancelled", 数据状态="已取消")
    elif kind == "line_voided":
        demand.is_active = False
    elif kind == "tombstone":
        void_fast(db, source_order_ids=[order.raw_order_id], reason="合成需求作废",
                  operated_by="diff-admin", allowed_project_ids={project.project_id})
    elif kind == "quantity_unknown":
        demand.qty = None
    else:
        db.add(FMaintenanceLine(raw_line_id=uuid4().hex, order_id=order.id, part_id=demand.part_id,
                                qty=None, import_batch_id=demand.import_batch_id))
    db.commit()
    db.refresh(first)
    version = first.version
    expected = {"source_cancelled": "order_voided", "tombstone": "order_voided",
                "line_voided": "line_voided", "quantity_unknown": "invalid_demand_quantity",
                "partial_unknown": "invalid_demand_quantity"}
    comparison = search()[first.issue_line_id]["demand_comparison"]
    assert comparison["status"] == expected[kind]
    assert comparison["difference"] is None
    if kind in {"quantity_unknown", "partial_unknown"}:
        assert comparison["demand_quantity"] is None
    assert Decimal(comparison["issued_quantity"]) == 2
    if kind == "tombstone":
        other = search(project_id=other_project.project_id)[foreign.issue_line_id]["demand_comparison"]
        assert other["status"] == "demand_not_found"
        assert other["demand_order_no"] is None and other["issued_quantity"] is None
    db.refresh(first)
    assert first.is_active and first.quantity == 2 and first.version == version
    assert db.get(MaintenanceSiteIssue, first.issue_id).normalized_status == "confirmed"


def test_unproven_and_conflicting_references_do_not_invent_totals(db, scenario):
    _, _, order, demand, issue, _, search = scenario
    matched = issue()
    conflict = issue()
    conflict.source_order_id = "conflicting-source-order"
    wrong_no = issue()
    wrong_no.demand_order_no = "WBDD-WRONG"
    wrong_part = issue()
    other_part = DimPart(pn_std="SYN-DIFF-WRONG-PART")
    db.add(other_part)
    db.flush()
    wrong_part.part_id = other_part.id
    order_only = issue()
    order_only.source_order_id = order_only.source_line_id = None
    missing = issue()
    missing.source_line_id = "missing-source-line"
    line_only = issue()
    line_only.source_order_id = line_only.demand_order_no = None
    db.commit()

    rows = search()
    expected = {conflict.issue_line_id: "conflicting_reference", wrong_no.issue_line_id: "conflicting_reference",
                wrong_part.issue_line_id: "conflicting_reference", missing.issue_line_id: "demand_not_found",
                line_only.issue_line_id: "missing_order_reference"}
    for line_id, status in expected.items():
        comparison = rows[line_id]["demand_comparison"]
        assert comparison["status"] == status
        assert comparison["difference"] is None
        assert comparison["issued_quantity"] is None
    assert rows[order_only.issue_line_id]["demand_order_no"] == order.order_no
    for line in (matched, order_only):
        comparison = rows[line.issue_line_id]["demand_comparison"]
        assert comparison["status"] == "group_has_unresolved_issues"
        assert Decimal(comparison["issued_quantity"]) == 4
        assert comparison["difference"] is None


def test_cross_project_keys_and_existing_route_permissions(db, scenario):
    _, project, _, _, issue, _, search = scenario
    other = _project(db, "DIFF-OTHER")
    local = issue()
    foreign = issue(project=other, qty="99")
    foreign.source_order_id = foreign.source_line_id = None
    db.commit()
    comparison = search(project_id=other.project_id)[foreign.issue_line_id]["demand_comparison"]
    assert comparison["status"] == "demand_not_found"
    assert comparison["demand_quantity"] is None
    assert comparison["demand_order_no"] is None
    assert Decimal(search()[local.issue_line_id]["demand_comparison"]["issued_quantity"]) == 2
    for client in (manager_client(db), boss_client(db, with_cost=False)):
        response = client.post(SEARCH, json={"project_id": project.project_id})
        assert response.status_code == 403
        assert "demand_comparison" not in response.text


def test_repeated_order_number_and_part_are_not_lineage(db, scenario):
    _, project, order, demand, issue, _, search = scenario
    twin = FMaintenanceOrder(
        raw_order_id=str(uuid4()), order_no=order.order_no, data_status="已生效",
        order_date=order.order_date, import_batch_id=order.import_batch_id,
    )
    db.add(twin)
    db.flush()
    db.add_all([
        MaintenanceSourceOrderAssignment(
            assignment_id=str(uuid4()), project_id=project.project_id,
            source_order_id=twin.raw_order_id, is_active=True, created_by="synthetic",
        ),
        FMaintenanceLine(raw_line_id=str(uuid4()), order_id=twin.id, line_no=demand.line_no,
                         part_id=demand.part_id, qty=Decimal("77"), import_batch_id=demand.import_batch_id),
    ])
    exact = issue()
    reference_only = issue()
    reference_only.source_order_id = None
    reference_only.source_line_id = None
    db.commit()

    rows = search()
    comparison = rows[exact.issue_line_id]["demand_comparison"]
    assert comparison["status"] == "group_has_unresolved_issues"
    assert Decimal(comparison["demand_quantity"]) == 10
    assert Decimal(comparison["issued_quantity"]) == 2
    assert comparison["difference"] is None
    pending = rows[reference_only.issue_line_id]["demand_comparison"]
    assert pending["status"] == "ambiguous_order_reference" and pending["difference"] is None


def test_duplicate_pn_counts_all_and_only_active_demand_lines(db, scenario):
    _, _, order, demand, issue, _, search = scenario
    first = issue("2")
    for qty, active in [("7", True), ("99", False)]:
        db.add(FMaintenanceLine(raw_line_id=uuid4().hex, order_id=order.id, part_id=demand.part_id,
                                qty=Decimal(qty), is_active=active, import_batch_id=demand.import_batch_id))
    db.commit()

    comparison = search()[first.issue_line_id]["demand_comparison"]
    assert comparison["match_basis"] == "wbdd_line"
    assert Decimal(comparison["demand_quantity"]) == 17
    assert Decimal(comparison["difference"]) == 15


def test_same_project_same_part_wbdd_line_move_is_not_a_new_link(db, scenario):
    _, project, order, demand, issue, _, search = scenario
    exact_head = issue("7")
    exact_number = issue("8")
    exact_number.source_order_id = None
    line_only = issue("9")
    line_only.source_order_id = line_only.demand_order_no = None
    number_only = issue("2")
    number_only.source_order_id = number_only.source_line_id = None
    other_order = FMaintenanceOrder(
        raw_order_id=uuid4().hex, order_no="WBDD-SYN-MOVED", data_status="已生效",
        order_date=order.order_date, import_batch_id=order.import_batch_id,
    )
    db.add(other_order)
    db.flush()
    db.add_all([
        MaintenanceSourceOrderAssignment(
            assignment_id=uuid4().hex, project_id=project.project_id, source_order_id=other_order.raw_order_id,
            is_active=True, created_by="synthetic",
        ),
        FMaintenanceLine(raw_line_id=uuid4().hex, order_id=order.id, part_id=demand.part_id,
                         qty=Decimal("10"), import_batch_id=demand.import_batch_id),
    ])
    db.commit()
    before = search()
    assert Decimal(before[exact_number.issue_line_id]["demand_comparison"]["issued_quantity"]) == 17

    demand.order_id = other_order.id
    db.commit()
    db.refresh(demand)
    assert demand.order_id == other_order.id
    rows = search()
    for line, status in [(exact_head, "conflicting_reference"), (exact_number, "conflicting_reference"),
                         (line_only, "missing_order_reference")]:
        comparison = rows[line.issue_line_id]["demand_comparison"]
        assert comparison["status"] == status
        assert comparison["issued_quantity"] is None
    comparison = rows[number_only.issue_line_id]["demand_comparison"]
    assert comparison["status"] == "group_has_unresolved_issues"
    assert Decimal(comparison["issued_quantity"]) == 2
    assert comparison["difference"] is None


def test_other_page_conflicting_reference_withholds_group_difference(db, scenario):
    _, _, _, _, issue, _, search = scenario
    confirmed = issue(qty="3")
    unresolved = issue(qty="5")
    unresolved.source_line_id = "missing-reference-for-same-order"
    db.commit()

    rows = search(issue_id=confirmed.issue_id, page_size=1)
    comparison = rows[confirmed.issue_line_id]["demand_comparison"]
    assert comparison["status"] == "group_has_unresolved_issues"
    assert Decimal(comparison["demand_quantity"]) == 10
    assert Decimal(comparison["issued_quantity"]) == 3
    assert comparison["difference"] is None
