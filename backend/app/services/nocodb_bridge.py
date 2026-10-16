"""原生表格自动同步：先核心事务，后可重建投影；不跨库假装原子提交。"""

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid5

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from app.collaboration_models import WorkbookCollaboration
from app.collaboration_schemas import CellChange, EditPreviewInput
from app.inventory_models import ImportBatch, ImportRow, WorkbookArchive, WorkbookArchiveRow
from app.models import PN, SKU, Image, StockTxn, User
from app.nocodb_bridge_models import (
    NocoProjectionDeadLetter,
    NocoProjectionDirty,
    NocoRowState,
    NocoSheet,
)
from app.services import collaboration
from app.services.import_adapter import InvalidImportFile
from app.services.nocodb_projection import SCHEMA, initialize, tables
from app.services.project_ledger import _text

PROJECTION_LOCK = 714260017
PROJECTION_FAILURE_LIMIT = 3
logger = logging.getLogger(__name__)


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


def _stock_projectable_ids(session, identities):
    """有库存/流水、入库台账、图片、下单编号或人工资料的 PN 才进库存投影。

    与目录导入的纯目录壳判定同口径（catalog_import._is_pure_shell 的镜像，
    但不按创建者区分）：零库存且无任何业务引用的 PN 不生成 pn_stock 行，
    避免 3 万级整目录导入把投影库与 NocoDB 库存表灌满空壳。被排除的 PN
    若日后入库/传图/盘点，sku/image 触发器会再发事件，届时自然进入投影。
    """
    if not identities:
        return set()
    qualified = {
        pn_id
        for pn_id, ordered, manual in session.execute(
            select(PN.id, PN.ordered_pns, PN.manual_catalog).where(PN.id.in_(identities))
        )
        if ordered or manual
    }
    qualified.update(
        session.scalars(
            select(SKU.pn_id).distinct().where(SKU.pn_id.in_(identities), SKU.qty_on_hand > 0)
        )
    )
    qualified.update(
        session.scalars(
            select(SKU.pn_id)
            .distinct()
            .join(StockTxn, StockTxn.sku_id == SKU.id)
            .where(SKU.pn_id.in_(identities))
        )
    )
    qualified.update(
        session.scalars(
            select(SKU.pn_id)
            .distinct()
            .join(ImportRow, ImportRow.sku_id == SKU.id)
            .where(SKU.pn_id.in_(identities))
        )
    )
    qualified.update(
        session.scalars(select(Image.pn_id).distinct().where(Image.pn_id.in_(identities)))
    )
    return qualified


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
    existing = set(stocks)
    gated = existing - _stock_projectable_ids(session, existing)
    for pn_id in gated:
        # 门槛外 PN 不生成/不更新 pn_stock 行；从未投影过的壳在投影库里没有
        # 行，删除分支自然不命中。升级前旧代码投影过的遗留行随删除分支清零
        # 停用，避免改名/下架后永久残留过期的 synced 行。
        del stocks[pn_id]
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
    deleted = (set(identities) - existing) | gated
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


def republish_projection(sessions, actor_id, *, batch_size=250):
    """显式重新入队当前目录和已登记原行；按键分批提交，不创建任何档案映射。

    中途失败可重复执行：事件只是重建投影的提示，不生成库存流水；旧死信审计保留。
    分页期间新增/删除实体仍由事务触发器捕获，不依赖本轮扫描充当变化水位。
    """
    batch_size = max(1, min(batch_size, 1000))
    counts = {"pn": 0, "row": 0, "dead_letter": 0}
    with sessions.begin() as session:
        _actor(session, actor_id)
        # 固定本次重放的事件ID上界，避免常驻worker的新失败令显式命令无限追赶。
        last_failed = session.scalar(select(func.max(NocoProjectionDeadLetter.event_id)))
    for kind, identity in (("pn", PN.id), ("row", NocoRowState.row_id)):
        after = None
        while True:
            with sessions.begin() as session:
                _actor(session, actor_id)
                query = select(identity).order_by(identity).limit(batch_size)
                if after is not None:
                    query = query.where(identity > after)
                identities = session.scalars(query).all()
                if not identities:
                    break
                session.execute(
                    NocoProjectionDirty.__table__.insert(),
                    [{"kind": kind, "entity_id": value} for value in identities],
                )
            counts[kind] += len(identities)
            after = identities[-1]
    # 死信可能指向已删除实体，单扫当前目录无法修正其残留投影；重入队但保留审计。
    after = None
    while last_failed is not None:
        with sessions.begin() as session:
            _actor(session, actor_id)
            query = (
                select(
                    NocoProjectionDeadLetter.event_id,
                    NocoProjectionDeadLetter.kind,
                    NocoProjectionDeadLetter.entity_id,
                )
                .where(NocoProjectionDeadLetter.event_id <= last_failed)
                .order_by(NocoProjectionDeadLetter.event_id)
                .limit(batch_size)
            )
            if after is not None:
                query = query.where(NocoProjectionDeadLetter.event_id > after)
            failed = session.execute(query).all()
            if not failed:
                break
            session.execute(
                NocoProjectionDirty.__table__.insert(),
                [{"kind": kind, "entity_id": entity_id} for _, kind, entity_id in failed],
            )
        counts["dead_letter"] += len(failed)
        after = failed[-1].event_id
    return counts


