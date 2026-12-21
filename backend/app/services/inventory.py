"""数量变更都在锁定 SKU 的短事务内执行；外部文件解析不持有数据库锁。"""

import hashlib
from collections import Counter
from collections.abc import Callable
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.inventory_schemas import (
    MAX_IMPORT_ROWS,
    MAX_QUANTITY,
    ImportParseResult,
    NormalizedImportRow,
)
from app.models import PN, SKU, AuditLog, ImportBatch, ImportRow, StockTxn, now_utc
from app.services.alias_guard import assert_pn_writable, lock_writable_pns, resolve_pn
from app.services.import_adapter import ImportAdapter, InvalidImportFile
from app.services.workbook_archive import parse_workbook_archive, save_workbook_archive
from app.stock_guard import post_unbound, require_legacy, require_unbound


def audit(database: Session, actor_id: UUID, action: str, entity_id: UUID, detail: dict) -> None:
    database.add(
        AuditLog(
            actor_id=actor_id, action=action, entity="inventory", entity_id=entity_id, detail=detail
        )
    )


def build_import_summary(rows, canonical_names: dict[str, str] | None = None) -> list[dict]:
    canonical_names = canonical_names or {}
    groups = {}
    for row in rows:
        pn = row.pn if hasattr(row, "pn") else row.pn_norm
        key = (canonical_names.get(pn, pn), row.grade)
        group = groups.setdefault(
            key,
            {
                "quantity": 0,
                "descriptions": set(),
                "ordered_pns": set(),
                "missing_received_count": 0,
            },
        )
        group["quantity"] += 1
        if row.description.strip():
            group["descriptions"].add(row.description.strip())
        if row.ordered_pn:
            group["ordered_pns"].add(row.ordered_pn)
        if not row.received_pn:
            group["missing_received_count"] += 1
    return [
        {
            "pn": pn,
            "grade": grade,
            "quantity": group["quantity"],
            "description": sorted(group["descriptions"])[0] if group["descriptions"] else "",
            "ordered_pns": sorted(group["ordered_pns"]),
            "missing_received_count": group["missing_received_count"],
            "conflicts": sorted(group["descriptions"]) if len(group["descriptions"]) > 1 else [],
        }
        for (pn, grade), group in sorted(groups.items())
    ]


def refresh_import_catalog(database: Session, pns) -> None:
    from app.services.catalog import refresh_catalog

    database.flush()
    for pn in pns:
        refresh_catalog(database, pn)


