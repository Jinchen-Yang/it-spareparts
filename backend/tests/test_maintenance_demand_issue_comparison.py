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
from tests.test_site_issue_line_correction_api import _body, _url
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
    assert document["lines"][0]["source_order_id"] == order.raw_order_id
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
    assert line["source_order_id"] == order.raw_order_id and line["source_line_id"] is None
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


def test_number_only_issue_flagged_before_rename_and_can_explicitly_rebind(db, scenario):
    client, _, order, _, issue, upload, search = scenario
    legacy = issue()
    legacy.source_line_id = legacy.source_order_id = None
    original_no = order.order_no
    original_id = order.raw_order_id
    issue()
    db.commit()
    upload("renamed", **{"需求单号": "WBDD-20260920-2"})
    db.expire_all()
    assert legacy.source_order_id is None and legacy.demand_link_pending
    assert legacy.demand_order_no == original_no
    [row] = search(issue_line_id=legacy.issue_line_id).values()
    assert row["demand_comparison"]["status"] == "demand_not_found"
    header = db.get(MaintenanceSiteIssue, legacy.issue_id)
    response = client.patch(_url(header, legacy), json=_body(
        issue_version=header.version, line_version=legacy.version,
        changes={"demand_order_no": order.order_no, "demand_order_id": original_id},
    ))
    assert response.status_code == 200, response.text
    assert search(issue_line_id=legacy.issue_line_id)[legacy.issue_line_id]["demand_order_no"] == order.order_no


def test_direct_api_can_target_a_single_row_and_disambiguate_without_trusting_arbitrary_ids(db, scenario):
    client, project, order, demand, issue, _, search = scenario
    duplicate = FMaintenanceOrder(
        raw_order_id=str(uuid4()), order_no=order.order_no, data_status="已生效",
        order_date=order.order_date, import_batch_id=order.import_batch_id,
    )
    db.add(duplicate)
    db.flush()
    db.add_all([
        MaintenanceSourceOrderAssignment(
            assignment_id=str(uuid4()), project_id=project.project_id,
            source_order_id=duplicate.raw_order_id, is_active=True, created_by="synthetic",
        ),
        FMaintenanceLine(raw_line_id=str(uuid4()), order_id=duplicate.id, line_no=demand.line_no,
                         part_id=demand.part_id, qty=Decimal("77"), import_batch_id=demand.import_batch_id),
    ])
    target = issue()
    original = db.get(MaintenanceSiteIssue, target.issue_id)
    original.source = "direct_api"
    target.source_order_id = "conflicting-reference"
    db.commit()
    [row] = search(issue_line_id=target.issue_line_id).values()
    assert row["demand_comparison"]["status"] == "conflicting_reference"
    url = _url(original, target)
    for candidate in ({}, {"demand_order_id": "foreign"}):
        error = client.patch(url, json=_body(changes={"demand_order_no": order.order_no, **candidate}))
        assert error.status_code == 409, error.text
    body = _body(changes={"demand_order_no": order.order_no, "demand_order_id": duplicate.raw_order_id})
    patched = client.patch(url, json=body)
    assert patched.status_code == 200, patched.text
    [updated] = search(issue_line_id=target.issue_line_id).values()
    assert updated["source_order_id"] == duplicate.raw_order_id
    assert updated["source_line_id"] is None
    assert Decimal(updated["demand_comparison"]["demand_quantity"]) == 77


