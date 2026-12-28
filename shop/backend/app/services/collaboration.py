"""Excel 覆盖层预览/确认；库存只消费已有有效实物行，所有写入原子提交。"""

import json
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
from openpyxl.utils import get_column_letter
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collaboration_models import WorkbookCellOverride, WorkbookCollaboration, WorkbookEdit
from app.collaboration_schemas import CellChange
from app.inventory_models import ImportBatch, ImportRow, WorkbookArchive, WorkbookArchiveRow
from app.inventory_schemas import MAX_QUANTITY, NormalizedImportRow
from app.models import PN, SKU, AuditLog, Image, StockTxn, now_utc
from app.services.alias_guard import assert_pn_writable, resolve_pn
from app.services.import_adapter import InvalidImportFile
from app.services.inventory import _change, build_import_summary, refresh_import_catalog
from app.services.pn import normalize_pn
from app.services.project_ledger import SHEET_NAME, _occurred_at, _text
from app.stock_guard import post_unbound, require_unbound

PREVIEW_SECONDS = 900


def archive_or_404(session, archive_id):
    archive = session.get(WorkbookArchive, archive_id)
    if archive is None:
        raise HTTPException(404, "原始工作簿不存在")
    return archive


def revision(session, archive_id):
    return (
        session.scalar(
            select(WorkbookCollaboration.revision).where(
                WorkbookCollaboration.archive_id == archive_id
            )
        )
        or 0
    )


def workbook_view(session, archive):
    batch = session.get(ImportBatch, archive.batch_id) if archive.batch_id else None
    return dict(
        id=archive.id,
        file_name=archive.file_name,
        sheets=archive.sheets,
        revision=revision(session, archive.id),
        batch_id=archive.batch_id,
        batch_status=batch.status if batch else None,
        status=archive.status,
        created_at=archive.created_at,
    )


def _overrides(session, row_ids):
    return {
        (item.row_id, item.column_number): item.value
        for item in session.scalars(
            select(WorkbookCellOverride).where(WorkbookCellOverride.row_id.in_(row_ids))
        )
    }


def _cells(row, overrides):
    values = {cell["column"]: dict(cell) for cell in row.cells}
    for (row_id, column), value in overrides.items():
        if row_id != row.id:
            continue
        cell = values.setdefault(column, {"column": column, "number_format": "General"})
        cell.update(
            value=value,
            data_type="s" if isinstance(value, str) else "b" if isinstance(value, bool) else "n",
            formula=None,
            cached_value=None,
        )
    return values


def _sheet_columns(session, archive, sheet_name):
    # 原表中出现过的最右列，包含无表头列；列范围不由分页内容决定。
    highest = (
        session.scalar(
            text("""
        SELECT max((cell->>'column')::int) FROM workbook_archive_row,
        LATERAL jsonb_array_elements(cells) AS cell
        WHERE archive_id=:archive AND sheet_name=:sheet
    """),
            {"archive": archive.id, "sheet": sheet_name},
        )
        or 1
    )
    return range(1, highest + 1)


def _row_status(row, business, batch):
    if row.sheet_name != SHEET_NAME or row.row_number == 1:
        return "non_inventory", "此行仅修改协作表，不计入库存。"
    if business is None:
        return "skipped", "此行未入库，仅修改协作表；如需入库请另走导入。"
    if batch.status == "reverted":
        return "reverted", "批次已撤销；此行仅修改协作表，不重新入库。"
    if batch.status == "previewed":
        return "pending", "批次尚未确认；有效字段同步到导入预览，当前不增加库存。"
    return "inventory", "已入库实物行；修改实收 PN 或好坏件将预览并调整库存归属。"


def _identity(session, name):
    original = session.scalar(select(PN).where(PN.pn_norm == name))
    if original is None:
        return {"name": name, "pn_id": None, "path": []}
    path, node = [], original
    while node is not None and node.id not in path and len(path) < 64:
        path.append(node.id)
        if node.merged_into_id is None:
            return {
                "name": node.pn_norm,
                "pn_id": str(node.id),
                "path": [str(value) for value in path],
            }
        node = session.get(PN, node.merged_into_id, populate_existing=True)
    raise HTTPException(409, "PN 合并关系异常，请联系管理员")


