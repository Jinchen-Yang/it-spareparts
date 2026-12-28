"""服务重新校验适配器输出，不接受交叉行号或携带原始数据的跳过报告。"""

import pytest
from sqlalchemy import func, select

from app.inventory_schemas import ImportParseResult, NormalizedImportRow, SkippedImportRow
from app.models import ImportBatch, ImportRow
from app.services.import_adapter import get_import_adapter

PRIVATE_VALUE = "PRIVATE-RAW-SN-AND-SOURCE"


def invalid_result(case):
    row = NormalizedImportRow(row_number=2, pn="DEMO", sn=PRIVATE_VALUE)
    skipped = SkippedImportRow(row_number=3, reason_code="missing_pn")
    if case == "crossed_row_number":
        return ImportParseResult(
            rows=[row], skipped_rows=[SkippedImportRow(row_number=2, reason_code="missing_grade")]
        )
    if case == "duplicate_skipped_row_number":
        return ImportParseResult(rows=[row], skipped_rows=[skipped, skipped])
    if case in {"unsafe_reason", "raw_extra_field"}:
        raw = {"row_number": 3, "reason_code": "missing_pn"}
        if case == "unsafe_reason":
            raw["reason_code"] = PRIVATE_VALUE
        else:
            raw["sn"] = PRIVATE_VALUE
        return ImportParseResult.model_construct(rows=[row], skipped_rows=[raw])
    if case == "total_nonempty_5001":
        return ImportParseResult(
            rows=[NormalizedImportRow(row_number=number, pn="DEMO") for number in range(1, 2501)],
            skipped_rows=[
                SkippedImportRow(row_number=number, reason_code="missing_pn")
                for number in range(2501, 5002)
            ],
        )
    # Pydantic 默认不在实例赋值时校验；服务必须重新校验旧 list 和新 result。
    row.sn = {"private": PRIVATE_VALUE}
    if case == "mutated_old_list":
        return [row]
    assert case == "mutated_new_result"
    return ImportParseResult(rows=[row])


@pytest.mark.parametrize(
    "case",
    [
        "crossed_row_number",
        "duplicate_skipped_row_number",
        "unsafe_reason",
        "raw_extra_field",
        "total_nonempty_5001",
        "mutated_old_list",
        "mutated_new_result",
    ],
)
def test_service_rejects_invalid_adapter_results_without_persisting_or_disclosing(
    login_client, test_app, postgres_database, capsys, case
):
    class InvalidAdapter:
        configured = True
        version = "invalid-recorded-v1"

        def parse(self, content, filename):
            return invalid_result(case)

    test_app.dependency_overrides[get_import_adapter] = InvalidAdapter
    client = login_client("staff")
    response = client.post(
        "/api/imports/preview",
        params={"filename": "synthetic.xlsx"},
        content=b"synthetic-invalid-adapter-response",
    )
    assert response.status_code == 422, response.text
    assert PRIVATE_VALUE not in response.text
    assert PRIVATE_VALUE not in capsys.readouterr().err
    with postgres_database.sessions() as database:
        assert database.scalar(select(func.count()).select_from(ImportBatch)) == 0
        assert database.scalar(select(func.count()).select_from(ImportRow)) == 0
