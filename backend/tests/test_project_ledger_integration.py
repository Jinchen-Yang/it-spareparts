"""用代码生成脱敏 Excel，贯通默认适配器、预览、数量账与后台附记。"""

import hashlib
from datetime import UTC, date, datetime
from io import BytesIO

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select

from app.models import PN, SKU, AgentJob, ImportBatch, ImportRow, StockTxn

HEADERS = [
    "提货日期",
    "批次名称",
    "类别",
    "PN",
    "描述",
    "好/坏",
    "SN",
    "实物PN",
    "第一次\n处理方式",
    "检测人",
    "检测结果",
    "第二次\n处理方式",
]
PRIVATE_VALUES = [
    "PRIVATE-SN-001",
    "PRIVATE-SOURCE-BATCH",
    "PRIVATE-SOURCE-CATEGORY",
    "PRIVATE-PHYSICAL-PN",
    "PRIVATE-SOURCE-DESCRIPTION",
    "PRIVATE-INSPECTOR",
]


def ledger_row(*, pn="demo-pn", grade="好件", sn=None, occurred_at=None):
    return [
        occurred_at,
        "PRIVATE-SOURCE-BATCH",
        "PRIVATE-SOURCE-CATEGORY",
        pn,
        "PRIVATE-SOURCE-DESCRIPTION",
        grade,
        sn,
        "PRIVATE-PHYSICAL-PN",
        "样例处理方式",
        "PRIVATE-INSPECTOR",
        "样例检测结果",
        "样例后续处理",
    ]


def workbook_bytes(rows, *, headers=HEADERS):
    workbook = Workbook()
    workbook.active.title = "说明"
    workbook.active.append(["脱敏测试文件；导入须使用备件明细工作表"])
    sheet = workbook.create_sheet("备件明细")
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def assert_private_notes_absent(response):
    assert response.status_code < 400, response.text
    for value in PRIVATE_VALUES:
        assert value not in response.text
    if "application/json" in response.headers.get("content-type", ""):
        forbidden = {"sn", "origin", "source_batch", "source_category", "physical_pn"}

        def check_fields(value):
            if isinstance(value, dict):
                assert not forbidden.intersection(value)
                for child in value.values():
                    check_fields(child)
            elif isinstance(value, list):
                for child in value:
                    check_fields(child)

        check_fields(response.json())


