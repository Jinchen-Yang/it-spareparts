"""返还收货、维修扣数与领用更正共用的锁、事件和异常契约。"""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api import maintenance_project_master_workbook as workbook_api
from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY
from app.db import SessionLocal
from app.models.maintenance_project_operations import MaintenanceSiteIssue, MaintenanceSiteIssueLine
from app.services import maintenance_bad_returns as bad_returns
from app.services import maintenance_expense_collection_workbook as workbook
from app.services import maintenance_project_operations as operations
from app.services import maintenance_receipt_context as context
from app.services import maintenance_repair as repair
from app.services import maintenance_return_receipts as receipts
from app.services import maintenance_site_issue_return_payload as return_payload
from app.services import maintenance_site_return_requirements as requirements
from app.services.maintenance_workbook_errors import WorkbookError


def test_original_modules_reexport_the_shared_objects():
    assert receipts.lock_receipt_context is context.lock_receipt_context
    assert receipts.ReturnReceiptError is context.ReturnReceiptError
    assert receipts.ReturnReceiptConflict is context.ReturnReceiptConflict
    assert receipts.ReturnReceiptDataBusy is context.ReturnReceiptDataBusy
    assert issubclass(context.ReturnReceiptDataBusy, receipts.ReturnReceiptConflict)
    assert issubclass(context.ReturnReceiptConflict, receipts.ReturnReceiptError)
    assert operations._site_issue_return_payload is return_payload._site_issue_return_payload
    assert workbook.WorkbookError is WorkbookError


def test_repair_and_receipts_share_the_data_change_lock_until_transaction_end():
    exclusive = text("SELECT pg_try_advisory_xact_lock(:key)")
    params = {"key": DATA_CHANGE_ADVISORY_LOCK_KEY}
    with SessionLocal() as repair_db, SessionLocal() as receipt_db:
        repair._receipt_context(repair_db)
        assert receipt_db.scalar(exclusive, params) is False
        receipt_db.execute(text("SET LOCAL lock_timeout = '1s'"))
        receipts.lock_receipt_context(receipt_db, blocking=False)
        repair_db.commit()

        assert repair_db.scalar(exclusive, params) is False
        receipt_db.rollback()
        assert repair_db.scalar(exclusive, params) is True

        receipt_db.execute(text("SET LOCAL lock_timeout = '1s'"))
        with pytest.raises(receipts.ReturnReceiptDataBusy, match="维保数据正在更新，请稍后重试"):
            context.lock_receipt_context(receipt_db, blocking=False)


@pytest.fixture
def issue():
    return MaintenanceSiteIssue(
        project_id="project", issue_id="issue", issue_no="LY-AUTO-original",
        display_no="LY-20261223-0001", issue_date=date(2026, 12, 23),
        receiver="领用人", issued_by="发货人", site_location="现场",
        normalized_status="confirmed", version=2,
    )


def test_return_payload_keeps_delivery_order_and_three_decimal_quantities(issue):
    lines = [
        MaintenanceSiteIssueLine(
            issue_line_id="B", delivery_line_id="D2", source_order_id="order",
            source_line_id="source", part_id=2, pn="PN2", serial_number="SN2",
            no_return=False, quantity=Decimal("2"), unit_cost=Decimal("99"),
        ),
        MaintenanceSiteIssueLine(issue_line_id="workbook", delivery_line_id=None),
        MaintenanceSiteIssueLine(
            issue_line_id="A", delivery_line_id="D1", part_id=1, pn="PN1",
            no_return=None, quantity=Decimal("1.2346"),
        ),
    ]
    assert operations._site_issue_return_payload(issue, lines) == {
        "schema_version": "maintenance-return-obligation-interface-v1",
        "project_id": "project", "issue_id": "issue", "issue_no": "LY-AUTO-original",
        "issue_date": "2026-12-23", "receiver": "领用人", "issued_by": "发货人",
        "site_location": "现场",
        "lines": [
            {
                "issue_line_id": "B", "delivery_line_id": "D2", "source_order_id": "order",
                "source_line_id": "source", "part_id": 2, "pn": "PN2", "serial_number": "SN2",
                "no_return": False, "quantity": "2.000",
            },
            {
                "issue_line_id": "A", "delivery_line_id": "D1", "source_order_id": None,
                "source_line_id": None, "part_id": 1, "pn": "PN1", "serial_number": None,
                "no_return": None, "quantity": "1.235",
            },
        ],
    }


@pytest.mark.parametrize("error_type", [bad_returns.BadReturnConflict, bad_returns.BadReturnError])
def test_legacy_correction_failure_reaches_workbook_api_as_422(issue, monkeypatch, error_type):
    line = MaintenanceSiteIssueLine(
        issue_id=issue.issue_id, issue_line_id="line", delivery_line_id="delivery",
        part_id=1, pn="PN1", quantity=Decimal("1"), is_active=True, version=1,
        no_return=False,
    )
    before = requirements.snapshot(line)
    line.no_return = True
    db = Mock(spec=Session)
    db.get.side_effect = [line, issue]
    db.scalar.return_value = "legacy-event"
    db.scalars.return_value = [line]
    failure = error_type("返还义务更正失败")
    monkeypatch.setattr(bad_returns, "consume_return_event", Mock(side_effect=failure))

    with pytest.raises(workbook.WorkbookError) as caught:
        requirements.record_corrections(
            db, project_id=issue.project_id, before={line.issue_line_id: before},
            operated_by="operator", reason="更正免返要求",
        )
    assert caught.value.__cause__ is failure
    with pytest.raises(HTTPException) as response:
        workbook_api._fail(caught.value)
    assert response.value.status_code == 422
    assert response.value.detail == {
        "code": "return_requirement_conflict",
        "message": "返还义务更正失败",
        "issues": [],
    }