@pytest.mark.parametrize("reused_number", [False, True])
def test_migration_never_infers_header_from_movable_details_and_guards_downgrade(db, scenario, reused_number):
    from alembic import command
    from sqlalchemy.exc import DBAPIError
    from tests.conftest import _alembic_cfg

    _, project, order, demand, issue, _, search = scenario
    valid = issue()
    detail_only = issue()
    detail_only.source_order_id = None
    if reused_number:
        twin = FMaintenanceOrder(
            raw_order_id=str(uuid4()), order_no=order.order_no, data_status="已生效",
            order_date=order.order_date, import_batch_id=order.import_batch_id,
        )
        db.add(twin)
        db.flush()
        db.add(MaintenanceSourceOrderAssignment(
            assignment_id=str(uuid4()), project_id=project.project_id,
            source_order_id=twin.raw_order_id, is_active=True, created_by="synthetic",
        ))
        demand.order_id = twin.id
    unbound = issue()
    wrong_line = issue()
    only_number = issue()
    only_number.source_order_id = only_number.source_line_id = None
    number_only_id = only_number.issue_line_id
    unbound.source_order_id = unbound.source_line_id = None
    wrong_line.source_order_id = None
    wrong_line.source_line_id = "mismatched-source-line"
    unbound.demand_order_no = "WBDD-20260920-999"
    db.commit()
    valid_id, unbound_id, wrong_id = valid.issue_line_id, unbound.issue_line_id, wrong_line.issue_line_id
    raw_id = order.raw_order_id
    detail_id, source_line_id = detail_only.issue_line_id, demand.raw_line_id
    db.close()
    config = _alembic_cfg()
    try:
        command.downgrade(config, "c9710ae522b4")
    finally:
        command.upgrade(config, "head")
    migrated = search()
    assert migrated[valid_id]["source_order_id"] == raw_id
    assert migrated[detail_id]["source_line_id"] == source_line_id
    for line_id in (unbound_id, wrong_id, number_only_id, detail_id):
        assert migrated[line_id]["demand_link_pending"]
        assert migrated[line_id]["source_order_id"] is None
    db.close()
    with pytest.raises(DBAPIError, match="downgrade refused"):
        command.downgrade(config, "c9710ae522b4")


def test_unmatched_workbook_reference_stays_unresolved_after_new_order_until_selection(db, scenario):
    client, project, order, demand, _, upload, search = scenario
    part = db.get(DimPart, demand.part_id)
    new_number = "WBDD-20260920-99"
    db.commit()
    book, _, _, _ = _site_workbook(db, project)
    _append(book, part.pn_std, no=new_number, when="2026-09-20", qty=3)
    _apply_site_workbook(db, project, book)
    db.commit()
    upload("renamed-to-unmatched", **{"需求单号": new_number})
    db.expire_all()
    [line] = search().values()
    assert line["demand_link_pending"] and line["source_order_id"] is None
    assert line["demand_comparison"]["status"] != "matched"
    document = client.post(SEARCH, json={"project_id": project.project_id}).json()["rows"][0]
    response = client.patch(f"/api/maintenance/site-issues/{document['issue_id']}/lines/{line['issue_line_id']}",
                            json=_body(issue_version=document["version"], line_version=line["version"],
                                       changes={"demand_order_no": new_number,
                                                "demand_order_id": order.raw_order_id}))
    assert response.status_code == 200, response.text
    [fixed] = search().values()
    assert not fixed["demand_link_pending"]
    assert fixed["demand_comparison"]["status"] == "matched"


def test_remount_flags_number_only_without_moving_or_binding_foreign_issue(db, scenario):
    from app.models.maintenance_project_operations import MaintenanceProjectOperationAudit
    from app.services import maintenance_project_operations as operations
    from tests.test_maintenance_project_xsdd_identity import _upsert_wbdd_xsdd

    _, original, order, _, issue, _, search = scenario
    target = _project(db, "TARGET-XS")
    contract = "XSDD-20991231-0001"
    operations.create_contract(
        db, project_id=target.project_id, contract_id="target-contract",
        contract_no=contract, contract_amount=Decimal("100"), contract_status="正常",
        status_mapping_state="mapped", status_mapping_version="xsdd-test-v1", included_in_total=True,
        effective_from=date(2026, 1, 1), effective_to=None, source="test",
        reason="目标项目已有销售单", operated_by="xsdd-admin",
    )
    legacy = issue()
    legacy.source_line_id = legacy.source_order_id = None
    foreign = issue(project=_project(db, "UNRELATED-XS"))
    foreign.source_line_id = foreign.source_order_id = None
    db.commit()
    order_id, original_number = order.raw_order_id, order.order_no
    _upsert_wbdd_xsdd(db, raw_order_id=order_id, order_no=original_number, sales_order=contract,
                      batch_key="remount-issue")
    db.commit()
    db.expire_all()
    assert db.scalar(select(MaintenanceSourceOrderAssignment.project_id).where(
        MaintenanceSourceOrderAssignment.source_order_id == order_id, MaintenanceSourceOrderAssignment.is_active,
    )) == target.project_id
    assert legacy.source_order_id is None and legacy.demand_link_pending and legacy.demand_order_no == original_number
    assert foreign.source_order_id is None
    assert db.get(MaintenanceSiteIssue, legacy.issue_id).project_id == original.project_id
    assert search()[legacy.issue_line_id]["demand_comparison"]["status"] == "demand_not_found"
    assert not search(project_id=target.project_id)
    audit = db.scalar(select(MaintenanceProjectOperationAudit).where(
        MaintenanceProjectOperationAudit.entity_id == legacy.issue_line_id,
        MaintenanceProjectOperationAudit.action == "review_demand_identity",
    ))
    assert audit.project_id == original.project_id and audit.after_json["demand_link_pending"]


