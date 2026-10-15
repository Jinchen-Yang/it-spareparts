"""原生表格自动同步：先核心事务，后可重建投影；不跨库假装原子提交。"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid5

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, case, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.collaboration_models import WorkbookCollaboration
from app.collaboration_schemas import CellChange, EditPreviewInput
from app.inventory_models import ImportBatch, ImportRow, WorkbookArchive, WorkbookArchiveRow
from app.models import PN, SKU, Image, User
from app.nocodb_bridge_models import NocoProjectionDirty, NocoRowState, NocoSheet
from app.services import collaboration
from app.services.import_adapter import InvalidImportFile
from app.services.nocodb_projection import SCHEMA, initialize, tables
from app.services.project_ledger import _text

PROJECTION_LOCK = 714260017


def now():
    return datetime.now(UTC)


def digest(values):
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _same(left, right):
    return type(left) is type(right) and left == right


def _actor(session, actor_id):
    actor = session.get(User, actor_id, populate_existing=True)
    if actor is None or not actor.active or actor.role != "admin":
        raise HTTPException(403, "自动同步服务账号无效或已停用")


def _row_values(session, row, columns):
    cells = collaboration._cells(row, collaboration._overrides(session, [row.id]))
    return {f"c{item['column']:02}": cells.get(item["column"], {}).get("value") for item in columns}


def _render(row, columns, cells):
    originals = {item["column"]: item for item in row.cells}
    result = {}
    for column in columns:
        number, name = column["column"], f"c{column['column']:02}"
        value = cells[name]
        if value is None:
            result[name] = None
        elif isinstance(value, str):
            result[name] = value
        elif row.sheet_name == "备件明细" and number in (4, 8):
            original = originals.get(number, {})
            try:
                result[name] = _text(
                    SimpleNamespace(
                        value=value,
                        data_type=original.get("data_type", "n"),
                        number_format=original.get("number_format", "General"),
                    ),
                    row.row_number,
                    "PN",
                    identifier=True,
                )
            except InvalidImportFile:
                # 原跳过行也必须可读可改；不在投影初始化时把无效编号偷偷改有效。
                result[name] = str(value)
        else:
            result[name] = (
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list, bool))
                else str(value)
            )
    return result


def _mappings(session):
    return session.scalars(select(NocoSheet).order_by(NocoSheet.id)).all()


def bootstrap(sessions, engine, archive_id, actor_id, *, schema=SCHEMA):
    """显式初始化；重复调用只补缺失记录，绝不覆盖员工草稿。返回 NoCo 元数据所需映射。"""
    with sessions.begin() as session:
        _actor(session, actor_id)
        archive = collaboration.archive_or_404(session, archive_id)
        session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": archive.id.int % (2**63 - 1)}
        )
        mappings = []
        for sheet_info in archive.sheets:
            sheet_name = sheet_info["name"]
            mapping = session.scalar(
                select(NocoSheet).where(
                    NocoSheet.archive_id == archive.id, NocoSheet.sheet_name == sheet_name
                )
            )
            rows = session.scalars(
                select(WorkbookArchiveRow)
                .where(
                    WorkbookArchiveRow.archive_id == archive.id,
                    WorkbookArchiveRow.sheet_name == sheet_name,
                )
                .order_by(WorkbookArchiveRow.row_number)
            ).all()
            if not rows:
                continue
            if mapping is None:
                identity = uuid5(archive.id, sheet_name)
                headers = {
                    item["column"]: str(item["value"]) for item in sheet_info.get("headers", [])
                }
                columns = [
                    dict(column=i, field=f"c{i:02}", label=headers.get(i) or f"无表头第{i}列")
                    for i in collaboration._sheet_columns(session, archive, sheet_name)
                ]
                mapping = NocoSheet(
                    id=identity,
                    archive_id=archive.id,
                    sheet_name=sheet_name,
                    table_name=f"sheet_{identity.hex}",
                    columns=columns,
                    created_at=now(),
                )
                session.add(mapping)
                session.flush()
            # 独立库先建空结构/种子；若核心事务失败，bootstrap重试按固定 row UUID恢复。
            with engine.begin() as connection:
                target = initialize(connection, mapping.table_name, mapping.columns, schema=schema)
                states = {
                    state.row_id: state
                    for state in session.scalars(
                        select(NocoRowState).where(NocoRowState.sheet_id == mapping.id)
                    )
                }
                overrides = collaboration._overrides(session, [row.id for row in rows])
                overrides_by_row = {}
                for key, value in overrides.items():
                    overrides_by_row.setdefault(key[0], {})[key] = value
                seeds = []
                for row in rows:
                    state = states.get(row.id)
                    cells = collaboration._cells(row, overrides_by_row.get(row.id, {}))
                    values = {
                        item["field"]: cells.get(item["column"], {}).get("value")
                        for item in mapping.columns
                    }
                    rendered = _render(row, mapping.columns, values)
                    if state is None:
                        state = NocoRowState(
                            row_id=row.id,
                            sheet_id=mapping.id,
                            accepted_cells=values,
                            accepted_text=rendered,
                            accepted_hash=digest(rendered),
                            applied_revision=0,
                            updated_at=now(),
                        )
                        session.add(state)
                    seeds.append(
                        dict(
                            row_id=row.id,
                            processed_version=0,
                            sync_status="synced",
                            source_row_number=row.row_number,
                            **state.accepted_text,
                        )
                    )
                for offset in range(0, len(seeds), 500):
                    connection.execute(
                        insert(target).on_conflict_do_nothing(), seeds[offset : offset + 500]
                    )
            mappings.append(
                dict(
                    id=str(mapping.id),
                    table_name=mapping.table_name,
                    sheet_name=sheet_name,
                    columns=mapping.columns,
                    rows=len(rows),
                )
            )
    refresh_projection(sessions, engine, schema=schema)
    return mappings


def _membership(session, row):
    archive = session.get(WorkbookArchive, row.archive_id)
    batch = session.get(ImportBatch, archive.batch_id) if archive.batch_id else None
    business = (
        session.scalar(
            select(ImportRow).where(
                ImportRow.batch_id == archive.batch_id,
                ImportRow.source_sheet == row.sheet_name,
                ImportRow.row_number == row.row_number,
            )
        )
        if batch
        else None
    )
    if business is None:
        return None, 0, 0, "此行未入库，仅同步原表字段；如需入库请另走导入。"
    if batch.status != "applied" or business.sku_id is None:
        return None, 0, 0, "批次未入库或已撤销，不计入库存。"
    sku = session.get(SKU, business.sku_id, populate_existing=True)
    return sku.pn_id, int(sku.grade == "good"), int(sku.grade == "bad"), None


def _stock_values(session, pn_id):
    pn = session.get(PN, pn_id)
    quantities = {
        sku.grade: sku.qty_on_hand for sku in session.scalars(select(SKU).where(SKU.pn_id == pn_id))
    }
    return dict(
        pn_id=pn_id,
        pn=pn.pn_display or pn.pn_norm,
        shop_good_qty=quantities.get("good", 0),
        shop_bad_qty=quantities.get("bad", 0),
        updated_at=now(),
    )


def _upsert_stock(connection, stock, values):
    connection.execute(
        insert(stock)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[stock.c.pn_id],
            set_={key: value for key, value in values.items() if key != "pn_id"},
        )
    )


def sync_one(
    sessions, engine, actor_id, *, schema=SCHEMA, after_core_commit=None, settle_seconds=0
):
    """最多处理一原行。投影行锁期间核心事务完成，崩溃后以已应用快照幂等恢复。"""
    with sessions() as session:
        _actor(session, actor_id)
        mappings = _mappings(session)
    for mapping in mappings:
        _, stock, target = tables(mapping.table_name, mapping.columns, schema=schema)
        with engine.begin() as connection:
            if not connection.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK}
            ):
                return False
            draft = (
                connection.execute(
                    select(target)
                    .where(
                        target.c.draft_version != target.c.processed_version,
                        target.c.draft_updated_at <= now() - timedelta(seconds=settle_seconds),
                    )
                    .order_by(target.c.draft_updated_at, target.c.row_id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .first()
            )
            if draft is None:
                continue
            values = {item["field"]: draft[item["field"]] for item in mapping.columns}
            try:
                with sessions.begin() as session:
                    _actor(session, actor_id)
                    state = session.get(NocoRowState, draft["row_id"])
                    if state is None or state.sheet_id != mapping.id:
                        raise HTTPException(409, "原行受信映射缺失，未同步库存")
                    row = session.get(WorkbookArchiveRow, state.row_id)
                    archive = session.get(WorkbookArchive, mapping.archive_id)
                    # 与confirm/revert同顺序，在CAS原格前锁批次及协作revision。
                    # 否则CAS读取后、preview读revision前的外部提交可能被无意覆盖。
                    if archive.batch_id:
                        session.scalar(
                            select(ImportBatch)
                            .where(ImportBatch.id == archive.batch_id)
                            .with_for_update()
                        )
                    session.execute(
                        insert(WorkbookCollaboration)
                        .values(archive_id=archive.id, revision=0, updated_at=now())
                        .on_conflict_do_nothing()
                    )
                    session.scalar(
                        select(WorkbookCollaboration)
                        .where(WorkbookCollaboration.archive_id == archive.id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                    current = _row_values(session, row, mapping.columns)
                    changes = []
                    for item in mapping.columns:
                        name = item["field"]
                        if values[name] == state.accepted_text[name]:
                            continue
                        if not _same(current[name], state.accepted_cells[name]):
                            raise HTTPException(409, "原行已通过其他途径修改，请核对冲突后重试")
                        changes.append(
                            CellChange(row_id=row.id, column=item["column"], value=values[name])
                        )
                    if changes:
                        preview = collaboration.preview_edit(
                            session,
                            archive,
                            EditPreviewInput(
                                expected_revision=collaboration.revision(session, archive.id),
                                reason="NocoDB 自动同步：受限原始字段编辑",
                                changes=changes,
                            ),
                            actor_id,
                            commit=False,
                        )
                        result = collaboration.confirm_edit(
                            session, preview["preview_id"], actor_id, commit=False
                        )
                        state.last_edit_id = preview["preview_id"]
                        state.applied_revision = result["applied_revision"]
                        latest = _row_values(session, row, mapping.columns)
                        # 未被本次明确编辑的列保留旧基准；其他入口修改不能悄悄被认领。
                        accepted = dict(state.accepted_cells)
                        for change in changes:
                            name = f"c{change.column:02}"
                            accepted[name] = latest[name]
                        state.accepted_cells = accepted
                        state.accepted_text = values
                        state.accepted_hash = digest(values)
                        state.updated_at = now()
                    pn_id, good, bad, notice = _membership(session, row)
                    stock_values = [
                        _stock_values(session, identity)
                        for identity in sorted(
                            {value for value in (pn_id, draft["synced_pn_id"]) if value}, key=str
                        )
                    ]
                # 仅测试故障注入：核心已提交、投影尚未提交；不对生产暴露API。
                if after_core_commit:
                    after_core_commit()
                for stock_value in stock_values:
                    _upsert_stock(connection, stock, stock_value)
                connection.execute(
                    update(target)
                    .where(target.c.row_id == draft["row_id"])
                    .values(
                        processed_version=draft["draft_version"],
                        synced_pn_id=pn_id,
                        good_unit=good,
                        bad_unit=bad,
                        sync_status="synced" if pn_id else "not_in_inventory",
                        sync_error=notice,
                        synced_at=now(),
                    )
                )
                _recount(
                    connection,
                    mappings,
                    schema=schema,
                    pn_ids=[value["pn_id"] for value in stock_values],
                )
            except (HTTPException, ValidationError) as error:
                # 原有效行校验失败仍保留上次成功的PN关联/单位数，绝不变成无货。
                message = (
                    error.detail
                    if isinstance(error, HTTPException) and isinstance(error.detail, str)
                    else "原字段值无效，请修正后重试"
                )
                connection.execute(
                    update(target)
                    .where(target.c.row_id == draft["row_id"])
                    .values(
                        processed_version=draft["draft_version"],
                        sync_status="error",
                        sync_error=f"{message}；库存仍按最后成功同步值。",
                    )
                )
            return True
    return False


def _recount(connection, mappings, *, schema=SCHEMA, pn_ids=None):
    tables(schema=schema)
    if pn_ids is not None and not pn_ids:
        return
    selected = " WHERE synced_pn_id=ANY(:pn_ids)" if pn_ids is not None else ""
    selects = []
    for mapping in mappings:
        _, _, target = tables(mapping.table_name, mapping.columns, schema=schema)
        selects.append(
            f'SELECT synced_pn_id, good_unit, bad_unit FROM "{schema}"."{target.name}"{selected}'
        )
    if not selects:
        return
    union = " UNION ALL ".join(selects)
    # 所有 sheet 的已同步单位在同一投影事务内聚合；不逐 PN 往返数据库。
    connection.execute(
        text(f'''WITH units AS ({union}), totals AS (
      SELECT synced_pn_id, sum(good_unit)::int AS good, sum(bad_unit)::int AS bad
      FROM units WHERE synced_pn_id IS NOT NULL GROUP BY synced_pn_id
    ), balances AS (
      SELECT p.pn_id, coalesce(t.good,0) AS good, coalesce(t.bad,0) AS bad
      FROM "{schema}".pn_stock p LEFT JOIN totals t ON t.synced_pn_id=p.pn_id
      {"WHERE p.pn_id=ANY(:pn_ids)" if pn_ids is not None else ""}
    ) UPDATE "{schema}".pn_stock p SET good_units=b.good, bad_units=b.bad,
      adjustment_good_qty=p.shop_good_qty-b.good,
      adjustment_bad_qty=p.shop_bad_qty-b.bad, updated_at=now()
      FROM balances b WHERE p.pn_id=b.pn_id'''),
        {"pn_ids": list(pn_ids)} if pn_ids is not None else {},
    )


def _project_stocks(session, connection, identities, *, schema, shop_origin):
    """只读取本批受影响PN与图库元数据；不读取原工作簿或图片字节。"""
    if not identities:
        return
    stocks = {}
    for pn_id, display, normalized, merged_into, active, grade, qty in session.execute(
        select(
            PN.id,
            PN.pn_display,
            PN.pn_norm,
            PN.merged_into_id,
            PN.catalog_active,
            SKU.grade,
            SKU.qty_on_hand,
        )
        .outerjoin(SKU, SKU.pn_id == PN.id)
        .where(PN.id.in_(identities))
    ):
        values = stocks.setdefault(
            pn_id,
            dict(
                pn_id=pn_id,
                pn=display or normalized,
                shop_good_qty=0,
                shop_bad_qty=0,
                sync_status="synced" if active and merged_into is None else "inactive",
                attachments=[],
                original_url=f"{shop_origin}/pn/{pn_id}",
                updated_at=now(),
            ),
        )
        if grade:
            values[f"shop_{grade}_qty"] = qty
    for image in session.scalars(
        select(Image)
        .where(
            Image.pn_id.in_(identities),
            Image.status == "gallery",
            Image.deleted_at.is_(None),
        )
        .order_by(Image.pn_id, Image.sort_order, Image.created_at, Image.id)
        .execution_options(yield_per=250)
    ):
        values = stocks.get(image.pn_id)
        if values is not None and values["sync_status"] != "inactive":
            values["attachments"].append(
                dict(
                    url=f"{shop_origin}/api/nocodb/images/{image.id}",
                    title=("瑕疵图 · " if image.is_defect else "") + image.filename,
                    mimetype="image/webp"
                    if image.thumb_key and image.thumbnail_status == "ready"
                    else image.content_type,
                )
            )
    _, stock, _ = tables(schema=schema)
    for values in stocks.values():
        _upsert_stock(connection, stock, values)
    deleted = set(identities) - stocks.keys()
    if deleted:
        connection.execute(
            update(stock)
            .where(stock.c.pn_id.in_(deleted))
            .values(
                shop_good_qty=0,
                shop_bad_qty=0,
                sync_status="inactive",
                attachments=[],
                updated_at=now(),
            )
        )


def _memberships(session, row_ids):
    return {
        row_id: (pn_id, int(grade == "good"), int(grade == "bad"))
        for row_id, pn_id, grade in session.execute(
            select(WorkbookArchiveRow.id, SKU.pn_id, SKU.grade)
            .join(WorkbookArchive, WorkbookArchive.id == WorkbookArchiveRow.archive_id)
            .join(ImportBatch, ImportBatch.id == WorkbookArchive.batch_id)
            .join(
                ImportRow,
                and_(
                    ImportRow.batch_id == ImportBatch.id,
                    ImportRow.source_sheet == WorkbookArchiveRow.sheet_name,
                    ImportRow.row_number == WorkbookArchiveRow.row_number,
                ),
            )
            .join(SKU, SKU.id == ImportRow.sku_id)
            .where(WorkbookArchiveRow.id.in_(row_ids), ImportBatch.status == "applied")
        )
    }


def refresh_projection(
    sessions, engine, *, schema=SCHEMA, shop_origin="", batch_size=250, after_projection_commit=None
):
    """消费一个有界dirty批次；投影先提交，再确认本批准确事件ID。

    核心事务锁只串行化消费者；业务事务只追加事件，不争用dirty实体锁。崩溃或并发新事件
    保留队列重放。只写保护列，不碰原字段、草稿版本或已接受原格基线。
    """
    if not 1 <= batch_size <= 500:
        raise ValueError("投影批次必须为1至500")
    with sessions.begin() as session:
        if not session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK + 1}
        ):
            return 0
        mappings = _mappings(session)
        if not mappings:
            return 0
        dirty = session.scalars(
            select(NocoProjectionDirty).order_by(NocoProjectionDirty.id).limit(batch_size)
        ).all()
        if not dirty:
            return 0
        pn_ids = {item.entity_id for item in dirty if item.kind == "pn"}
        row_ids = {item.entity_id for item in dirty if item.kind == "row"}
        origin = shop_origin.rstrip("/")
        with engine.begin() as connection:
            # 与原生编辑同步共用投影锁，避免覆盖刚完成的关联。
            if not connection.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK}
            ):
                return 0
            _project_stocks(session, connection, pn_ids, schema=schema, shop_origin=origin)
            for mapping in mappings:
                _, _, target = tables(mapping.table_name, mapping.columns, schema=schema)
                query = select(
                    target.c.row_id,
                    target.c.synced_pn_id,
                    target.c.good_unit,
                    target.c.bad_unit,
                    target.c.sync_status,
                ).where(or_(target.c.row_id.in_(row_ids), target.c.synced_pn_id.in_(pn_ids)))
                for chunk in (
                    connection.execute(query.execution_options(yield_per=250))
                    .mappings()
                    .partitions(250)
                ):
                    desired_by_row = _memberships(session, [row["row_id"] for row in chunk])
                    identities = {
                        value
                        for row in chunk
                        for value in (
                            row["synced_pn_id"],
                            desired_by_row.get(row["row_id"], (None, 0, 0))[0],
                        )
                        if value
                    }
                    # 新PN必须先存在，才能切换原行外键；旧组保留供重新计数。
                    _project_stocks(
                        session,
                        connection,
                        identities - pn_ids,
                        schema=schema,
                        shop_origin=origin,
                    )
                    for row in chunk:
                        desired = desired_by_row.get(row["row_id"], (None, 0, 0))
                        if desired == (row["synced_pn_id"], row["good_unit"], row["bad_unit"]):
                            continue
                        patch = dict(
                            synced_pn_id=desired[0],
                            good_unit=desired[1],
                            bad_unit=desired[2],
                            synced_at=now(),
                        )
                        # 原生用户可能在SELECT之后编辑原格。按UPDATE锁后当前状态判断，
                        # 不用旧快照把并发产生的pending/error覆盖成已同步。
                        settled = target.c.sync_status.in_({"synced", "not_in_inventory"})
                        patch.update(
                            sync_status=case(
                                (settled, "synced" if desired[0] else "not_in_inventory"),
                                else_=target.c.sync_status,
                            ),
                            sync_error=case(
                                (
                                    settled,
                                    None if desired[0] else "此行未入库或批次已撤销，不计入库存。",
                                ),
                                else_=target.c.sync_error,
                            ),
                        )
                        connection.execute(
                            update(target).where(target.c.row_id == row["row_id"]).values(**patch)
                        )
                    # 同一旧PN可能拆到大量新PN，每个分块即重计数，避免累计全目录ID。
                    _recount(connection, mappings, schema=schema, pn_ids=identities)
            _recount(connection, mappings, schema=schema, pn_ids=pn_ids)
        if after_projection_commit:
            after_projection_commit()
        session.execute(
            NocoProjectionDirty.__table__.delete().where(
                NocoProjectionDirty.id.in_([item.id for item in dirty])
            )
        )
        return len(dirty)