def preview_import(
    database: Session, *, content: bytes, filename: str, actor_id: UUID, adapter: ImportAdapter
) -> ImportBatch:
    require_unbound(database)
    digest = hashlib.sha256(content).hexdigest()
    existing = database.scalar(select(ImportBatch.id).where(ImportBatch.file_sha256 == digest))
    if existing:
        raise HTTPException(
            409, {"message": "相同内容的文件已导入或预览，请打开原批次", "batch_id": str(existing)}
        )
    database.rollback()  # 文件解析不占用数据库连接或锁。
    archive = None
    if adapter.version.startswith("project-ledger-"):
        # 先只读验证容器结构，再单独提交私有档案；业务模板错误不会丢失原件。
        raw = parse_workbook_archive(content, filename)
        archive = save_workbook_archive(
            database, content=content, filename=filename, actor_id=actor_id, parsed=raw
        )
        database.commit()
    try:
        parsed = adapter.parse(content, filename)
        # 老适配器集中兼容；重新校验模型实例，避免被修改后的实例绕过规范行校验。
        if isinstance(parsed, list):
            parsed = {
                "rows": [
                    row.model_dump(warnings=False) if isinstance(row, NormalizedImportRow) else row
                    for row in parsed
                ],
                "skipped_rows": [],
            }
        elif isinstance(parsed, ImportParseResult):
            parsed = parsed.model_dump(warnings=False)
        result = ImportParseResult.model_validate(parsed)
    except (ValidationError, InvalidImportFile) as error:
        message = (
            "模板解析的规范行无效，请检查列映射"
            if isinstance(error, ValidationError)
            else str(error)
        )
        if archive is not None:
            archive.status, archive.error = "rejected", message
            database.commit()
        raise InvalidImportFile(message) from None
    rows, skipped_rows = result.rows, result.skipped_rows
    total_rows = len(rows) + len(skipped_rows)
    if not 1 <= total_rows <= MAX_IMPORT_ROWS:
        raise InvalidImportFile(f"非空实物明细须为 1 至 {MAX_IMPORT_ROWS} 行（含跳过行）")
    row_numbers = [row.row_number for row in rows] + [row.row_number for row in skipped_rows]
    if len(set(row_numbers)) != total_rows:
        raise InvalidImportFile("模板解析出现重复行号，请检查列映射")
    existing_pns = (
        database.scalars(select(PN).where(PN.pn_norm.in_({row.pn for row in rows}))).all()
        if rows
        else []
    )
    canonical_names = {pn.pn_norm: resolve_pn(database, pn.id).pn_norm for pn in existing_pns}
    batch = ImportBatch(
        file_name=filename,
        file_sha256=digest,
        adapter_version=adapter.version,
        rows=len(rows),
        skipped_rows=[
            row.model_dump() for row in sorted(skipped_rows, key=lambda row: row.row_number)
        ],
        created_by=actor_id,
        summary=build_import_summary(rows, canonical_names),
    )
    database.add(batch)
    try:
        database.flush()
        if archive is not None:
            archive.batch_id, archive.status, archive.error = batch.id, "accepted", ""
        if rows:
            database.execute(
                insert(ImportRow),
                [
                    dict(
                        batch_id=batch.id,
                        row_number=row.row_number,
                        pn_norm=row.pn,
                        ordered_pn=row.ordered_pn,
                        received_pn=row.received_pn,
                        source_sheet=row.source_sheet,
                        grade=row.grade,
                        sn=row.sn,
                        description=row.description,
                        occurred_at=row.occurred_at,
                        origin={
                            "source_company": row.source_company,
                            "source_location": row.source_location,
                            "source_batch": row.source_batch,
                            "source_category": row.source_category,
                            "physical_pn": row.physical_pn,
                        },
                    )
                    for row in rows
                ],
            )
        audit(
            database,
            actor_id,
            "import.preview",
            batch.id,
            {"rows": len(rows), "skipped_count": len(skipped_rows), "total_rows": total_rows},
        )
        database.commit()
    except IntegrityError:
        database.rollback()
        existing = database.scalar(select(ImportBatch.id).where(ImportBatch.file_sha256 == digest))
        if existing:
            raise HTTPException(
                409,
                {"message": "相同内容的文件已导入或预览，请打开原批次", "batch_id": str(existing)},
            ) from None
        raise
    return batch


def _batch(database: Session, batch_id: UUID) -> ImportBatch:
    batch = database.scalar(select(ImportBatch).where(ImportBatch.id == batch_id).with_for_update())
    if batch is None:
        raise HTTPException(404, "导入批次不存在")
    return batch


