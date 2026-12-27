"""维修循环投递入库。成功后货是可买的；闲管家只走 ListingPublisher。"""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.catalog_import_models import CatalogPartLink
from app.cycle_sell_models import CycleSellDelivery, CycleSellListing, CycleSellSetting
from app.inventory_models import StockTxn
from app.models import PN, SKU, Image, now_utc
from app.people import eligible
from app.services.alias_guard import lock_writable_pns
from app.services.inventory import _change
from app.services.xianguanjia import HeldPublisher, ListingPublisher, ListingRequest
from app.stock_guard import (
    accepts_unbound,
    has_warehouse_binding,
    managed,
    post_unbound,
    require_legacy,
    require_unbound,
)
from app.xgj.listing_description import standard_listing_copy
from app.xianguanjia_models import PnListingCategory, XianguanjiaCategory

SOURCE = "维修"
REASON = "维修循环入库"


@dataclass(frozen=True)
class Receipt:
    status: str
    block_code: str | None = None


def _setting(session: Session, *, writing: bool = False) -> CycleSellSetting:
    # 单库启用后，投递共享经办人锁，修改经办人独占此锁。统一先锁配置再锁投递，
    # 避免一方刚查完待处理记录，另一方才提交缺经办人的单据。
    lock = {"read": not writing} if managed(session) else None
    row = session.get(CycleSellSetting, 1, with_for_update=lock)
    if row is None:
        session.execute(pg_insert(CycleSellSetting).values(id=1).on_conflict_do_nothing())
        row = session.get(CycleSellSetting, 1, with_for_update=lock)
    return row


def set_operator(
    sessions: sessionmaker, operator_user_id: UUID, publisher: ListingPublisher
) -> UUID:
    with sessions.begin() as session:
        require_unbound(session)
        row = _setting(session, writing=True)
        if not eligible(session, operator_user_id):
            raise HTTPException(422, "请选择一个仍在使用的账号")
        row.operator_user_id = operator_user_id
        waiting = session.scalars(
            select(CycleSellDelivery)
            .where(
                CycleSellDelivery.stock_applied.is_(False),
                CycleSellDelivery.block_code == "missing_operator",
            )
            .order_by(CycleSellDelivery.delivery_id)
            .with_for_update()
        ).all()
        links = {}
        if waiting and (managed(session) or session.info.get("unified_mode")):
            # 与 Excel 和库房批次同序锁 PN。已接管的积压单等待管理员核对，不能自动入账。
            links = dict(
                session.execute(
                    select(CatalogPartLink.part_id, CatalogPartLink.pn_id).where(
                        CatalogPartLink.source_namespace == "itsp",
                        CatalogPartLink.part_id.in_({d.part_id for d in waiting}),
                        CatalogPartLink.status == "active",
                    )
                ).all()
            )
            session.scalars(
                select(PN.id)
                .where(PN.id.in_(set(links.values())))
                .order_by(PN.id)
                .with_for_update()
            ).all()
        for delivery in waiting:
            if (
                managed(session)
                and (pn_id := links.get(delivery.part_id))
                and has_warehouse_binding(session, pn_id)
            ):
                delivery.block_code = "warehouse_managed"
                continue
            _apply(session, delivery, publisher)
        # 获取所有待处理 PN 后才锁用户，避免与人工研究的 PN → 用户锁序相反。
        if session.info.get("unified_mode") and not eligible(session, operator_user_id, lock=True):
            raise HTTPException(422, "请选择一个仍在使用的账号")
        return row.operator_user_id


def get_operator(sessions: sessionmaker) -> UUID | None:
    with sessions() as session:
        row = session.get(CycleSellSetting, 1)
        operator = None if row is None else row.operator_user_id
        if operator and session.info.get("unified_mode") and not eligible(session, operator):
            return None
        return operator


