"""从原有调用入口验证入库拆分前后的事务、归档和单据解析契约。"""

import hashlib
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.etl import expense_void, loader, mapping, pipeline
from app.etl.transform import TransformResult
from app.services import maintenance_doc_import as docs
from app.services import maintenance_return_receipt_import as receipts


def test_receipts_and_general_import_share_archive_and_document_rules():
    assert receipts.archive_bytes is pipeline.archive_bytes
    assert receipts.verify_archive is pipeline.verify_archive
    assert receipts.MAX_PREVIEW_BYTES == docs.MAX_PREVIEW_BYTES == 256 * 1024 * 1024
    assert receipts._clean is docs._clean
    assert receipts._WBDD_RE is docs._WBDD_RE

    # 单据解析取第一个单号，返件导入还要能检测到同一格中的不同单号。
    cell = "关联 WBDD-20261201-0012、WBDD-20261202-0034"
    assert docs._clean(cell, docs._WBDD_RE) == "WBDD-20261201-0012"
    assert receipts._WBDD_RE.findall(cell) == ["WBDD-20261201-0012", "WBDD-20261202-0034"]


def test_registered_archive_cannot_be_rehashed_after_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "raw_file_dir", str(tmp_path))
    original = b"original upload"
    digest = hashlib.sha256(original).hexdigest()
    path = receipts.archive_bytes(original, digest)
    pipeline.verify_archive(path, digest)
    Path(path).write_bytes(b"modified upload")

    # 已登记的批量原件必须匹配清单，不能把改写后的内容当作新上传再算一次摘要。
    session = Mock(spec=Session)
    with patch.object(pipeline, "sha256_file") as hash_upload:
        with pytest.raises(pipeline.ArchiveError):
            pipeline.run_import(session, path, "receipt.xlsx", expected_file_hash=digest)
    hash_upload.assert_not_called()
    assert not session.method_calls  # 在导入锁和失败批次之前拒绝
    assert Path(path).read_bytes() == b"modified upload"


@pytest.mark.parametrize(
    ("file_type", "handler"),
    [
        (mapping.PURCHASE, "_load_orders"),
        (mapping.SALES, "_load_orders"),
        (mapping.MAINTENANCE, "_load_maintenance"),
        (mapping.EXPENSE, "_load_expense"),
        (mapping.INVENTORY, "_load_inventory"),
    ],
)
def test_load_forwards_caller_context_without_ending_transaction(file_type, handler):
    session = Mock(spec=Session)
    result = TransformResult(file_type=file_type)
    snapshot = date(2026, 12, 1)
    envelope = loader.MaintenanceImportLockEnvelope(target_project_ids={"p1"})
    counts = {"inserted": 2, "updated": 1}
    with patch.object(loader, handler, autospec=True, return_value=counts) as write:
        returned = loader.load(
            session, result, 17, snapshot, mode="upsert", operated_by="operator",
            audit_overwrites=True, maintenance_lock_envelope=envelope,
            expected_void_fingerprint="preview",
        )

    mode_or_date = snapshot if file_type == mapping.INVENTORY else "upsert"
    common = (session, result, 17, mode_or_date, "operator", True)
    if file_type == mapping.MAINTENANCE:
        write.assert_called_once_with(*common, envelope)
        assert write.call_args.args[-1] is envelope
    elif file_type == mapping.EXPENSE:
        write.assert_called_once_with(*common, expected_void_fingerprint="preview")
    else:
        write.assert_called_once_with(*common)
    assert write.call_args.args[1] is result
    assert returned is counts
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


def test_expense_preview_drift_escapes_load_before_writes():
    session = Mock(spec=Session)
    session.scalars.return_value = []
    result = TransformResult(
        file_type=mapping.EXPENSE,
        lines=[{"raw_line_id": "row-1", "linked_sales_order_no": "XSDD-20261201-0001"}],
        expense_anchors=["XSDD-20261201-0001"],
    )
    with pytest.raises(expense_void.VoidPlanDrift):
        loader.load(
            session, result, 17, date(2026, 12, 1), mode="upsert",
            expected_void_fingerprint="0" * 64,
        )
    # 让 pipeline 的保存点接管失败，首次复核只允许查询已有报销行。
    assert session.scalars.called
    assert {call[0] for call in session.method_calls} == {"scalars"}


def test_unexpected_assignment_conflict_reaches_caller_even_without_fact_changes():
    session = MagicMock(spec=Session)
    # skip 既有单头，无新增行。首次查挂靠为空，保存点结束后出现未预锁的项目。
    session.execute.return_value.all.side_effect = [[], [("order-1", 41)]]
    session.scalars.side_effect = [[], ["new-project"]]
    order = {
        "raw_order_id": "order-1", "order_no": "WBDD-20261201-0012",
        "order_date": date(2026, 12, 1), "data_status": "已生效",
    }
    result = TransformResult(file_type=mapping.MAINTENANCE, orders={"order-1": order})
    with pytest.raises(loader.ImportConcurrencyConflict) as conflict:
        loader.load(session, result, 17, date(2026, 12, 1))
    assert type(conflict.value) is loader.WorkbookInvalidationConflictError
    session.begin_nested.assert_called_once_with()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
