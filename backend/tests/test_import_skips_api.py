"""用脱敏 Excel 验收缺失行跳过、分页报告与实际数量账的完整 API 链路。"""

import hashlib
from io import BytesIO
from uuid import uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import event, func, select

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
PRIVATE_VALUES = (
    "PRIVATE-SKIP-SN",
    "PRIVATE-SKIP-BATCH",
    "PRIVATE-SKIP-CATEGORY",
    "PRIVATE-SKIP-INSPECTOR",
)


def ledger_row(*, pn="ACCEPTANCE-PN", grade="好件", sn="PRIVATE-SKIP-SN", date=None):
    return [
        date,
        "PRIVATE-SKIP-BATCH",
        "PRIVATE-SKIP-CATEGORY",
        pn,
        "测试商品描述",
        grade,
        sn,
        "",
        "脱敏处理说明",
        "PRIVATE-SKIP-INSPECTOR",
        "脱敏检测说明",
        "脱敏后续说明",
    ]


def workbook_bytes(rows):
    workbook = Workbook()
    workbook.active.title = "备件明细"
    workbook.active.append(HEADERS)
    for row in rows:
        workbook.active.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def preview(client, content, filename="脱敏回收台账.xlsx"):
    return client.post(
        "/api/imports/preview",
        params={"filename": filename},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )


def assert_private_absent(response):
    for value in PRIVATE_VALUES:
        assert value not in response.text
    forbidden = {"sn", "origin", "source_batch", "source_category", "physical_pn"}

    def check_keys(value):
        if isinstance(value, dict):
            assert not forbidden.intersection(value)
            for child in value.values():
                check_keys(child)
        elif isinstance(value, list):
            for child in value:
                check_keys(child)

    check_keys(response.json())


def assert_counts(batch, *, valid, skipped, status):
    assert batch["rows"] == valid
    assert batch["skipped_count"] == skipped
    assert batch["total_rows"] == valid + skipped
    assert batch["status"] == status
    assert "skipped_rows" not in batch


def assert_no_inventory(database, *, batches=0, rows=0):
    with database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(ImportBatch)) == batches
        assert session.scalar(select(func.count()).select_from(ImportRow)) == rows
        for model in [PN, SKU, StockTxn, AgentJob]:
            assert session.scalar(select(func.count()).select_from(model)) == 0


@pytest.fixture
def mixed_ledger():
    # 第 3 行全空；第 2、4 行 SN 相同，第 5 行 SN 空白，三件都必须独立计数。
    rows = [
        ledger_row(),
        [None] * len(HEADERS),
        ledger_row(),
        ledger_row(grade="坏件", sn="  "),
    ]
    expected = []
    for index in range(25):
        kind = index % 3
        rows.append(
            ledger_row(
                pn=None if kind in (0, 2) else f"SKIPPED-PN-{index}",
                grade="好件" if kind == 0 else "  ",
            )
        )
        expected.append(
            {
                "row_number": index + 6,
                "reason_code": ("missing_pn", "missing_grade", "missing_pn_and_grade")[kind],
            }
        )
    return workbook_bytes(rows), expected


def assert_report(client, batch_id, expected):
    path = f"/api/imports/{batch_id}/skipped-rows"
    first = client.get(path)
    second = client.get(path, params={"page": 2, "page_size": 20})
    empty = client.get(path, params={"page": 3, "page_size": 20})
    for response in [first, second, empty]:
        assert response.status_code == 200, response.text
        assert_private_absent(response)
    assert first.json() == {
        "items": expected[:20],
        "total": len(expected),
        "page": 1,
        "page_size": 20,
    }
    assert second.json() == {
        "items": expected[20:40],
        "total": len(expected),
        "page": 2,
        "page_size": 20,
    }
    assert empty.json() == {"items": [], "total": len(expected), "page": 3, "page_size": 20}
    combined = first.json()["items"] + second.json()["items"]
    assert len({item["row_number"] for item in combined}) == len(expected)