def test_search_by_line_preserves_whole_document_count_and_scope(db, scenario):
    client, project, _, demand, _, _, search = scenario
    part = db.get(DimPart, demand.part_id)
    db.commit()
    payload = _create_body([part, part], key="issue-target-single", quantity="2")
    created = client.post(f"/api/maintenance/site-issues/projects/{project.project_id}/manual", json=payload)
    assert created.status_code == 201, created.text
    line_id = created.json()["lines"][1]["issue_line_id"]
    response = client.post(SEARCH, json={"project_id": project.project_id, "issue_line_id": line_id})
    assert response.status_code == 200, response.text
    [single] = response.json()["rows"]
    assert single["total_line_count"] == 2
    assert [row["issue_line_id"] for row in single["lines"]] == [line_id]
    other = _project(db, "SEARCH-OTHER")
    db.commit()
    assert search(project_id=other.project_id, issue_line_id=line_id) == {}


def test_delivery_demand_reconciliation_is_separate_from_delivery_evidence(db, scenario):
    from app.services.maintenance_quantity_summary import project_quantities
    from tests.test_maintenance_bad_returns_api import _confirm_issue
    from tests.test_site_issue_v2_api import _delivery_source, _client

    _, project, order, _, _, _, search = scenario
    admin = _client(db, username="warehouse-link-admin")
    source = _delivery_source(db, project=project)
    document = _confirm_issue(
        admin, project_id=project.project_id, lines=[{"delivery_line_id": source.delivery_line_id, "quantity": "3"}],
        suffix="relink",
    )
    line = document["lines"][0]
    url = f"/api/maintenance/site-issues/{document['issue_id']}/lines/{line['issue_line_id']}/delivery-review"
    body = {
        "project_id": project.project_id, "expected_issue_version": document["version"],
        "expected_line_version": line["version"], "reason": "核对领用归属",
        "action": "link", "demand_order_id": order.raw_order_id, "demand_order_no": order.order_no,
        "idempotency_key": "warehouse-relink",
    }
    assert admin.post(url, json={**body, "demand_order_id": "foreign-order"}).status_code == 409
    assert admin.post(url, json={**body, "project_id": "foreign-project"}).status_code == 409
    assert admin.post(url, json={**body, "expected_line_version": 99}).status_code == 409
    assert manager_client(db).post(url, json=body).status_code == 403
    fixed = admin.post(url, json=body)
    assert fixed.status_code == 200, fixed.text
    assert admin.post(url, json=body).json()["idempotent_replay"]
    [row] = search().values()
    assert row["source_order_id"] == source.source_order_id and row["source_line_id"] == source.source_line_id
    assert row["warehouse_demand_order_id"] == order.raw_order_id
    assert row["demand_comparison"]["demand_order_no"] == order.order_no
    correction = admin.patch(f"/api/maintenance/site-issues/{document['issue_id']}", json={
        "project_id": project.project_id, "version": fixed.json()["issue_version"],
        "idempotency_key": "warehouse-qty-after-relink", "reason": "核对领用数量",
        "lines": [{"delivery_line_id": source.delivery_line_id, "quantity": "2"}],
    })
    assert correction.status_code == 200, correction.text
    [row] = search().values()
    assert row["warehouse_demand_order_id"] == order.raw_order_id
    assert row["source_order_id"] == source.source_order_id
    assert project_quantities(db, [project.project_id], wbdd_ready=True)[project.project_id]["unlinked_issue_qty"] == "0.000"
    restored = admin.post(
        f"/api/maintenance/site-issues/{document['issue_id']}/lines/{row['issue_line_id']}/delivery-review",
        json={"project_id": project.project_id, "action": "restore", "reason": "恢复发货关联",
              "expected_issue_version": correction.json()["version"], "expected_line_version": row["version"],
              "idempotency_key": "warehouse-restore"},
    )
    assert restored.status_code == 200, restored.text
    [row] = search().values()
    assert row["warehouse_demand_order_id"] is None and row["source_order_id"] == source.source_order_id
    assert project_quantities(db, [project.project_id], wbdd_ready=True)[project.project_id]["unlinked_issue_qty"] == "2.000"