def _project_dirty(session, connection, mappings, item, *, schema, shop_origin):
    pn_ids = {item.entity_id} if item.kind == "pn" else set()
    row_ids = {item.entity_id} if item.kind == "row" else set()
    origin = shop_origin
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
            connection.execute(query.execution_options(yield_per=250)).mappings().partitions(250)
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


def _compact_projection_queue(sessions, batch_size):
    """压缩先独立提交，投影断线或ACK失败不会撤销已经完成的有界压缩。"""
    with sessions.begin() as session:
        if not session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK + 1}
        ):
            return 0
        # 业务事务继续无争用地append；仅消费者删除单语句快照内已被较新事件代表的ID。
        # 每轮删除有界，即使尚无映射，也逐轮压缩至每(kind,entity_id)一条，不丢首轮种子。
        return len(
            session.execute(
                text("""DELETE FROM nocodb_projection_dirty WHERE id IN (
                  SELECT older.id FROM nocodb_projection_dirty older WHERE EXISTS (
                    SELECT 1 FROM nocodb_projection_dirty newer
                    WHERE newer.kind=older.kind AND newer.entity_id=older.entity_id
                      AND newer.id>older.id
                  ) ORDER BY older.id LIMIT :batch_size
                ) RETURNING id"""),
                {"batch_size": batch_size},
            ).all()
        )


def projection_status(sessions):
    """只返回运维计数与滞后，不输出PN、人员、原格、SQL或连接信息。"""
    with sessions() as session:
        pending, oldest = session.execute(
            select(func.count(), func.min(NocoProjectionDirty.updated_at))
        ).one()
        dead = session.scalar(select(func.count()).select_from(NocoProjectionDeadLetter))
    return {
        "pending_count": pending,
        "oldest_pending_seconds": max(0, int((now() - oldest).total_seconds())) if oldest else 0,
        "dead_letter_count": dead,
    }


def _event_error_category(error):
    if isinstance(error, DBAPIError):
        code = getattr(error.orig, "sqlstate", None)
        # 连接/事务/权限/结构故障可能影响整个队列，不能消耗每个事件的预算。
        # 数据约束、行锁及单语句超时可由savepoint恢复，其余SQL故障保留队列。
        if (
            error.connection_invalidated
            or not code
            or (code[:2] not in {"22", "23"} and code not in {"55P03", "57014"})
        ):
            return None
        return "sqlstate_" + code
    return type(error).__name__[:64]


def refresh_projection(
    sessions, engine, *, schema=SCHEMA, shop_origin="", batch_size=250, after_projection_commit=None
):
    """消费有界dirty批次；压缩独立提交，投影先提交，再确认成功/死信事件ID。

    核心事务锁只串行化消费者；业务事务只追加事件，不争用dirty实体锁。崩溃或并发新事件
    保留队列重放。只写保护列，不碰原字段、草稿版本或已接受原格基线。每事件失败三次后
    保留死信审计，失败未达上限的事件不ACK；连接等全局故障不消耗事件失败预算。
    """
    if not 1 <= batch_size <= 500:
        raise ValueError("投影批次必须为1至500")
    compacted = _compact_projection_queue(sessions, batch_size)
    with sessions.begin() as session:
        if not session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK + 1}
        ):
            return compacted
        mappings = _mappings(session)
        if not mappings:
            return compacted
        dirty = session.scalars(
            select(NocoProjectionDirty).order_by(NocoProjectionDirty.id).limit(batch_size)
        ).all()
        if not dirty:
            return compacted
        origin = shop_origin.rstrip("/")
        acknowledged = []
        with engine.begin() as connection:
            # 与原生编辑同步共用投影锁，避免覆盖刚完成的关联。
            if not connection.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PROJECTION_LOCK}
            ):
                return compacted
            for item in dirty:
                try:
                    # 核心读取与独立投影均以实体隔离；一个确定性坏事件不撤销其他实体。
                    with session.begin_nested(), connection.begin_nested():
                        _project_dirty(
                            session, connection, mappings, item, schema=schema, shop_origin=origin
                        )
                except Exception as error:
                    category = _event_error_category(error)
                    if category is None:
                        raise
                    item.failure_count += 1
                    item.last_error_code = category
                    item.last_failed_at = now()
                    if item.failure_count < PROJECTION_FAILURE_LIMIT:
                        logger.warning(
                            "投影事件暂缓：kind=%s entity_id=%s category=%s failure_count=%s",
                            item.kind,
                            item.entity_id,
                            category,
                            item.failure_count,
                        )
                        continue
                    session.add(
                        NocoProjectionDeadLetter(
                            event_id=item.id,
                            kind=item.kind,
                            entity_id=item.entity_id,
                            error_code=category,
                            failure_count=item.failure_count,
                        )
                    )
                    logger.warning(
                        "投影事件已转入死信：kind=%s entity_id=%s category=%s",
                        item.kind,
                        item.entity_id,
                        category,
                    )
                acknowledged.append(item.id)
        if after_projection_commit:
            after_projection_commit()
        session.execute(
            NocoProjectionDirty.__table__.delete().where(NocoProjectionDirty.id.in_(acknowledged))
        )
        return compacted + len(dirty)