def test_mixed_skips_survive_preview_confirm_revert_and_reopening(
    login_client, postgres_database, mixed_ledger
):
    client = login_client("staff")
    content, expected = mixed_ledger
    configuration = client.get("/api/imports/config")
    assert configuration.status_code == 200
    assert configuration.json()["adapter_version"] == "project-ledger-v3"

    response = preview(client, content)
    assert response.status_code == 201, response.text
    assert_private_absent(response)
    batch = response.json()
    batch_id = batch["id"]
    assert_counts(batch, valid=3, skipped=25, status="previewed")
    assert batch["adapter_version"] == "project-ledger-v3"
    assert batch["file_sha256"] == hashlib.sha256(content).hexdigest()
    assert [{key: row[key] for key in ("pn", "grade", "quantity")} for row in batch["summary"]] == [
        {"pn": "ACCEPTANCE-PN", "grade": "bad", "quantity": 1},
        {"pn": "ACCEPTANCE-PN", "grade": "good", "quantity": 2},
    ]
    assert_no_inventory(postgres_database, batches=1, rows=3)
    with postgres_database.sessions() as session:
        rows = session.scalars(select(ImportRow).order_by(ImportRow.row_number)).all()
        assert [row.row_number for row in rows] == [2, 4, 5]
        assert [row.sn for row in rows] == ["PRIVATE-SKIP-SN", "PRIVATE-SKIP-SN", None]
        assert all(row.sku_id is None for row in rows)
    assert_report(client, batch_id, expected)

    for _ in range(2):
        confirmed = client.post(f"/api/imports/{batch_id}/confirm")
        assert confirmed.status_code == 200, confirmed.text
        assert_private_absent(confirmed)
        assert_counts(confirmed.json(), valid=3, skipped=25, status="applied")
    with postgres_database.sessions() as session:
        assert session.scalars(select(PN.pn_norm)).all() == ["ACCEPTANCE-PN"]
        assert dict(session.execute(select(SKU.grade, SKU.qty_on_hand)).all()) == {
            "good": 2,
            "bad": 1,
        }
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 1
        transactions = session.scalars(select(StockTxn).order_by(StockTxn.row_number)).all()
        assert [transaction.row_number for transaction in transactions] == [2, 4, 5]
        assert all(
            transaction.qty == 1 and transaction.kind == "in" for transaction in transactions
        )
        assert session.scalar(select(func.count()).select_from(ImportRow)) == 3
    assert_report(client, batch_id, expected)

    for _ in range(2):
        reverted = client.post(f"/api/imports/{batch_id}/revert", json={"reason": "撤销脱敏验收"})
        assert reverted.status_code == 200, reverted.text
        assert_private_absent(reverted)
        assert_counts(reverted.json(), valid=3, skipped=25, status="reverted")
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0
        assert session.scalar(select(func.count()).select_from(ImportRow)) == 3
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 1
        assert session.scalar(select(func.count()).select_from(PN)) == 1
        assert session.scalar(select(func.count()).select_from(SKU)) == 2
        assert session.scalar(select(func.sum(StockTxn.qty)).where(StockTxn.kind == "revert")) == -3
        assert (
            session.scalar(select(func.count()).select_from(StockTxn).where(StockTxn.kind == "in"))
            == 3
        )

    reopened = login_client("admin")
    for path in [f"/api/imports/{batch_id}", "/api/imports"]:
        detail = reopened.get(path)
        assert detail.status_code == 200, detail.text
        assert_private_absent(detail)
        result = detail.json()["items"][0] if path == "/api/imports" else detail.json()
        assert_counts(result, valid=3, skipped=25, status="reverted")
    assert_report(reopened, batch_id, expected)
    duplicate = preview(reopened, content, filename="同内容不同名称.xlsx")
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["batch_id"] == batch_id
    assert_private_absent(duplicate)


def test_all_skipped_batch_keeps_report_but_cannot_change_inventory(
    login_client, postgres_database
):
    client = login_client("staff")
    content = workbook_bytes(
        [
            ledger_row(pn=None),
            ledger_row(grade=None),
            ledger_row(pn=None, grade=None),
        ]
    )
    response = preview(client, content)
    assert response.status_code == 201, response.text
    assert_private_absent(response)
    batch = response.json()
    assert_counts(batch, valid=0, skipped=3, status="previewed")
    assert [
        {key: row[key] for key in ("pn", "grade", "quantity")} for row in batch["summary"]
    ] == []
    for _ in range(2):
        rejected = client.post(f"/api/imports/{batch['id']}/confirm")
        assert rejected.status_code == 409, rejected.text
        assert_private_absent(rejected)
    rejected_revert = client.post(
        f"/api/imports/{batch['id']}/revert", json={"reason": "不能撤销未入库报告"}
    )
    assert rejected_revert.status_code == 409
    assert_no_inventory(postgres_database, batches=1)
    assert_report(
        login_client("admin"),
        batch["id"],
        [
            {"row_number": 2, "reason_code": "missing_pn"},
            {"row_number": 3, "reason_code": "missing_grade"},
            {"row_number": 4, "reason_code": "missing_pn_and_grade"},
        ],
    )
    duplicate = preview(client, content, filename="报告改名.xlsx")
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["batch_id"] == batch["id"]
    detail = client.get(f"/api/imports/{batch['id']}")
    assert_counts(detail.json(), valid=0, skipped=3, status="previewed")


