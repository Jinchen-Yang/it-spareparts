"""PN 列表、详情、人工建档及新 PN 同事务补全入队。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.agents.jobs import record_manual_fields
from app.auth import AuthDep, SessionDep
from app.models import PN, SKU, CatalogPartLink, ImportBatch, ImportRow, StockTxn, now_utc
from app.schemas import FillStatus, PnCreate, PnDetail, PnPage, PnSuggestions, PnUpdate
from app.services.alias_guard import assert_pn_writable, resolve_pn
from app.services.catalog import (
    CATALOG_FIELDS,
    catalog_sources,
    forget_manual_catalog_fields,
    record_manual_catalog_fields,
    refresh_catalog,
)
from app.services.catalog_search import active_catalog, matched_orders, query_parts
from app.services.gallery import StorageDep
from app.services.itsp_catalog import SHOP_FIELD_TO_ITSP, itsp_spec_key
from app.services.itsp_pn_master import (
    PnMasterConflict,
    PnMasterUnavailable,
    applied_field_keys,
    apply_write_to_snapshot,
    build_pn_master_client,
    build_write_payload,
)
from app.services.pn import normalize_pn
from app.services.product_views import (
    search_rows_statement,
    serialize_pn,
    serialize_search_row,
)
from app.stock_guard import has_warehouse_binding, managed

router = APIRouter(prefix="/pn", tags=["商品"])


@router.get("", response_model=PnPage)
def list_pn(
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    q: Annotated[str, Query(max_length=256)] = "",
    category: Annotated[str | None, Query(max_length=100)] = None,
    missing_image: bool | None = None,
    fill_status: FillStatus | None = None,
    stock: Annotated[Literal["in_stock", "all"], Query()] = "in_stock",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    conditions = list(active_catalog())
    if stock == "in_stock":
        # D-36：列表默认只看有库存。qty_on_hand 非负，任一 SKU 大于 0
        # 即好坏件在手合计大于 0，与资料待办排序的库存口径一致；
        # 页内窗口计数与超末页回退计数共用这里的全部条件。
        conditions.append(
            select(SKU.id).where(SKU.pn_id == PN.id, SKU.qty_on_hand > 0).exists()
        )
    predicate, rank = query_parts(database, q)
    if predicate is not None:
        conditions.append(predicate)
    if category is not None:
        conditions.append(PN.category_major == category)
    if missing_image is not None:
        conditions.append(PN.has_image.is_(not missing_image))
    if fill_status is not None:
        conditions.append(PN.fill_status == fill_status)
    # 页内计数与检索共用一次过滤扫描，避免模糊查询再单独扫一遍 COUNT。
    # 先在窄 ID 集合上排序/分页，再读本页资料，避免把大 JSON 带进全量
    # 排序，也不为本页之外的每个商品逐个查询主图。
    order = (rank, PN.created_at.desc(), PN.id)
    page_ids = (
        select(PN.id, func.count().over().label("search_total"))
        .where(*conditions)
        .order_by(*order)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .cte("search_page")
    )
    rows = database.execute(
        search_rows_statement()
        .join(page_ids, PN.id == page_ids.c.id)
        .add_columns(page_ids.c.search_total)
        .order_by(*order)
    ).all()
    # 超出末页时没有窗口结果，仍返回准确总数，保持原分页契约。
    total = (
        rows[0].search_total
        if rows
        else database.scalar(select(func.count()).select_from(PN).where(*conditions))
    )
    return PnPage(
        items=[_search_result(row, storage, q) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def _search_result(row, storage, q):
    pn, main_image, upstream_review = row[:3]
    result = serialize_search_row(pn, main_image, upstream_review, storage)
    result.matched_ordered_pns = matched_orders(pn, q)
    return result


@router.get("/suggest", response_model=PnSuggestions)
def suggest_pn(
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    q: Annotated[str, Query(max_length=256)] = "",
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
):
    if not q.strip() or not q.strip("*? "):
        return PnSuggestions(query=q, items=[])
    predicate, rank = query_parts(database, q)
    order = (rank, PN.pn_norm, PN.id)
    page_ids = (
        select(PN.id)
        .where(*active_catalog(), predicate)
        .order_by(*order)
        .limit(limit)
        .cte("search_page")
    )
    rows = database.execute(
        search_rows_statement().join(page_ids, PN.id == page_ids.c.id).order_by(*order)
    ).all()
    return PnSuggestions(query=q, items=[_search_result(row, storage, q) for row in rows])


@router.get("/lookup", response_model=PnDetail)
def lookup_pn(
    raw: Annotated[str, Query(min_length=1, max_length=256)],
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    pn = database.scalar(
        select(PN)
        .where(PN.pn_norm == normalize_pn(raw))
        .options(selectinload(PN.skus), selectinload(PN.images))
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    if not pn.catalog_active:
        candidates = database.scalars(
            select(PN)
            .where(
                PN.catalog_active.is_(True),
                PN.merged_into_id.is_(None),
                PN.ordered_pns.contains([pn.pn_norm]),
            )
            .order_by(PN.pn_norm)
        ).all()
        raise HTTPException(
            409,
            {
                "message": "该编号作为下单 PN 使用，请搜索并选择实际收到的商品",
                "candidates": [
                    {"id": str(item.id), "pn_display": item.pn_display} for item in candidates
                ],
            },
        )
    resolved = resolve_pn(database, pn.id)
    return serialize_pn(resolved, storage, master_part_id=_master_part_id(database, resolved.id))


@router.get("/{pn_id}", response_model=PnDetail)
def get_pn(pn_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    pn = database.scalar(
        select(PN).where(PN.id == pn_id).options(selectinload(PN.skus), selectinload(PN.images))
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    if pn.merged_into_id is not None:
        return RedirectResponse(f"/api/pn/{resolve_pn(database, pn.id).id}", status_code=307)
    detail = serialize_pn(pn, storage, master_part_id=_master_part_id(database, pn.id))
    if isinstance(detail, PnDetail) and _local_stock(database):
        detail.warehouse_bound = has_warehouse_binding(database, pn.id)
    return detail


def _local_stock(database):
    return managed(database) and database.info.get("inventree_backend") == "shop"


@router.get("/{pn_id}/sources")
def get_sources(pn_id: UUID, database: SessionDep, auth: AuthDep):
    return catalog_sources(resolve_pn(database, pn_id))


@router.get("/{pn_id}/receipts")
def get_receipts(pn_id: UUID, database: SessionDep, auth: AuthDep):
    pn = resolve_pn(database, pn_id)
    columns = [
        ImportRow.ordered_pn,
        ImportRow.received_pn,
        ImportRow.grade,
        ImportRow.batch_id,
        ImportBatch.file_name.label("batch_name"),
    ]
    items = (
        database.execute(
            select(*columns, func.count().label("quantity"))
            .join(SKU, SKU.id == ImportRow.sku_id)
            .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
            .where(SKU.pn_id == pn.id, ImportBatch.status == "applied")
            .group_by(*columns)
            .order_by(
                ImportRow.ordered_pn, ImportRow.received_pn, ImportRow.batch_id, ImportRow.grade
            )
        )
        .mappings()
        .all()
    )
    adjustments = (
        database.execute(
            select(StockTxn.id, StockTxn.qty, StockTxn.reason, StockTxn.created_at, SKU.grade)
            .join(SKU, SKU.id == StockTxn.sku_id)
            .where(SKU.pn_id == pn.id, StockTxn.kind == "adjust")
            .order_by(StockTxn.created_at, StockTxn.id)
        )
        .mappings()
        .all()
    )
    return {
        "items": [dict(item) for item in items],
        "adjustments": [dict(item) for item in adjustments],
        "total_quantity": sum(item["quantity"] for item in items),
    }


@router.post("", response_model=PnDetail, status_code=201)
def create_pn(payload: PnCreate, database: SessionDep, auth: AuthDep, storage: StorageDep):
    from app.services.pn import create_pending_pn

    try:
        pn = create_pending_pn(
            database, payload.pn_display, auth.user.id, fields=payload.model_dump()
        )
        database.commit()
    except IntegrityError:
        database.rollback()
        raise HTTPException(409, "该 PN 已存在，请打开已有商品") from None
    return serialize_pn(pn, storage)


def _master_part_id(database, pn_id: UUID) -> int | None:
    return database.scalar(
        select(CatalogPartLink.part_id).where(
            CatalogPartLink.source_namespace == "itsp",
            CatalogPartLink.pn_id == pn_id,
            CatalogPartLink.status == "active",
        )
    )


@router.patch("/{pn_id}", response_model=PnDetail)
def update_pn(
    pn_id: UUID,
    payload: PnUpdate,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    request: Request,
):
    pn = database.scalar(
        select(PN)
        .where(PN.id == pn_id)
        .options(selectinload(PN.skus), selectinload(PN.images))
        .with_for_update()
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    assert_pn_writable(database, pn)
    from app.services.catalog import flatten
    from app.services.catalog_tasks import record_edits

    if payload.expected_catalog_revision is None:
        raise HTTPException(409, "商品资料已升级，请刷新页面后核对并重新保存")
    if payload.expected_catalog_revision != pn.catalog_revision:
        raise HTTPException(
            409, "商品资料已被其他人或来源更新；输入已保留，请重新加载并核对差异后保存"
        )
    before = flatten(
        {
            **{
                name: getattr(pn, name)
                for name in ("brand", "manufacturer", "category_major", "category_minor", "summary")
            },
            "specs": pn.specs,
        }
    )
    before.update(
        {
            f"{sku.grade}_{name}": getattr(sku, name)
            for sku in pn.skus
            for name in ("title", "description")
        }
    )
    changes = {}
    for key, value in payload.model_dump(
        exclude_unset=True, exclude={"skus", "expected_catalog_revision"}
    ).items():
        if key == "specs_patch":
            # 显式增量保留编辑期间其他来源更新的参数；None 表示人工清空。
            if value:
                changes["specs"] = value
        elif key == "specs":
            old = pn.specs or {}
            delta = {
                name: value.get(name)
                for name in set(old) | set(value)
                if old.get(name) != value.get(name)
            }
            if delta:
                changes["specs"] = delta
        else:
            # 新客户端仅提交相对表单基线修改过的字段；即使并发来源恰好
            # 写入同值，也必须保留这一次明确的人工决定。
            changes[key] = value

    settings = request.app.state.settings
    unmapped_specs: list[str] = []
    written_flat: list[str] = []
    wrote_to_itsp = False
    shared = {
        key: value for key, value in changes.items() if key in CATALOG_FIELDS or key == "specs"
    }
    if settings.pn_master_write_through and shared:
        link = database.scalar(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == "itsp",
                CatalogPartLink.pn_id == pn.id,
                CatalogPartLink.status == "active",
            )
        )
        if link is not None and link.pn_id is not None:
            fields_payload, specs_payload, unmapped_specs = build_write_payload(
                shared, pn.itsp_snapshot
            )
            changed_spec_names = [
                name
                for name in (shared.get("specs") or {})
                if name not in unmapped_specs and itsp_spec_key(name) in specs_payload
            ]
            # 只有无法映射的参数变化时不应为了“整组替换”空跑 PUT。
            if not changed_spec_names:
                specs_payload = {}
            if fields_payload or specs_payload:
                try:
                    client = build_pn_master_client(settings)
                except PnMasterUnavailable as failure:
                    raise HTTPException(
                        503, str(failure) or "主数据写入未配置"
                    ) from None
                baseline = (pn.itsp_snapshot or {}).get("pn_master_version")
                if not isinstance(baseline, str) or not baseline:
                    # 没有 itsp 版本就无法满足乐观并发；不能退化为只改本地。
                    raise HTTPException(503, "主数据版本未同步，请稍后重试")
                try:
                    version = baseline
                    patch_response = specs_response = None
                    if fields_payload:
                        patch_response = client.patch_part(
                            link.part_id,
                            baseline_version=version,
                            fields=fields_payload,
                            actor_user=auth.user.username,
                        )
                        version = patch_response["version"]
                    if specs_payload:
                        specs_response = client.put_specs(
                            link.part_id,
                            baseline_version=version,
                            specs=specs_payload,
                            actor_user=auth.user.username,
                        )
                        version = specs_response["version"]
                except PnMasterConflict:
                    raise HTTPException(
                        409, "主数据已被他人修改，请刷新后重试"
                    ) from None
                except PnMasterUnavailable as failure:
                    raise HTTPException(
                        503, str(failure) or "主数据服务暂不可用"
                    ) from None
                try:
                    written_fields = (
                        applied_field_keys(patch_response, fields_payload)
                        if patch_response is not None
                        else []
                    )
                except PnMasterUnavailable as failure:
                    raise HTTPException(
                        503, str(failure) or "主数据响应异常"
                    ) from None
                written_flat = [
                    shop_key
                    for shop_key, itsp_key in SHOP_FIELD_TO_ITSP.items()
                    if itsp_key in written_fields
                ]
                written_flat.extend(f"specs.{name}" for name in changed_spec_names)
                result = patch_response or specs_response or {}
                pn.itsp_snapshot = apply_write_to_snapshot(
                    pn.itsp_snapshot or {},
                    fields=fields_payload,
                    written_field_keys=written_fields,
                    changed_spec_names=(
                        changed_spec_names if specs_response is not None else None
                    ),
                    specs_response=specs_response,
                    version=version,
                    checked_at=now_utc().isoformat(),
                    part_id=result.get("part_id", link.part_id),
                    pn_std=result.get("pn_std"),
                )
                wrote_to_itsp = True

    record_manual_catalog_fields(pn, changes)
    if wrote_to_itsp:
        forget_manual_catalog_fields(pn, written_flat)
    changed_fields = []
    if payload.skus:
        by_grade = {sku.grade: sku for sku in pn.skus}
        for changed in payload.skus:
            sku = by_grade[changed.grade]
            for key in ("title", "description"):
                if key not in changed.model_fields_set:
                    continue
                value = getattr(changed, key)
                setattr(sku, key, value)
                changed_fields.append(f"{changed.grade}_{key}")
                sku.desc_status = "confirmed"
                sku.desc_confidence = None
    record_manual_fields(pn, changed_fields)
    refresh_catalog(database, pn)
    pn.catalog_revision = (pn.catalog_revision or 0) + 1
    audited = flatten(changes)
    audited.update(
        {
            name: getattr(
                next(sku for sku in pn.skus if sku.grade == name.split("_", 1)[0]),
                name.split("_", 1)[1],
            )
            for name in changed_fields
        }
    )
    record_edits(database, pn, auth.user.id, before, audited)
    pn.fill_status = "confirmed"
    pn.confidence = None
    pn.updated_at = now_utc()
    database.commit()
    result = serialize_pn(
        pn, storage, master_part_id=_master_part_id(database, pn.id)
    )
    if isinstance(result, PnDetail):
        result.pn_master_unmapped_specs = sorted(set(unmapped_specs))
        if _local_stock(database):
            result.warehouse_bound = has_warehouse_binding(database, pn.id)
    return result
