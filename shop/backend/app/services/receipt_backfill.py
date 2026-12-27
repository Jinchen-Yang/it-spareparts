"""用匹配原件补齐历史档案并修正实收归属；默认只读，调用方控制事务。"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from uuid import UUID

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import PN, SKU, AgentJob, ImportBatch, ImportRow, StockTxn, now_utc
from app.services.inventory import (
    _change,
    _lock_skus,
    audit,
    build_import_summary,
    refresh_import_catalog,
)
from app.services.pn import normalize_pn
from app.services.project_ledger import ProjectLedgerImportAdapter
from app.services.workbook_archive import parse_workbook_archive, save_workbook_archive
from app.stock_guard import LEGACY_DISABLED, require_legacy


def _validate_old(row: ImportRow, parsed) -> None:
    expected = {
        "source_company": parsed.source_company,
        "source_location": parsed.source_location,
        "source_batch": parsed.source_batch,
        "source_category": parsed.source_category,
        "physical_pn": parsed.physical_pn,
    }
    if (
        row.pn_norm != normalize_pn(parsed.ordered_pn)
        or row.grade != parsed.grade
        or row.sn != parsed.sn
        or row.description != parsed.description
        or row.occurred_at != parsed.occurred_at
        or row.origin != expected
    ):
        raise ValueError(f"第 {row.row_number} 行与已入库记录不一致；未修改库存")


def backfill_receipts(
    database: Session, *, batch_id: UUID, content: bytes, actor_id: UUID, apply: bool = False
) -> dict:
    """apply=True 仅修改当前事务；调用方必须显式 commit，任何错误应 rollback。"""
    if apply:
        require_legacy(database)
    batch = database.get(ImportBatch, batch_id)
    if batch is None:
        raise ValueError("导入批次不存在")
    if hashlib.sha256(content).hexdigest() != batch.file_sha256:
        raise ValueError("原件指纹不匹配；未修改库存")
    if batch.receipt_backfilled_at is not None:
        return {"batch_id": str(batch_id), "already_applied": True, "rows": batch.rows}
    if batch.adapter_version not in {"project-ledger-v1", "project-ledger-v2"}:
        raise ValueError("仅允许修正旧版回收台账批次")
    if batch.status != "applied":
        raise ValueError("仅允许修正尚未撤销的已入库批次")
    parsed = ProjectLedgerImportAdapter().parse(content, batch.file_name)
    raw = parse_workbook_archive(content, batch.file_name) if apply else None
    # 原件解析在锁外进行；准备写入后重读批次及明细。
    if apply:
        batch = database.scalar(
            select(ImportBatch)
            .where(ImportBatch.id == batch_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if batch.receipt_backfilled_at is not None:
            return {"batch_id": str(batch_id), "already_applied": True, "rows": batch.rows}
        if batch.status != "applied":
            raise ValueError("批次状态已变化；未修改库存")
    statement = (
        select(ImportRow).where(ImportRow.batch_id == batch_id).order_by(ImportRow.row_number)
    )
    if apply:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    rows = database.scalars(statement).all()
    expected = {row.row_number: row for row in parsed.rows}
    if (
        len(rows) != len(expected)
        or batch.rows != len(rows)
        or set(expected) != {row.row_number for row in rows}
        or batch.skipped_rows != [row.model_dump() for row in parsed.skipped_rows]
    ):
        raise ValueError("有效行或跳过报告不匹配；未修改库存")
    for row in rows:
        _validate_old(row, expected[row.row_number])
    originals = list(
        database.scalars(
            select(StockTxn).where(StockTxn.batch_id == batch_id, StockTxn.kind == "in")
        )
    )
    original_by_row = {entry.row_number: entry for entry in originals}
    if len(originals) != len(rows) or any(
        row.row_number not in original_by_row
        or original_by_row[row.row_number].qty != 1
        or original_by_row[row.row_number].sku_id != row.sku_id
        or original_by_row[row.row_number].sn != row.sn
        for row in rows
    ):
        raise ValueError("历史入库流水与明细不一致；未修改库存")
    changed = [row for row in rows if row.pn_norm != expected[row.row_number].pn]
    report = {
        "batch_id": str(batch_id),
        "already_applied": False,
        "rows": len(rows),
        "changed_rows": len(changed),
        "changed_by_grade": dict(Counter(row.grade for row in changed)),
        "total_by_grade": dict(Counter(row.grade for row in rows)),
        "target_pns": len({row.pn for row in parsed.rows}),
    }
    if not apply:
        return report
    target_names = sorted({row.pn for row in parsed.rows})
    database.execute(
        pg_insert(PN).on_conflict_do_nothing(index_elements=[PN.pn_norm]),
        [{"pn_norm": name, "pn_display": name, "created_by": actor_id} for name in target_names],
    )
    source_skus = {
        sku.id: sku
        for sku in database.scalars(select(SKU).where(SKU.id.in_({row.sku_id for row in rows})))
    }
    if len(source_skus) != len({row.sku_id for row in rows}):
        raise ValueError("历史明细缺少库存归属；未修改库存")
    source_ids = {sku.pn_id for sku in source_skus.values()}
    targets = database.scalars(select(PN).where(PN.pn_norm.in_(target_names))).all()
    affected_ids = source_ids | {pn.id for pn in targets}
    affected = database.scalars(
        select(PN)
        .where(PN.id.in_(affected_ids))
        .order_by(PN.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if any(pn.merged_into_id is not None for pn in affected):
        raise ValueError("涉及人工合并的 PN，须先人工核对；未修改库存")
    by_name = {pn.pn_norm: pn for pn in affected}
    by_id = {pn.id: pn for pn in affected}
    for row in rows:
        source = source_skus[row.sku_id]
        if source.grade != row.grade or by_id[source.pn_id].pn_norm != row.pn_norm:
            raise ValueError("历史明细库存归属与原 PN 不一致；未修改库存")
    database.execute(
        pg_insert(SKU).on_conflict_do_nothing(index_elements=[SKU.pn_id, SKU.grade]),
        [
            {"pn_id": by_name[name].id, "grade": grade}
            for name in target_names
            for grade in ("good", "bad")
        ],
    )
    all_skus = database.scalars(select(SKU).where(SKU.pn_id.in_(affected_ids))).all()
    by_key = {(sku.pn_id, sku.grade): sku.id for sku in all_skus}
    # 多批次回填会再次遇到前一批停用的下单编号；仍检查合并屏障，
    # 待本批明细归属更新后按全部已入库批次重新计算 active 状态。
    skus = _lock_skus(database, [sku.id for sku in all_skus], allow_inactive=True)
    before_by_grade = {
        grade: sum(sku.qty_on_hand for sku in skus.values() if sku.grade == grade)
        for grade in ("good", "bad")
    }
    outgoing = Counter(row.sku_id for row in changed)
    if any(skus[sku_id].qty_on_hand < qty for sku_id, qty in outgoing.items()):
        raise ValueError("源库存不足以重归属；未修改库存")
    batch.original_summary = batch.summary
    entries = []
    for row in rows:
        item = expected[row.row_number]
        target = skus[by_key[by_name[item.pn].id, row.grade]]
        if row.sku_id != target.id:
            source = skus[row.sku_id]
            for sku, kind, qty in ((source, "reassign_out", -1), (target, "reassign_in", 1)):
                _change(sku, qty)
                entries.append(
                    {
                        "sku_id": sku.id,
                        "kind": kind,
                        "qty": qty,
                        "balance_after": sku.qty_on_hand,
                        "sn": row.sn,
                        "origin": {"ordered_pn": item.ordered_pn, "received_pn": item.received_pn},
                        "reason": "按原始工作簿修正为实收 PN 归属",
                        "batch_id": batch_id,
                        "row_number": row.row_number,
                        "operator_id": actor_id,
                    }
                )
        row.pn_norm, row.sku_id = item.pn, target.id
        row.ordered_pn, row.received_pn = item.ordered_pn, item.received_pn
        row.source_sheet = item.source_sheet
    if any(
        sum(sku.qty_on_hand for sku in skus.values() if sku.grade == grade) != quantity
        for grade, quantity in before_by_grade.items()
    ):
        raise ValueError("重归属前后好坏件总量不守恒；请回滚当前事务")
    if entries:
        database.execute(insert(StockTxn), entries)
    archive = save_workbook_archive(
        database, content=content, filename=batch.file_name, actor_id=actor_id, parsed=raw
    )
    archive.batch_id, archive.status, archive.error = batch_id, "accepted", ""
    batch.summary = build_import_summary(parsed.rows)
    batch.receipt_backfilled_at = now_utc()
    database.flush()
    active_ids = set(
        database.scalars(
            select(SKU.pn_id)
            .join(ImportRow, ImportRow.sku_id == SKU.id)
            .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
            .where(ImportBatch.status == "applied", SKU.pn_id.in_(affected_ids))
            .distinct()
        )
    )
    for pn in affected:
        pn.catalog_active = pn.id in active_ids or any(
            sku.qty_on_hand > 0 for sku in skus.values() if sku.pn_id == pn.id
        )
        if not pn.catalog_active:
            for job in database.scalars(
                select(AgentJob)
                .where(
                    AgentJob.pn_id == pn.id,
                    AgentJob.kind == "research",
                    AgentJob.status.in_(["queued", "running"]),
                )
                .with_for_update()
            ):
                job.status, job.error, job.finished_at = (
                    "cancelled",
                    "原编号现作为下单 PN 辅助检索",
                    now_utc(),
                )
                job.lease_token = job.locked_until = None
    refresh_import_catalog(database, affected)
    report["inactive_pns"] = sum(not pn.catalog_active for pn in affected)
    audit(database, actor_id, "import.receipt_backfill", batch_id, report)
    database.flush()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True, type=UUID)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--actor-id", required=True, type=UUID)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from app.config import Settings
    from app.db import Database

    settings = Settings()
    if args.apply and settings.inventree_enabled:
        parser.error(LEGACY_DISABLED)
    database = Database(settings)
    with database.sessions() as session:
        report = backfill_receipts(
            session,
            batch_id=args.batch_id,
            content=args.file.read_bytes(),
            actor_id=args.actor_id,
            apply=args.apply,
        )
        if args.apply:
            session.commit()
        print(json.dumps(report, ensure_ascii=False))
    database.dispose()


if __name__ == "__main__":
    main()