def test_ambiguous_legacy_reference_does_not_switch_when_one_candidate_changes_number(db, scenario):
    _, project, order, _, issue, upload, search = scenario
    duplicate = FMaintenanceOrder(
        raw_order_id=str(uuid4()), order_no=order.order_no, data_status="已生效",
        order_date=order.order_date, import_batch_id=order.import_batch_id,
    )
    db.add(duplicate)
    db.flush()
    db.add(MaintenanceSourceOrderAssignment(
        assignment_id=str(uuid4()), project_id=project.project_id,
        source_order_id=duplicate.raw_order_id, is_active=True, created_by="synthetic",
    ))
    target = issue()
    target.source_order_id = target.source_line_id = None
    db.commit()
    upload("rename-ambiguous", **{"需求单号": "WBDD-20260920-555"})
    [row] = search().values()
    assert row["source_order_id"] is None and row["demand_link_pending"]
    assert row["demand_comparison"]["status"] == "ambiguous_order_reference"


def test_old_workbook_after_renumber_and_reuse_cannot_auto_link(db, scenario):
    _, project, order, demand, _, upload, search = scenario
    part = db.get(DimPart, demand.part_id)
    number = order.order_no
    db.commit()
    book, _, _, _ = _site_workbook(db, project)
    _append(book, part.pn_std, no=number, when="2026-09-20", qty=3)
    db.commit()
    upload("renamed-before-apply", **{"需求单号": "WBDD-20260920-334"})
    reused = FMaintenanceOrder(
        raw_order_id=str(uuid4()), order_no=number, data_status="已生效",
        order_date=order.order_date, import_batch_id=order.import_batch_id,
    )
    db.add(reused)
    db.flush()
    db.add(MaintenanceSourceOrderAssignment(
        assignment_id=str(uuid4()), project_id=project.project_id,
        source_order_id=reused.raw_order_id, is_active=True, created_by="synthetic",
    ))
    db.commit()
    _apply_site_workbook(db, project, book)
    db.commit()
    [row] = search().values()
    assert row["demand_link_pending"] and row["source_order_id"] is None


def test_reselecting_same_header_preserves_proven_detail_and_manual_patch_omissions(db, scenario):
    client, project, order, demand, issue, _, search = scenario
    line = issue()
    header = db.get(MaintenanceSiteIssue, line.issue_id)
    line.no_return, line.serial_number, line.remark = True, "SN-ORIGINAL", "原始备注"
    db.commit()
    response = client.patch(_url(header, line), json=_body(changes={
        "demand_order_no": order.order_no, "demand_order_id": order.raw_order_id,
    }))
    assert response.status_code == 200, response.text
    assert response.json()["changed"] is False
    body = {
        "project_id": project.project_id, "version": response.json()["issue_version"],
        "idempotency_key": "manual-preserve-omissions", "reason": "只更正数量",
        "lines": [{"issue_line_id": line.issue_line_id, "part_id": line.part_id, "quantity": "3"}],
    }
    patch = client.patch(f"/api/maintenance/site-issues/manual/{header.issue_id}", json=body)
    assert patch.status_code == 200, patch.text
    [row] = search().values()
    assert row["source_order_id"] == order.raw_order_id and row["source_line_id"] == demand.raw_line_id
    assert row["demand_order_no"] == order.order_no and row["no_return"] is True
    assert row["serial_number"] == "SN-ORIGINAL" and row["remark"] == "原始备注"
    assert Decimal(row["quantity"]) == 3


def test_manual_full_patch_refuses_header_with_active_delivery_even_if_omitted(db, scenario):
    from tests.test_site_issue_v2_api import _delivery_source

    client, project, _, _, issue, _, _ = scenario
    source = _delivery_source(db, project=project)
    owned, backed = issue(), issue()
    backed.issue_id, backed.line_no = owned.issue_id, 2
    backed.delivery_line_id = source.delivery_line_id
    db.commit()
    patch = client.patch(f"/api/maintenance/site-issues/manual/{owned.issue_id}", json={
        "project_id": project.project_id, "version": 1,
        "idempotency_key": "manual-no-delivery-bypass", "reason": "只更正数量",
        "lines": [{"issue_line_id": owned.issue_line_id, "part_id": owned.part_id, "quantity": "3"}],
    })
    assert patch.status_code == 409, patch.text
    db.expire_all()
    assert backed.is_active and owned.quantity == 2


