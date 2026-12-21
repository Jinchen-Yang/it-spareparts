"""已验签通知和主动补查共用的持久收件箱。"""

from collections.abc import Iterable
from urllib.parse import quote
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import now_utc
from app.xgj.order_models import StockOrder


def enabled(settings: Settings) -> bool:
    return bool(
        settings.xgj_order_sync_enabled
        and settings.inventree_enabled
        and (
            settings.inventree_backend == "shop"
            or len(settings.inventree_token.get_secret_value()) >= 32
        )
        and 0 < settings.xgj_order_sync_since < 10**10
        and settings.xgj_open_api_read_enabled
        and 0 < len(settings.xgj_open_api_shop.strip()) <= 128
        and settings.xgj_open_api_app_key.get_secret_value().strip()
        and settings.xgj_open_api_app_secret.get_secret_value().strip()
    )


class Notice(BaseModel):
    model_config = ConfigDict(strict=True)
    order_no: str = Field(pattern=r"^[0-9]{1,64}$")
    order_status: int = Field(ge=0, le=65535)
    refund_status: int = Field(ge=0, le=65535)
    modify_time: int = Field(gt=0, le=2**63 - 1)


def receipt_id(order: StockOrder, action: str) -> UUID:
    # 官方详情只有一个 goods。多商品订单不套用此规则。
    prefix = "" if order.legacy_receipt_key else f"shop/{quote(order.shop, safe='')}/"
    return uuid5(NAMESPACE_URL, f"https://open.goofish.pro/{prefix}order/{order.order_no}/{action}")


def reservation_id(order: StockOrder) -> str:
    if order.legacy_receipt_key:
        return f"xgj:{order.order_no}"
    return f"xgj:{receipt_id(order, 'reserve')}"


def enqueue(session: Session, shop: str, notice: Notice) -> None:
    now = now_utc()
    statement = insert(StockOrder).values(
        shop=shop,
        order_no=notice.order_no,
        notice_time=notice.modify_time,
        notice_status=notice.order_status,
        notice_refund=notice.refund_status,
        updated_at=now,
        wake_at=now,
    )
    new = statement.excluded
    # 允许同一秒发生多次变更。持有租约的任务完成后需重新核对最新通知。
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[StockOrder.shop, StockOrder.order_no],
            set_={
                "notice_time": new.notice_time,
                "notice_status": new.notice_status,
                "notice_refund": new.notice_refund,
                "updated_at": now,
                "sync_status": "pending",
                "attempts": 0,
                "wake_at": case((StockOrder.lease.is_(None), now), else_=StockOrder.wake_at),
            },
            where=or_(
                StockOrder.notice_time < new.notice_time,
                and_(
                    StockOrder.notice_time == new.notice_time,
                    or_(
                        StockOrder.notice_status != new.notice_status,
                        StockOrder.notice_refund != new.notice_refund,
                    ),
                ),
            ),
        )
    )


def shortage_ids(session: Session, sku_ids: Iterable[UUID]) -> set[UUID]:
    """全店共用同一物理库存，缺货订单在重试期间也继续限制销售。"""
    ids = set(sku_ids)
    if not ids:
        return set()
    return set(
        session.scalars(
            select(StockOrder.sku_id).where(
                StockOrder.shortage.is_(True), StockOrder.sku_id.in_(ids)
            )
        )
    )


def has_shortage(session: Session, sku_id: UUID) -> bool:
    return bool(shortage_ids(session, [sku_id]))