def _row_name(row, values, sheet):
    if row.row_number == 1:
        return ""
    headers = {item["column"]: str(item["value"]).strip() for item in sheet.get("headers", [])}
    received = (
        8
        if row.sheet_name == SHEET_NAME
        else next(
            (
                column
                for column, label in headers.items()
                if label in {"实物PN", "实收PN", "实收 PN"}
            ),
            None,
        )
    )
    ordered = (
        4
        if row.sheet_name == SHEET_NAME
        else next(
            (column for column, label in headers.items() if label in {"PN", "下单PN", "下单 PN"}),
            None,
        )
    )
    for column in (received, ordered):
        source = values.get(column, {})
        raw = source.get("value")
        if raw is not None and str(raw).strip():
            try:
                return normalize_pn(
                    _text(
                        SimpleNamespace(
                            value=raw,
                            data_type=source.get("data_type", "n"),
                            number_format=source.get("number_format", "General"),
                        ),
                        row.row_number,
                        "PN",
                        identifier=True,
                    )
                )
            except InvalidImportFile:
                return ""
    return ""


def read_rows(session, archive, storage, sheet_name, page, page_size):
    start_revision = revision(session, archive.id)
    sheet_name = sheet_name or (archive.sheets[0]["name"] if archive.sheets else "")
    sheet = next((sheet for sheet in archive.sheets if sheet["name"] == sheet_name), None)
    if sheet is None:
        raise HTTPException(404, "工作表不存在")
    statement = select(WorkbookArchiveRow).where(
        WorkbookArchiveRow.archive_id == archive.id, WorkbookArchiveRow.sheet_name == sheet_name
    )
    rows = session.scalars(
        statement.order_by(WorkbookArchiveRow.row_number)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    header_row = session.scalar(statement.where(WorkbookArchiveRow.row_number == 1))
    overrides = _overrides(
        session, {row.id for row in rows} | ({header_row.id} if header_row else set())
    )
    header = _cells(header_row, overrides) if header_row else {}
    original_labels = {item["column"]: str(item["value"]) for item in sheet.get("headers", [])}
    columns = [
        dict(
            column=column,
            letter=get_column_letter(column),
            label=str(header.get(column, {}).get("value") or f"无表头 {get_column_letter(column)}"),
            original_label=original_labels.get(column, ""),
        )
        for column in _sheet_columns(session, archive, sheet_name)
    ]
    batch = session.get(ImportBatch, archive.batch_id) if archive.batch_id else None
    business = (
        {
            row.row_number: row
            for row in session.scalars(
                select(ImportRow).where(
                    ImportRow.batch_id == archive.batch_id,
                    ImportRow.source_sheet == sheet_name,
                    ImportRow.row_number.in_([row.row_number for row in rows]),
                )
            )
        }
        if batch
        else {}
    )
    items = []
    for row in rows:
        raw = {cell["column"]: cell for cell in row.cells}
        current = _cells(row, overrides)
        status, message = _row_status(row, business.get(row.row_number), batch)
        matched = None
        identity = _identity(session, _row_name(row, current, sheet))
        if identity["pn_id"]:
            product = session.get(PN, UUID(identity["pn_id"]))
            if product.catalog_active:
                image = session.scalar(
                    select(Image)
                    .where(
                        Image.pn_id == product.id,
                        Image.status == "gallery",
                        Image.is_defect.is_(False),
                    )
                    .order_by(Image.sort_order, Image.created_at, Image.id)
                    .limit(1)
                )
                matched = dict(
                    id=product.id,
                    pn_norm=product.pn_norm,
                    pn_display=product.pn_display,
                    image_url=storage.signed_get(image.oss_key) if image else None,
                    thumbnail_url=storage.signed_get(image.thumb_key)
                    if image and image.thumb_key and image.thumbnail_status == "ready"
                    else None,
                )
        items.append(
            dict(
                id=row.id,
                sheet_name=sheet_name,
                row_number=row.row_number,
                inventory_status=status,
                message=message,
                matched_pn=matched,
                cells=[
                    dict(
                        column=column["column"],
                        coordinate=f"{column['letter']}{row.row_number}",
                        value=current.get(column["column"], {}).get("value"),
                        original_value=raw.get(column["column"], {}).get("value"),
                        overridden=(row.id, column["column"]) in overrides,
                        data_type=current.get(column["column"], {}).get("data_type", "n"),
                        number_format=raw.get(column["column"], {}).get("number_format", "General"),
                        formula=raw.get(column["column"], {}).get("formula"),
                        cached_value=raw.get(column["column"], {}).get("cached_value"),
                    )
                    for column in columns
                ],
            )
        )
    workbook = workbook_view(session, archive)
    if workbook["revision"] != start_revision:
        raise HTTPException(409, "读取期间协作表已变化，请刷新后重试")
    return dict(
        workbook=workbook,
        columns=columns,
        items=items,
        total=session.scalar(select(func.count()).select_from(statement.subquery())),
        page=page,
        page_size=page_size,
    )


def _parsed(row, cells):
    def cell(column):
        source = cells.get(column, {})
        value = source.get("value")
        if isinstance(value, str) and (
            source.get("data_type") == "d" or column == 1 and "T" in value
        ):
            value = datetime.fromisoformat(value)
        return SimpleNamespace(
            value=value,
            data_type=source.get("data_type", "n"),
            number_format=source.get("number_format", "General"),
        )

    number = row.row_number
    try:
        ordered = _text(cell(4), number, "下单 PN", identifier=True)
        received = _text(cell(8), number, "实收 PN", identifier=True)
        grade = _text(cell(6), number, "好/坏")
        if not (received or ordered) or grade not in {"好件", "坏件"}:
            raise HTTPException(
                422, f"第 {number} 行已是有效实物行，不能清空 PN 或填写无效好坏件；尚未修改库存"
            )
        return NormalizedImportRow(
            row_number=number,
            pn=received or ordered,
            ordered_pn=ordered,
            received_pn=received,
            grade={"好件": "good", "坏件": "bad"}[grade],
            sn=_text(cell(7), number, "SN", identifier=True) or None,
            description=_text(cell(5), number, "描述", 20000),
            occurred_at=_occurred_at(cell(1), number),
            source_batch=_text(cell(2), number, "批次名称"),
            source_category=_text(cell(3), number, "类别"),
            physical_pn=received,
        )
    except (ValidationError, InvalidImportFile, ValueError):
        raise HTTPException(
            422, f"第 {number} 行字段格式无效，请核对 PN、好坏件、日期及文本长度"
        ) from None


def _business_snapshot(row):
    return dict(
        id=str(row.id),
        pn_norm=row.pn_norm,
        ordered_pn=row.ordered_pn,
        received_pn=row.received_pn,
        source_sheet=row.source_sheet,
        grade=row.grade,
        sn=row.sn,
        description=row.description,
        occurred_at=row.occurred_at.isoformat() if row.occurred_at else None,
        origin=row.origin,
        sku_id=str(row.sku_id) if row.sku_id else None,
    )


def _same_value(before, after):
    # JSON 的 true/false 与数值 1/0 不同；Python 的 bool 是 int 子类。
    return isinstance(before, bool) == isinstance(after, bool) and before == after


def _plan(session, archive, changes):
    coordinates = [(item.row_id, item.column) for item in changes]
    if len(set(coordinates)) != len(coordinates):
        raise HTTPException(422, "同一次修改不能重复填写一个单元格")
    rows = session.scalars(
        select(WorkbookArchiveRow)
        .where(
            WorkbookArchiveRow.archive_id == archive.id,
            WorkbookArchiveRow.id.in_({item.row_id for item in changes}),
        )
        .order_by(WorkbookArchiveRow.sheet_name, WorkbookArchiveRow.row_number)
    ).all()
    if len(rows) != len({item.row_id for item in changes}):
        raise HTTPException(422, "只能修改当前工作簿中已存在的原始行")
    limits = {
        name: max(_sheet_columns(session, archive, name))
        for name in {row.sheet_name for row in rows}
    }
    if any(
        item.column > limits[next(row.sheet_name for row in rows if row.id == item.row_id)]
        for item in changes
    ):
        raise HTTPException(422, "只能修改原工作表已有列（含无表头列），不能新增任意列")
    before = _overrides(session, [row.id for row in rows])
    after = {**before, **{(item.row_id, item.column): item.value for item in changes}}
    batch = (
        session.get(ImportBatch, archive.batch_id, populate_existing=True)
        if archive.batch_id
        else None
    )
    business = (
        {
            row.row_number: row
            for row in session.scalars(
                select(ImportRow)
                .where(
                    ImportRow.batch_id == archive.batch_id,
                    ImportRow.source_sheet == SHEET_NAME,
                    ImportRow.row_number.in_(
                        [row.row_number for row in rows if row.sheet_name == SHEET_NAME]
                    ),
                )
                .execution_options(populate_existing=True)
            )
        }
        if batch
        else {}
    )
    plan = dict(
        batch_status=batch.status if batch else None,
        changes=[],
        notices=[],
        rows=[],
        targets={},
        stocks={},
        stock_changes=[],
        pn_locks=[],
    )
    locks, deltas, outgoing, touched = set(), Counter(), Counter(), {}
    for row in rows:
        old_cells, new_cells = _cells(row, before), _cells(row, after)
        edits = [
            item
            for item in changes
            if item.row_id == row.id
            and not _same_value(old_cells.get(item.column, {}).get("value"), item.value)
        ]
        if not edits:
            continue
        for item in sorted(edits, key=lambda item: item.column):
            plan["changes"].append(
                dict(
                    row_id=str(row.id),
                    sheet_name=row.sheet_name,
                    row_number=row.row_number,
                    column=item.column,
                    coordinate=f"{get_column_letter(item.column)}{row.row_number}",
                    before=old_cells.get(item.column, {}).get("value"),
                    after=item.value,
                )
            )
        current = business.get(row.row_number) if row.sheet_name == SHEET_NAME else None
        status, notice = _row_status(row, current, batch)
        if status != "inventory":
            plan["notices"].append(notice)
        if status not in {"pending", "inventory"} or not any(item.column <= 8 for item in edits):
            continue
        parsed = _parsed(row, new_cells)
        target = _identity(session, parsed.pn)
        plan["targets"][parsed.pn] = target
        locks.update(target["path"])
        if target["pn_id"]:
            assert_pn_writable(session, session.get(PN, UUID(target["pn_id"])), allow_inactive=True)
        update = dict(
            row_id=str(row.id),
            before=_business_snapshot(current),
            after=parsed.model_dump(mode="json"),
            target=target,
        )
        plan["rows"].append(update)
        if status != "inventory":
            continue
        source = session.get(SKU, current.sku_id, populate_existing=True)
        if source is None or source.grade != current.grade:
            raise HTTPException(409, "有效明细的库存归属异常，请联系管理员核对")
        source_pn = session.get(PN, source.pn_id, populate_existing=True)
        assert_pn_writable(session, source_pn, allow_inactive=True)
        locks.add(str(source.pn_id))
        source_key = (source_pn.pn_norm, source.grade)
        target_key = (target["name"], parsed.grade)
        target_sku = (
            session.scalar(
                select(SKU).where(SKU.pn_id == UUID(target["pn_id"]), SKU.grade == parsed.grade)
            )
            if target["pn_id"]
            else None
        )
        touched[source_key] = source
        touched[target_key] = target_sku
        if source_key != target_key:
            # 覆盖层预览和确认、NocoDB 重放都会重新生成计划。已接管的 PN 禁止跨 SKU 搬账。
            require_unbound(session)
            outgoing[source_key] += 1
            deltas[source_key] -= 1
            deltas[target_key] += 1
    if deltas:
        require_unbound(session, {touched[key].pn_id for key in deltas if touched[key]})
    for (pn, grade), sku in sorted(touched.items()):
        before_qty = sku.qty_on_hand if sku else 0
        if before_qty < outgoing[pn, grade]:
            raise HTTPException(409, "原归属库存不足以修改这些实物行；请先核对盘点记录")
        after_qty = before_qty + deltas[pn, grade]
        if not 0 <= after_qty <= MAX_QUANTITY:
            raise HTTPException(409, "调整后的库存数量超出允许范围")
        key = json.dumps([pn, grade], ensure_ascii=False)
        plan["stocks"][key] = dict(
            id=str(sku.id) if sku else None,
            pn=pn,
            grade=grade,
            revision=sku.stock_revision if sku else None,
            quantity=before_qty,
        )
        if (pn, grade) in deltas:
            plan["stock_changes"].append(
                dict(
                    pn=pn,
                    grade=grade,
                    quantity_before=before_qty,
                    delta=deltas[pn, grade],
                    quantity_after=after_qty,
                )
            )
    moves = sum(outgoing.values())
    if moves:
        plan["notices"].append(f"将为 {moves} 件实物各记录一笔转出和转入；实物总量保持不变。")
    plan["pn_locks"] = sorted(locks)
    plan["notices"] = sorted(set(plan["notices"]))
    if not plan["changes"]:
        raise HTTPException(422, "没有实际变化的单元格")
    return plan


def edit_view(edit, *, history=False):
    result = dict(
        preview_id=edit.id,
        archive_id=edit.archive_id,
        expected_revision=edit.expected_revision,
        status=edit.status,
        applied_revision=edit.applied_revision,
        expires_at=edit.expires_at,
        reason=edit.reason,
        changes=edit.plan["changes"],
        stock_changes=edit.plan["stock_changes"],
        notices=edit.plan["notices"],
    )
    if history:
        result.update(
            actor_id=edit.actor_id, created_at=edit.created_at, applied_at=edit.applied_at
        )
    return result


def preview_edit(session, archive, payload, actor_id, *, commit=True):
    if revision(session, archive.id) != payload.expected_revision:
        raise HTTPException(409, "协作表已被他人修改，请刷新后重新预览")
    plan = _plan(session, archive, payload.changes)
    edit = WorkbookEdit(
        archive_id=archive.id,
        actor_id=actor_id,
        expected_revision=payload.expected_revision,
        reason=payload.reason,
        changes=[item.model_dump(mode="json") for item in payload.changes],
        plan=plan,
        expires_at=now_utc() + timedelta(seconds=PREVIEW_SECONDS),
    )
    session.add(edit)
    session.commit() if commit else session.flush()
    return edit_view(edit)


def confirm_edit(session, edit_id, actor_id, *, commit=True):
    edit = session.get(WorkbookEdit, edit_id)
    if edit is None or edit.actor_id != actor_id:
        raise HTTPException(404, "修改预览不存在或不属于当前账号")
    archive = archive_or_404(session, edit.archive_id)
    # 与整批撤销一致：批次在 PN 之前加锁；明细只能在取得 PN/SKU 锁后重读。
    if archive.batch_id:
        session.scalar(
            select(ImportBatch)
            .where(ImportBatch.id == archive.batch_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    session.execute(
        pg_insert(WorkbookCollaboration)
        .values(archive_id=archive.id, revision=0, updated_at=now_utc())
        .on_conflict_do_nothing()
    )
    state = session.scalar(
        select(WorkbookCollaboration)
        .where(WorkbookCollaboration.archive_id == archive.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    edit = session.get(WorkbookEdit, edit_id, populate_existing=True)
    if edit.status == "applied":
        return edit_view(edit)
    if edit.expires_at <= now_utc():
        raise HTTPException(409, "修改预览已过期，请重新预览确认")
    if state.revision != edit.expected_revision:
        raise HTTPException(409, "协作表已被修改，请刷新后重新预览")
    changes = [CellChange.model_validate(item) for item in edit.changes]
    plan = _plan(session, archive, changes)
    if plan != edit.plan:
        raise HTTPException(409, "库存、批次或 PN 归属已变化，请重新预览确认")
    ids = [UUID(value) for value in plan["pn_locks"]]
    affected = session.scalars(
        select(PN)
        .where(PN.id.in_(ids))
        .order_by(PN.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    sku_ids = [UUID(item["id"]) for item in plan["stocks"].values() if item["id"]]
    session.scalars(
        select(SKU)
        .where(SKU.id.in_(sku_ids))
        .order_by(SKU.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if _plan(session, archive, changes) != plan:
        raise HTTPException(409, "库存或合并关系在等待期间变化，请重新预览确认")
    # 新 PN 仅在确认后创建；唯一索引冲突采用不写入，必须重新预览新出现的商品。
    targets = {}
    for name, identity in (
        sorted(plan["targets"].items()) if plan["batch_status"] == "applied" else []
    ):
        if identity["pn_id"]:
            targets[name] = session.get(PN, UUID(identity["pn_id"]))
        else:
            new_id = session.scalar(
                pg_insert(PN)
                .values(pn_norm=name, pn_display=name, created_by=actor_id)
                .on_conflict_do_nothing(index_elements=[PN.pn_norm])
                .returning(PN.id)
            )
            if new_id is None:
                raise HTTPException(409, "目标 PN 刚被创建，请重新预览确认")
            product = session.get(PN, new_id)
            targets[name] = product
            affected.append(product)
    for product in set(targets.values()):
        assert_pn_writable(session, product, allow_inactive=True)
        product.catalog_active = True
        session.execute(
            pg_insert(SKU)
            .values([dict(pn_id=product.id, grade=grade) for grade in ("bad", "good")])
            .on_conflict_do_nothing(index_elements=[SKU.pn_id, SKU.grade])
        )
    by_key = {
        (sku.pn_id, sku.grade): sku
        for sku in session.scalars(
            select(SKU)
            .where(SKU.pn_id.in_({product.id for product in affected}))
            .execution_options(populate_existing=True)
        )
    }
    transfers, updated_rows = [], []
    for item in plan["rows"]:
        row = session.get(ImportRow, UUID(item["before"]["id"]), populate_existing=True)
        parsed = NormalizedImportRow.model_validate(item["after"])
        if plan["batch_status"] == "applied":
            target = by_key[targets[parsed.pn].id, parsed.grade]
            if row.sku_id != target.id:
                transfers.append((row, session.get(SKU, row.sku_id), target))
            row.sku_id = target.id
        row.pn_norm, row.ordered_pn, row.received_pn = (
            parsed.pn,
            parsed.ordered_pn,
            parsed.received_pn,
        )
        row.grade, row.sn, row.description = parsed.grade, parsed.sn, parsed.description
        row.occurred_at = parsed.occurred_at
        row.origin = {
            **row.origin,
            "source_batch": parsed.source_batch,
            "source_category": parsed.source_category,
            "physical_pn": parsed.received_pn,
        }
        updated_rows.append(row)
    # 先转出再转入，跨向交换不会产生中间溢出；预览已检查完整批次可用库存。
    if transfers:
        changed_ids = {sku.pn_id for _, source, target in transfers for sku in (source, target)}
        with post_unbound(session, changed_ids):
            for direction, sign in (("out", -1), ("in", 1)):
                for row, source, target in transfers:
                    sku = source if direction == "out" else target
                    _change(sku, sign)
                    session.add(
                        StockTxn(
                            sku_id=sku.id,
                            kind=f"reassign_{direction}",
                            qty=sign,
                            balance_after=sku.qty_on_hand,
                            sn=row.sn,
                            batch_id=archive.batch_id,
                            row_number=row.row_number,
                            operator_id=actor_id,
                            reason=edit.reason,
                            external_reference=f"workbook:{edit.id}:{row.id}:{direction}",
                            origin={
                                "edit_id": str(edit.id),
                                "sheet": row.source_sheet,
                                "ordered_pn": row.ordered_pn,
                                "received_pn": row.received_pn,
                            },
                        )
                    )
    for item in plan["changes"]:
        session.execute(
            pg_insert(WorkbookCellOverride)
            .values(
                row_id=UUID(item["row_id"]),
                column_number=item["column"],
                value=item["after"],
                edit_id=edit.id,
            )
            .on_conflict_do_update(
                index_elements=[WorkbookCellOverride.row_id, WorkbookCellOverride.column_number],
                set_={"value": item["after"], "edit_id": edit.id},
            )
        )
    session.flush()
    if updated_rows:
        batch = session.get(ImportBatch, archive.batch_id)
        rows = session.scalars(select(ImportRow).where(ImportRow.batch_id == batch.id)).all()
        names = {row.pn_norm for row in rows}
        known = session.scalars(select(PN).where(PN.pn_norm.in_(names))).all()
        canonical = {
            pn.pn_norm: resolve_pn(session, pn.id).pn_norm if pn.merged_into_id else pn.pn_norm
            for pn in known
        }
        if batch.original_summary is None:
            batch.original_summary = batch.summary
        batch.summary = build_import_summary(rows, canonical)
        refresh_import_catalog(
            session, [product for product in affected if product.merged_into_id is None]
        )
    state.revision += 1
    state.updated_by, state.updated_at = actor_id, now_utc()
    edit.status, edit.applied_revision, edit.applied_at = "applied", state.revision, now_utc()
    session.add(
        AuditLog(
            actor_id=actor_id,
            action="workbook.edit",
            entity="workbook",
            entity_id=archive.id,
            detail={
                "edit_id": str(edit.id),
                "revision": state.revision,
                "reason": edit.reason,
                "changes": plan["changes"],
                "stock_changes": plan["stock_changes"],
            },
        )
    )
    session.commit() if commit else session.flush()
    return edit_view(edit)