@pytest.mark.parametrize("rows", [[], [[None] * 12], [[" "] * 12]])
def test_empty_workbook_does_not_create_a_report(login_client, postgres_database, rows):
    response = preview(login_client("staff"), workbook_bytes(rows))
    assert response.status_code == 422, response.text
    assert_private_absent(response)
    assert_no_inventory(postgres_database)


@pytest.mark.parametrize("invalid", ["grade", "formula", "date"])
def test_other_invalid_fields_still_reject_whole_file_and_release_hash(
    login_client, postgres_database, invalid
):
    row = ledger_row()
    if invalid == "grade":
        row[5] = "未确认好坏件"
    elif invalid == "formula":
        row[3] = '=CONCAT("PRIVATE", "-PN")'
    else:
        row[0] = "不是日期"
    content = workbook_bytes([ledger_row(), ledger_row(pn=None), row])
    client = login_client("staff")
    for _ in range(2):
        response = preview(client, content)
        assert response.status_code == 422, response.text
        assert_private_absent(response)
        assert_no_inventory(postgres_database)


def test_skip_report_pagination_is_bounded_and_scoped_to_one_batch(
    login_client, postgres_database, mixed_ledger
):
    client = login_client("staff")
    content, expected = mixed_ledger
    batch_response = preview(client, content)
    assert batch_response.status_code == 201, batch_response.text
    batch_id = batch_response.json()["id"]
    other_response = preview(client, workbook_bytes([ledger_row(pn=None, grade=None)]))
    assert other_response.status_code == 201, other_response.text
    other_id = other_response.json()["id"]
    assert other_id != batch_id
    assert_report(client, batch_id, expected)
    other = client.get(f"/api/imports/{other_id}/skipped-rows")
    assert other.status_code == 200, other.text
    assert other.json()["items"] == [{"row_number": 2, "reason_code": "missing_pn_and_grade"}]
    assert other.json()["total"] == 1
    path = f"/api/imports/{batch_id}/skipped-rows"
    for parameters in [
        {"page": 0},
        {"page": -1},
        {"page_size": 0},
        {"page_size": -1},
        {"page_size": 101},
    ]:
        response = client.get(path, params=parameters)
        assert response.status_code == 422, response.text
    largest_page = client.get(path, params={"page_size": 100})
    assert largest_page.status_code == 200, largest_page.text
    assert largest_page.json() == {"items": expected, "total": 25, "page": 1, "page_size": 100}
    assert_no_inventory(postgres_database, batches=2, rows=3)


def test_skip_report_requires_login_and_returns_404_for_unknown_batch(login_client, client):
    path = f"/api/imports/{uuid4()}/skipped-rows"
    assert client.get(path).status_code == 401
    assert login_client("staff").get(path).status_code == 404


def test_history_list_reads_counts_without_loading_full_skip_reports(
    login_client, postgres_database, mixed_ledger
):
    client = login_client("staff")
    response = preview(client, mixed_ledger[0])
    assert response.status_code == 201, response.text
    result_columns = []

    def capture_columns(connection, cursor, statement, parameters, context, executemany):
        if cursor.description:
            result_columns.append({column.name for column in cursor.description})

    event.listen(postgres_database.engine, "after_cursor_execute", capture_columns)
    try:
        history = client.get("/api/imports")
    finally:
        event.remove(postgres_database.engine, "after_cursor_execute", capture_columns)
    assert history.status_code == 200, history.text
    assert_private_absent(history)
    assert_counts(history.json()["items"][0], valid=3, skipped=25, status="previewed")
    assert any("file_sha256" in columns for columns in result_columns)
    assert all("skipped_rows" not in columns for columns in result_columns)