def test_unnumbered_demand_requires_proven_active_id_for_manual_and_line_review(db, scenario):
    client, project, order, demand, issue, _, search = scenario
    target = issue()
    target.source_order_id = target.source_line_id = target.demand_order_no = None
    header = db.get(MaintenanceSiteIssue, target.issue_id)
    body = _create_body([db.get(DimPart, demand.part_id)], key="manual-unnumbered", quantity="2")
    body["lines"][0]["demand_order_id"] = order.raw_order_id
    endpoint = f"/api/maintenance/site-issues/projects/{project.project_id}/manual"
    url = _url(header, target)
    identity = {"demand_order_id": order.raw_order_id}
    db.commit()
    # 有号时不能靠仅传 ID 越过预览时单号变化的校验。
    assert client.post(endpoint, json=body).status_code == 400
    assert client.patch(url, json=_body(changes=identity)).status_code == 409
    order.order_no = ""
    order.data_status = "已取消"
    db.commit()
    assert client.patch(url, json=_body(changes=identity)).status_code == 409
    order.data_status = "已生效"
    db.commit()
    options = client.get(f"/api/maintenance/site-issues/projects/{project.project_id}/demand-candidates",
                         params={"q": order.raw_order_id, "page_size": 1})
    assert [row["source_order_id"] for row in options.json()["rows"]] == [order.raw_order_id]
    response = client.patch(url, json=_body(changes=identity))
    assert response.status_code == 200, response.text
    created = client.post(endpoint, json=body)
    assert created.status_code == 201, created.text
    for row in search().values():
        assert row["source_order_id"] == order.raw_order_id and row["demand_order_no"] is None
        assert row["demand_comparison"]["status"] == "matched"
        assert Decimal(row["demand_comparison"]["issued_quantity"]) == 4

    document = created.json()
    edit_url = f"/api/maintenance/site-issues/manual/{document['issue_id']}"
    for index, number in enumerate((None, "")):
        result = client.patch(edit_url, json={
            "project_id": project.project_id, "version": document["version"], "reason": "编辑未编号需求单关联",
            "idempotency_key": f"unnumbered-edit-{index}",
            "lines": [{"issue_line_id": document["lines"][0]["issue_line_id"],
                       "part_id": demand.part_id, "quantity": "3", "demand_order_no": number}],
        })
        assert result.status_code == 200, result.text
        document = result.json()
        assert document["lines"][0]["source_order_id"] == (order.raw_order_id if number is None else None)


def test_unnumbered_demand_delivery_review_preserves_source_and_rejects_omitted_number(db, scenario):
    from tests.test_maintenance_bad_returns_api import _confirm_issue
    from tests.test_site_issue_v2_api import _delivery_source, _client

    _, project, order, _, _, _, search = scenario
    admin = _client(db, username="warehouse-unnumbered-admin")
    source = _delivery_source(db, project=project)
    document = _confirm_issue(
        admin, project_id=project.project_id, lines=[{"delivery_line_id": source.delivery_line_id, "quantity": "2"}],
        suffix="unnumbered",
    )
    line = document["lines"][0]
    url = f"/api/maintenance/site-issues/{document['issue_id']}/lines/{line['issue_line_id']}/delivery-review"
    body = {
        "project_id": project.project_id, "expected_issue_version": document["version"],
        "expected_line_version": line["version"], "reason": "核对未编号单据",
        "action": "link", "demand_order_id": order.raw_order_id, "idempotency_key": "warehouse-unnumbered",
    }
    assert admin.post(url, json=body).status_code == 409
    order.order_no = " "
    db.commit()
    assert admin.post(url, json={**body, "demand_order_id": "unknown"}).status_code == 409
    result = admin.post(url, json={**body, "demand_order_no": ""})
    assert result.status_code == 200, result.text
    [updated] = search().values()
    assert updated["source_order_id"] == source.source_order_id
    assert updated["warehouse_demand_order_id"] == order.raw_order_id
    assert updated["demand_order_no"] is None