def list_rows(sessions: sessionmaker, *, page: int = 1, page_size: int = 50) -> dict:
    page = min(max(page, 1), 10_000)
    page_size = min(max(page_size, 1), 100)
    with sessions() as session:
        total = int(session.scalar(select(func.count()).select_from(CycleSellDelivery)) or 0)
        deliveries = session.scalars(
            select(CycleSellDelivery)
            .order_by(CycleSellDelivery.created_at.desc(), CycleSellDelivery.delivery_id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        result = []
        for row in deliveries:
            listing = session.scalar(
                select(CycleSellListing).where(
                    CycleSellListing.part_id == row.part_id,
                    CycleSellListing.condition_bucket == row.condition_bucket,
                )
            )
            pn = session.get(PN, listing.pn_id) if listing is not None else None
            sku = session.get(SKU, listing.sku_id) if listing is not None else None
            result.append(
                {
                    "delivery_id": str(row.delivery_id),
                    "part_id": row.part_id,
                    "condition_bucket": row.condition_bucket,
                    "pn_display": None if pn is None else pn.pn_display,
                    "qty": row.qty,
                    "qty_on_hand": None if sku is None else sku.qty_on_hand,
                    "buyable": not managed(session)
                    and listing is not None
                    and listing.status == "buyable"
                    and row.stock_applied,
                    "list_price_cents": None if listing is None else listing.list_price_cents,
                    "publish_status": None if listing is None else listing.publish_status,
                    "status": row.status,
                    "block_code": row.block_code,
                }
            )
        return {"items": result, "total": total, "page": page, "page_size": page_size}


def set_price(
    sessions: sessionmaker, part_id: int, condition_bucket: str, cents: int | None
) -> bool:
    with sessions.begin() as session:
        require_legacy(session)
        listing = session.scalar(
            select(CycleSellListing).where(
                CycleSellListing.part_id == part_id,
                CycleSellListing.condition_bucket == condition_bucket,
            )
        )
        if listing is None:
            return False
        listing.list_price_cents = cents
        listing.updated_at = now_utc()
        return True


def _stock(session: Session, sku: SKU, operator_id: UUID, delivery: CycleSellDelivery) -> None:
    _change(sku, delivery.qty)
    session.add(
        StockTxn(
            sku_id=sku.id,
            kind="in",
            qty=delivery.qty,
            balance_after=sku.qty_on_hand,
            reason=REASON,
            operator_id=operator_id,
            external_reference=str(delivery.delivery_id),
            origin={"source": SOURCE},
        )
    )


def _apply(
    session: Session,
    delivery: CycleSellDelivery,
    publisher: ListingPublisher,
) -> Receipt:
    require_unbound(session)
    # 废品在读目录和经办人之前拒绝。缺目录不能变成可重试的 blocked，保存经办人也不能把废品入账。
    if delivery.schema_version == 2 and delivery.condition_bucket == "bad":
        delivery.status = "conflict"
        delivery.block_code = None
        return Receipt("conflict")
    link = session.get(CatalogPartLink, ("itsp", delivery.part_id))
    if link is None or link.status != "active" or link.pn_id is None:
        delivery.status = "conflict" if link is not None and link.status == "merged" else "blocked"
        delivery.block_code = None if delivery.status == "conflict" else "missing_catalog_identity"
        return Receipt(delivery.status, delivery.block_code)
    pn = session.get(PN, link.pn_id)
    if pn is None or not pn.catalog_active or pn.merged_into_id is not None:
        delivery.status = "conflict"
        delivery.block_code = None
        return Receipt("conflict")
    require_unbound(session, (pn.id,))
    operator = _setting(session).operator_user_id
    if operator is None:
        delivery.status = "blocked"
        delivery.block_code = "missing_operator"
        return Receipt("blocked", "missing_operator")
    # 先锁商品再锁 SKU，和合并发布的锁序一致。合并预留期间不入库，交给上游重试。
    try:
        pn = lock_writable_pns(session, [link.pn_id])[0]
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        if detail.get("merge_id"):
            raise
        delivery.status = "conflict"
        delivery.block_code = None
        return Receipt("conflict")
    require_unbound(session, (pn.id,))
    # 只约束新入账。已成功的凭证在 receive 查重时已经返回，保留原经办人。
    if session.info.get("unified_mode") and not eligible(session, operator, lock=True):
        delivery.status = "blocked"
        delivery.block_code = "missing_operator"
        return Receipt("blocked", "missing_operator")
    link = session.get(CatalogPartLink, ("itsp", delivery.part_id), populate_existing=True)
    if link is None or link.status != "active" or link.pn_id != pn.id:
        delivery.status = "conflict" if link is not None and link.status == "merged" else "blocked"
        delivery.block_code = None if delivery.status == "conflict" else "missing_catalog_identity"
        return Receipt(delivery.status, delivery.block_code)
    sku = session.scalar(
        select(SKU)
        .where(SKU.pn_id == pn.id, SKU.grade == delivery.condition_bucket)
        .with_for_update()
    )
    if sku is None:
        delivery.status = "blocked"
        delivery.block_code = "missing_catalog_identity"
        return Receipt("blocked", "missing_catalog_identity")
    with post_unbound(session, [pn.id]):
        _stock(session, sku, operator, delivery)
    if managed(session):
        # 未核对期初和库位时不走旧发布器，统一从商城库房确认可售量。
        publisher = HeldPublisher()
    listing = session.scalar(
        select(CycleSellListing).where(
            CycleSellListing.part_id == delivery.part_id,
            CycleSellListing.condition_bucket == delivery.condition_bucket,
        )
    )
    if listing is None:
        listing = CycleSellListing(
            part_id=delivery.part_id,
            condition_bucket=delivery.condition_bucket,
            pn_id=pn.id,
            sku_id=sku.id,
        )
        session.add(listing)
    listing.status = "buyable"
    listing.sku_id = sku.id
    listing.updated_at = now_utc()
    if listing.external_listing_id:
        # 入库只增库存。已有外部挂牌保留原状态、商品 ID 和快照。
        delivery.stock_applied = True
        delivery.status = "applied"
        delivery.block_code = None
        return Receipt("applied")
    # 组装发布请求：图库按前台顺序取 gallery 图，类目取 PN 映射（若有）。
    # authorize_id 留空：一个 PN 挂哪个号的政策未定（业务方拍板前不预设方向）。
    image_keys = session.scalars(
        select(Image.oss_key)
        .where(Image.pn_id == pn.id, Image.status == "gallery")
        .order_by(Image.sort_order, Image.created_at, Image.id)
    ).all()
    category_id = None
    channel_cat_id = None
    mapping = session.get(PnListingCategory, pn.id)
    if mapping is not None and mapping.channel_cat_id:
        category = session.get(XianguanjiaCategory, (mapping.category_id, mapping.channel_cat_id))
        if category is not None:
            category_id = category.category_id
            channel_cat_id = category.channel_cat_id
    copy = standard_listing_copy(pn)
    request = ListingRequest(
        part_id=delivery.part_id,
        condition_bucket=delivery.condition_bucket,
        qty=delivery.qty,
        list_price_cents=listing.list_price_cents,
        title=copy.title,
        pn_id=pn.id,
        description=copy.description,
        image_keys=tuple(image_keys),
        category_id=category_id,
        channel_cat_id=channel_cat_id,
        authorize_id=None,
    )
    published = publisher.publish(request, session=session)
    listing.publish_status = published.status
    listing.external_listing_id = published.external_listing_id
    listing.publish_detail = {
        "route": type(publisher).__name__,
        "request": request.as_json(),
        "result": {
            "status": published.status,
            "external_listing_id": published.external_listing_id,
        },
        "at": now_utc().isoformat(),
    }
    delivery.stock_applied = True
    delivery.status = "applied"
    delivery.block_code = None
    return Receipt("applied")


def receive(
    sessions: sessionmaker,
    publisher: ListingPublisher,
    *,
    delivery_id: UUID,
    unit_id: int,
    part_id: int,
    condition_bucket: str,
    qty: int,
    schema_version: int,
) -> Receipt:
    with sessions.begin() as session:
        # 旧外仓仅允许凭证查重。单库中已接管的 PN 在 _apply 内拒绝并回滚。
        if accepts_unbound(session):
            if managed(session) and not (schema_version == 2 and condition_bucket == "bad"):
                _setting(session)
            # 不存在的行锁不住。冲突插入只留一行，另一笔再锁住这一行。第一次收下的身份获胜。
            session.execute(
                pg_insert(CycleSellDelivery)
                .values(
                    delivery_id=delivery_id,
                    unit_id=unit_id,
                    part_id=part_id,
                    condition_bucket=condition_bucket,
                    qty=qty,
                    schema_version=schema_version,
                    stock_applied=False,
                    status="blocked",
                    created_at=now_utc(),
                )
                .on_conflict_do_nothing(index_elements=[CycleSellDelivery.delivery_id])
            )
        delivery = session.get(CycleSellDelivery, delivery_id, with_for_update=True)
        if delivery is None:
            require_legacy(session)
            raise HTTPException(500, "投递没有写入")
        if (
            delivery.schema_version != schema_version
            or delivery.unit_id != unit_id
            or delivery.part_id != part_id
            or delivery.condition_bucket != condition_bucket
            or delivery.qty != qty
        ):
            return Receipt("conflict")
        if delivery.stock_applied:
            return Receipt("unchanged")
        return _apply(session, delivery, publisher or HeldPublisher())