def _lock_skus(database: Session, ids, *, allow_inactive: bool = False) -> dict[UUID, SKU]:
    ids = set(ids)
    pn_ids = database.scalars(select(SKU.pn_id).where(SKU.id.in_(ids)).distinct()).all()
    lock_writable_pns(database, pn_ids, allow_inactive=allow_inactive)
    require_unbound(database, pn_ids)
    return {
        sku.id: sku
        for sku in database.scalars(
            select(SKU)
            .where(SKU.id.in_(ids))
            .order_by(SKU.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    }


def _change(sku: SKU, qty: int) -> None:
    balance = sku.qty_on_hand + qty
    if balance < 0:
        raise HTTPException(409, "当前库存不足以整批撤销；请核对后处理，尚未修改任何库存")
    if balance > MAX_QUANTITY:
        raise HTTPException(409, "库存数量超出上限")
    sku.qty_on_hand = balance
    sku.stock_revision += 1


def confirm_import(
    database: Session,
    *,
    batch_id: UUID,
    actor_id: UUID,
    on_pn_created: Callable[[Session, PN], None] | None = None,
) -> ImportBatch:
    require_unbound(database)
    batch = _batch(database, batch_id)
    if batch.status == "applied":
        return batch
    if batch.status == "reverted":
        raise HTTPException(409, "该批次已撤销，不能再次入账")
    if batch.rows == 0:
        raise HTTPException(409, "本批次全部实物行均已跳过，没有可入库的数量")
    rows = database.scalars(
        select(ImportRow).where(ImportRow.batch_id == batch_id).order_by(ImportRow.row_number)
    ).all()
    pn_names = sorted({row.pn_norm for row in rows})
    # 批量插入减少往返；PN、SKU 的插入和加锁仍固定顺序。
    new_pn_ids = set(
        database.scalars(
            pg_insert(PN).on_conflict_do_nothing(index_elements=[PN.pn_norm]).returning(PN.id),
            [dict(pn_norm=name, pn_display=name, created_by=actor_id) for name in pn_names],
        ).all()
    )
    originals = database.scalars(select(PN).where(PN.pn_norm.in_(pn_names)).order_by(PN.id)).all()
    resolved = {pn.pn_norm: resolve_pn(database, pn.id) for pn in originals}
    roots = {pn.id: pn for pn in resolved.values()}
    # 连同原始别名一起锁，等待期间主PN若变化则拒绝本次确认，让调用者刷新重试。
    locked_ids = set(roots) | {pn.id for pn in originals}
    database.scalars(
        select(PN)
        .where(PN.id.in_(locked_ids))
        .order_by(PN.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for original in originals:
        if resolve_pn(database, original.id).id != resolved[original.pn_norm].id:
            raise HTTPException(409, "PN 合并关系已变化，请刷新后重新确认")
    pns = list(roots.values())
    reactivated_ids = {pn.id for pn in pns if not pn.catalog_active}
    for pn in pns:
        # 规范化后的有效收货行可使历史辅助编号重新成为独立商品。
        assert_pn_writable(database, pn, allow_inactive=True)
        pn.catalog_active = True
    database.execute(
        pg_insert(SKU).on_conflict_do_nothing(index_elements=[SKU.pn_id, SKU.grade]),
        [
            dict(pn_id=pn.id, grade=grade)
            for pn in sorted(pns, key=lambda pn: pn.id)
            for grade in ("bad", "good")
        ],
    )
    sku_ids = {
        (sku.pn_id, sku.grade): sku.id
        for sku in database.scalars(select(SKU).where(SKU.pn_id.in_(roots))).all()
    }
    by_key = {
        (name, grade): sku_ids[pn.id, grade]
        for name, pn in resolved.items()
        for grade in ("bad", "good")
    }
    skus = _lock_skus(database, by_key.values())
    totals = Counter(by_key[row.pn_norm, row.grade] for row in rows)
    for sku_id, qty in totals.items():
        if skus[sku_id].qty_on_hand + qty > MAX_QUANTITY:
            raise HTTPException(409, "库存数量超出上限")
    with post_unbound(database, roots.keys()):
        transactions = []
        for row in rows:
            sku = skus[by_key[row.pn_norm, row.grade]]
            row.sku_id = sku.id
            _change(sku, 1)
            transactions.append(
                dict(
                    sku_id=sku.id,
                    kind="in",
                    qty=1,
                    balance_after=sku.qty_on_hand,
                    sn=row.sn,
                    origin=row.origin,
                    reason="Excel 实物明细入库",
                    batch_id=batch.id,
                    row_number=row.row_number,
                    operator_id=actor_id,
                )
            )
        database.execute(insert(StockTxn), transactions)
    batch.status = "applied"
    batch.applied_at = now_utc()
    audit(
        database,
        actor_id,
        "import.confirm",
        batch.id,
        {"rows": batch.rows, "skipped_count": batch.skipped_count, "total_rows": batch.total_rows},
    )
    # 调用方可注入事务校验 hook；只处理真正新建 PN，同事务提交，
    # 不在尚未接入 AI 的分支中创建不可执行的占位任务。
    refresh_import_catalog(database, pns)
    if on_pn_created is not None:
        for pn in pns:
            if pn.id in new_pn_ids or pn.id in reactivated_ids:
                on_pn_created(database, pn)
    database.commit()
    return batch


def revert_import(database: Session, *, batch_id: UUID, actor_id: UUID, reason: str) -> ImportBatch:
    require_unbound(database)
    batch = _batch(database, batch_id)
    if batch.status == "reverted":
        return batch
    if batch.status != "applied":
        raise HTTPException(409, "只有已入库批次可以撤销")
    rows = database.scalars(select(ImportRow).where(ImportRow.batch_id == batch_id)).all()
    totals = Counter(row.sku_id for row in rows)
    skus = _lock_skus(database, totals)
    if any(skus[sku_id].qty_on_hand < qty for sku_id, qty in totals.items()):
        raise HTTPException(409, "当前库存不足以整批撤销；请核对后处理，尚未修改任何库存")
    with post_unbound(database, {s.pn_id for s in skus.values()}):
        for index, (sku_id, qty) in enumerate(sorted(totals.items()), start=1):
            sku = skus[sku_id]
            _change(sku, -qty)
            database.add(
                StockTxn(
                    sku_id=sku_id,
                    kind="revert",
                    qty=-qty,
                    balance_after=sku.qty_on_hand,
                    reason=reason,
                    batch_id=batch_id,
                    row_number=index,
                    operator_id=actor_id,
                )
            )
    batch.status = "reverted"
    batch.reverted_at = now_utc()
    audit(
        database,
        actor_id,
        "import.revert",
        batch.id,
        {
            "reason": reason,
            "rows": batch.rows,
            "skipped_count": batch.skipped_count,
            "total_rows": batch.total_rows,
        },
    )
    refresh_import_catalog(
        database,
        database.scalars(select(PN).where(PN.id.in_({sku.pn_id for sku in skus.values()}))).all(),
    )
    database.commit()
    return batch


def adjust_stock(
    database: Session,
    *,
    sku_id: UUID,
    quantity: int,
    expected_revision: int,
    reason: str,
    actor_id: UUID,
) -> SKU:
    require_unbound(database)
    sku = _lock_skus(database, [sku_id]).get(sku_id)
    if sku is None:
        raise HTTPException(404, "商品不存在")
    if sku.stock_revision != expected_revision:
        raise HTTPException(409, "库存已被修改，请刷新数量后重新盘点")
    qty = quantity - sku.qty_on_hand
    with post_unbound(database, [sku.pn_id]):
        _change(sku, qty)
        database.add(
            StockTxn(
                sku_id=sku.id,
                kind="adjust",
                qty=qty,
                balance_after=sku.qty_on_hand,
                reason=reason,
                operator_id=actor_id,
            )
        )
    audit(
        database,
        actor_id,
        "stock.adjust",
        sku.id,
        {"qty": qty, "quantity": quantity, "reason": reason},
    )
    database.commit()
    return sku


def apply_opening(
    database: Session,
    *,
    sku_id: UUID,
    quantity: int,
    external_reference: str,
    actor_id: UUID,
    reason: str,
    origin: dict | None = None,
) -> StockTxn:
    """旧库迁移期初；调用方提交事务。只追加、不覆盖现有数量，相同来源只入账一次。"""
    require_legacy(database)
    if type(quantity) is not int or not 0 <= quantity <= MAX_QUANTITY:
        raise ValueError("期初数量必须为非负整数")
    if not external_reference or len(external_reference) > 256 or not reason.strip():
        raise ValueError("期初必须提供稳定来源标识和原因")
    # 相同来源串行化后再锁 SKU，覆盖调用者误把相同来源指向不同 SKU 的情况。
    lock = int.from_bytes(hashlib.sha256(external_reference.encode()).digest()[:8], signed=True)
    database.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    existing = database.scalar(
        select(StockTxn).where(StockTxn.external_reference == external_reference)
    )
    if existing:
        if existing.sku_id != sku_id or existing.qty != quantity or existing.kind != "opening":
            raise HTTPException(409, "期初来源已入账且参数不一致")
        return existing
    sku = _lock_skus(database, [sku_id]).get(sku_id)
    if sku is None:
        raise HTTPException(404, "商品不存在")
    _change(sku, quantity)
    txn = StockTxn(
        sku_id=sku.id,
        kind="opening",
        qty=quantity,
        balance_after=sku.qty_on_hand,
        reason=reason,
        operator_id=actor_id,
        external_reference=external_reference,
        origin=origin or {},
    )
    database.add(txn)
    database.flush()
    audit(
        database, actor_id, "stock.opening", txn.id, {"qty": quantity, "source": external_reference}
    )
    return txn