def test_real_xlsx_preview_confirm_and_revert_with_default_adapter(login_client, postgres_database):
    client = login_client("staff")
    configuration = client.get("/api/imports/config")
    assert configuration.status_code == 200
    assert configuration.json()["configured"] is True
    assert configuration.json()["adapter_version"] == "project-ledger-v2"
    content = workbook_bytes(
        [
            ledger_row(
                pn=" demo‑pn ",
                sn="PRIVATE-SN-001",
                occurred_at=datetime(2026, 10, 11, 9, 30),
            ),
            ledger_row(pn="DEMO-PN", sn="PRIVATE-SN-001", occurred_at=date(2026, 10, 10)),
            [None] * len(HEADERS),
            ledger_row(sn="  "),
            ledger_row(grade="坏件"),
            ledger_row(pn=None),
            ledger_row(grade=None),
            ledger_row(pn=" \t ", grade=" \n "),
        ]
    )
    preview = client.post(
        "/api/imports/preview",
        params={"filename": "project-ledger.xlsx"},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert preview.status_code == 201, preview.text
    assert_private_notes_absent(preview)
    batch = preview.json()
    assert batch["status"] == "previewed"
    assert batch["adapter_version"] == "project-ledger-v2"
    assert batch["file_sha256"] == hashlib.sha256(content).hexdigest()
    assert batch["rows"] == 4
    assert batch["total_rows"] == 7
    assert batch["skipped_count"] == 3
    assert "skipped_rows" not in batch
    assert batch["summary"] == [
        {"pn": "DEMO-PN", "grade": "bad", "quantity": 1},
        {"pn": "DEMO-PN", "grade": "good", "quantity": 3},
    ]
    expected_skipped = [
        {"row_number": 7, "reason_code": "missing_pn"},
        {"row_number": 8, "reason_code": "missing_grade"},
        {"row_number": 9, "reason_code": "missing_pn_and_grade"},
    ]

    def check_skipped_report():
        report = client.get(f"/api/imports/{batch['id']}/skipped-rows")
        assert_private_notes_absent(report)
        assert report.json() == {
            "items": expected_skipped,
            "total": 3,
            "page": 1,
            "page_size": 20,
        }

    check_skipped_report()
    assert client.get("/api/pn/lookup", params={"raw": "DEMO-PN"}).status_code == 404
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(StockTxn)) == 0
        assert database.scalar(select(func.count()).select_from(AgentJob)) == 0
        rows = database.scalars(select(ImportRow).order_by(ImportRow.row_number)).all()
        assert [row.row_number for row in rows] == [2, 3, 5, 6]
        assert [row.sn for row in rows] == ["PRIVATE-SN-001", "PRIVATE-SN-001", None, None]
        assert rows[0].occurred_at == datetime(2026, 10, 11, 1, 30, tzinfo=UTC)
        assert rows[1].occurred_at == datetime(2026, 10, 9, 16, tzinfo=UTC)
        assert all(row.sku_id is None for row in rows)
        for row in rows:
            assert row.origin["source_batch"] == "PRIVATE-SOURCE-BATCH"
            assert row.origin["source_category"] == "PRIVATE-SOURCE-CATEGORY"
            assert row.origin["physical_pn"] == "PRIVATE-PHYSICAL-PN"
            assert row.description == "PRIVATE-SOURCE-DESCRIPTION"

    for _ in range(2):
        confirmed = client.post(f"/api/imports/{batch['id']}/confirm")
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["status"] == "applied"
        assert confirmed.json()["rows"] == 4
        assert confirmed.json()["total_rows"] == 7
        assert confirmed.json()["skipped_count"] == 3
        assert_private_notes_absent(confirmed)
    check_skipped_report()
    detail = client.get("/api/pn/lookup", params={"raw": "DEMO-PN"})
    assert_private_notes_absent(detail)
    pn = detail.json()
    assert {sku["grade"]: sku["qty_on_hand"] for sku in pn["skus"]} == {"good": 3, "bad": 1}
    assert pn["summary"] == pn["category_major"] == pn["category_minor"] == ""
    assert all(sku["description"] == "" for sku in pn["skus"])
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(PN)) == 1
        assert database.scalar(select(func.count()).select_from(AgentJob)) == 1
        job = database.scalar(select(AgentJob))
        assert str(job.pn_id) == pn["id"] and job.kind == "research" and job.status == "queued"
        rows = database.scalars(select(ImportRow).order_by(ImportRow.row_number)).all()
        transactions = database.scalars(select(StockTxn).order_by(StockTxn.row_number)).all()
        assert len(transactions) == 4
        for row, transaction in zip(rows, transactions, strict=True):
            assert row.sku_id == transaction.sku_id
            assert row.row_number == transaction.row_number
            assert row.sn == transaction.sn
            assert row.origin == transaction.origin
            assert transaction.kind == "in" and transaction.qty == 1

    for path in [
        "/api/imports",
        f"/api/imports/{batch['id']}",
        "/api/pn",
        f"/api/pn/{pn['id']}",
        *(f"/api/sku/{sku['id']}/ledger" for sku in pn["skus"]),
        *(f"/api/exports/{kind}.csv" for kind in ["stock", "products", "pending-pn"]),
    ]:
        assert_private_notes_absent(client.get(path))
    duplicate = client.post(
        "/api/imports/preview", params={"filename": "renamed.xlsx"}, content=content
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["batch_id"] == batch["id"]
    reverted = client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "撤销测试导入"})
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()["status"] == "reverted"
    assert_private_notes_absent(reverted)
    check_skipped_report()
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.sum(SKU.qty_on_hand))) == 0
        assert database.scalar(select(func.count()).select_from(ImportBatch)) == 1
        assert database.scalar(select(func.count()).select_from(AgentJob)) == 1
        assert (
            database.scalar(select(func.sum(StockTxn.qty)).where(StockTxn.kind == "revert")) == -4
        )


@pytest.mark.parametrize("case", ["unknown_grade", "maintenance_template", "xls"])
def test_invalid_workbook_rejects_whole_batch_and_does_not_reserve_hash(
    login_client, postgres_database, case
):
    client = login_client("staff")
    valid = ledger_row(sn="PRIVATE-SN-001")
    filename = "invalid.xlsx"
    if case == "unknown_grade":
        content = workbook_bytes([valid, ledger_row(grade="未经确认")])
    elif case == "maintenance_template":
        content = workbook_bytes(
            [["模拟维保订单", "DEMO-PN", "PRIVATE-SN-001"]],
            headers=["维保订单号", "PN", "SN"],
        )
    else:
        content = workbook_bytes([valid])
        filename = "invalid.xls"
    for _ in range(2):
        response = client.post(
            "/api/imports/preview", params={"filename": filename}, content=content
        )
        assert response.status_code == 422, response.text
        for value in PRIVATE_VALUES:
            assert value not in response.text
    with postgres_database.sessions() as database:
        for model in [ImportBatch, ImportRow, StockTxn, PN, SKU, AgentJob]:
            assert database.scalar(select(func.count()).select_from(model)) == 0
