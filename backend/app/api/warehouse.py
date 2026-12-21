"""库房管理。仅管理员读取库位、实物序列号和执行库存动作。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.auth import AdminDep, SessionDep
from app.models import PN, SKU, AuditLog, Image, now_utc
from app.schema_base import StrictInput
from app.services import warehouse
from app.services.alias_guard import lock_writable_pns
from app.services.catalog_search import active_catalog, query_parts
from app.warehouse_models import WarehouseBinding, WarehouseOffer
from app.xgj.listing_offer import listing_images, preview_image

router = APIRouter(prefix="/warehouse", tags=["库房管理"])


class OfferInput(StrictInput):
    expected_version: warehouse.Version
    price_cents: int | None = Field(ge=1, le=100_000_000, strict=True)
    image_ids: list[UUID] = Field(max_length=9)

    @model_validator(mode="after")
    def unique_images(self):
        if len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError("选图不能重复")
        return self


def _sku(sku, offer, balance):
    return dict(
        sku_id=sku.id,
        grade=sku.grade,
        title=sku.title,
        description=sku.description,
        desc_status=sku.desc_status,
        price_cents=offer.price_cents if offer else None,
        image_ids=offer.image_ids if offer else [],
        offer_version=offer.version if offer else 0,
        qty_on_hand=sku.qty_on_hand,
        balance=balance,
    )


def _format(pn, bindings, offers, balances, *, pending=False, images=None):
    rows = []
    for sku in pn.skus:
        row = _sku(sku, offers.get(sku.id), balances.get(sku.id))
        if images is not None:
            row["preview_images"] = [preview_image(image.id) for image in images[sku.id]]
        rows.append(row)
    return dict(
        pn_id=pn.id,
        pn=pn.pn_display,
        tracked=bindings.get(pn.id),
        binding_pending=pending,
        skus=rows,
    )


def _offers(db, ids):
    return {
        o.sku_id: o
        for o in db.scalars(select(WarehouseOffer).where(WarehouseOffer.sku_id.in_(ids)))
    }


def _live(db, settings, ids):
    if not settings.inventree_enabled or not ids:
        return {}
    try:
        return warehouse.read_balances(
            db if settings.inventree_backend == "shop" else settings, ids
        )
    except warehouse.WarehouseError:
        # 列表仍可用于编辑资料，不能把超时显示成 0 件或沿用旧缓存。
        return {}


@router.get("/skus")
def skus(
    admin: AdminDep,
    db: SessionDep,
    request: Request,
    response: Response,
    search: Annotated[str, Query(max_length=256)] = "",
    page: Annotated[int, Query(ge=1, le=10_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    predicate, rank = query_parts(db, search)
    conditions = list(active_catalog())
    if predicate is not None:
        conditions.append(predicate)
    pns = db.scalars(
        select(PN)
        .options(selectinload(PN.skus))
        .where(*conditions)
        .order_by(rank, PN.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    mapping = db.scalars(
        select(WarehouseBinding).where(WarehouseBinding.pn_id.in_([pn.id for pn in pns]))
    ).all()
    bindings = {
        b.pn_id: b.tracked
        for b in mapping
        if b.completed and b.local_stock == (settings.inventree_backend == "shop")
    }
    pending = {b.pn_id for b in mapping if b.pn_id not in bindings}
    rows = [sku for pn in pns for sku in pn.skus]
    offers = _offers(db, [sku.id for sku in rows])
    images = listing_images(db, rows, offers)
    bound = [s.id for pn in pns if pn.id in bindings for s in pn.skus]
    total = db.scalar(select(func.count()).select_from(PN).where(*conditions))
    db.commit()
    live = _live(db, settings, bound)
    return dict(
        items=[
            _format(pn, bindings, offers, live, pending=pn.id in pending, images=images)
            for pn in pns
        ],
        page=page,
        page_size=page_size,
        total=total,
        enabled=settings.inventree_enabled,
        backend=settings.inventree_backend,
    )


@router.post("/bind")
def bind(payload: warehouse.Bind, admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    sessions = request.app.state.database.sessions
    rows = warehouse.bind(sessions, request.app.state.settings, admin.user.id, payload)
    with sessions() as db:
        pn = db.get(PN, payload.pn_id)
        balances = {x.sku_id: x for x in rows}
        return _format(pn, {pn.id: payload.tracked}, _offers(db, list(balances)), balances)


@router.post("/receipts")
def receipts(payload: warehouse.Receipt, admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return warehouse.receive(
        request.app.state.database.sessions, request.app.state.settings, admin.user.id, payload
    )


@router.post("/commands")
def command(payload: warehouse.Movement, admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return warehouse.execute_command(
        request.app.state.database.sessions,
        request.app.state.settings,
        actor=admin.user.username,
        **payload.model_dump(),
    )


@router.get("/skus/{sku_id}/history")
def history(sku_id: UUID, admin: AdminDep, db: SessionDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return warehouse.history(request.app.state.settings, sku_id, db)


@router.put("/skus/{sku_id}/offer")
def offer(
    sku_id: UUID,
    payload: OfferInput,
    admin: AdminDep,
    request: Request,
    response: Response,
    db: SessionDep,
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    warehouse.require_enabled(settings)
    pn_id = db.scalar(select(SKU.pn_id).where(SKU.id == sku_id))
    if not pn_id:
        raise HTTPException(404, "找不到商品规格")
    lock_writable_pns(db, [pn_id])
    sku = db.get(SKU, sku_id, with_for_update=True)
    binding = db.get(WarehouseBinding, pn_id)
    if binding and binding.local_stock != (settings.inventree_backend == "shop"):
        raise HTTPException(409, "请先核对该 PN 的库房配置")
    row = warehouse.get_offer(db, sku_id)
    if (row.version if row else 0) != payload.expected_version:
        raise HTTPException(409, "该档的价格或选图已变更，请刷新核对后重试")
    if payload.image_ids:
        query = select(Image.id).where(
            Image.id.in_(payload.image_ids),
            Image.pn_id == pn_id,
            Image.deleted_at.is_(None),
            Image.status == "gallery",
            Image.has_foreign_watermark.is_(False),
        )
        if sku.grade == "good":
            query = query.where(Image.is_defect.is_(False))
        if set(db.scalars(query.order_by(Image.id).with_for_update())) != set(payload.image_ids):
            raise HTTPException(422, "图片不属于该商品、不可发布或不符合件况")
    if row is None:
        row = WarehouseOffer(sku_id=sku_id, version=0)
        db.add(row)
    row.version += 1
    row.price_cents = payload.price_cents
    row.image_ids = list(map(str, payload.image_ids))
    row.updated_at = now_utc()
    row.updated_by = admin.user.id
    db.add(
        AuditLog(
            actor_id=admin.user.id,
            action="warehouse_offer",
            entity="sku",
            entity_id=sku_id,
            detail={
                "version": row.version,
                "price_cents": row.price_cents,
                "image_ids": row.image_ids,
            },
        )
    )
    db.commit()
    ids = [sku_id] if binding and binding.completed else []
    return _sku(sku, row, _live(db, settings, ids).get(sku_id))
