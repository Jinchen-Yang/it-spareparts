"""维修循环投递：按件数入库后直接可买。闲管家调用不在这些表里。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now_utc() -> datetime:
    return datetime.now(UTC)


class CycleSellSetting(Base):
    """全店一行。经办人由管理员在页面上选择，不写死。"""

    __tablename__ = "cycle_sell_setting"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operator_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class CycleSellDelivery(Base):
    __tablename__ = "cycle_sell_delivery"
    __table_args__ = (
        CheckConstraint("condition_bucket IN ('good','bad')", name="ck_cycle_sell_delivery_bucket"),
        CheckConstraint("qty BETWEEN 1 AND 1000", name="ck_cycle_sell_delivery_qty"),
        CheckConstraint("schema_version IN (1, 2)", name="ck_cycle_sell_delivery_schema_version"),
        CheckConstraint(
            "status IN ('applied','blocked','conflict')", name="ck_cycle_sell_delivery_status"
        ),
    )

    delivery_id: Mapped[UUID] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(BigInteger)
    part_id: Mapped[int] = mapped_column(BigInteger)
    condition_bucket: Mapped[str] = mapped_column(String(8))
    qty: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    stock_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16))
    block_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class CycleSellListing(Base):
    __tablename__ = "cycle_sell_listing"
    __table_args__ = (
        Index(
            "uq_cycle_sell_open_sku",
            "sku_id",
            unique=True,
            postgresql_where=text("part_id IS NULL"),
        ),
        UniqueConstraint("part_id", "condition_bucket", name="uq_cycle_sell_listing_identity"),
        CheckConstraint("condition_bucket IN ('good','bad')", name="ck_cycle_sell_listing_bucket"),
        CheckConstraint("status IN ('buyable')", name="ck_cycle_sell_listing_status"),
        CheckConstraint(
            "list_price_cents IS NULL OR list_price_cents >= 0", name="ck_cycle_sell_listing_price"
        ),
        CheckConstraint("reserved_qty >= 0", name="ck_cycle_sell_listing_reserved"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    part_id: Mapped[int | None] = mapped_column(BigInteger)
    condition_bucket: Mapped[str] = mapped_column(String(8))
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"))
    sku_id: Mapped[UUID] = mapped_column(ForeignKey("sku.id"))
    status: Mapped[str] = mapped_column(String(16), default="buyable")
    list_price_cents: Mapped[int | None] = mapped_column(Integer)
    publish_status: Mapped[str] = mapped_column(String(16), default="held")
    external_listing_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # 最后一次发布请求/结果的快照；同 listing 多笔投递会覆盖（非发布审计日志）
    publish_detail: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    # 挂出预留（docs/09 §3.9 #37）：仅留列，现有库存流不读写、值恒 0；
    # 「reserved_qty <= SKU.qty_on_hand」的不变量归属（发布流程 or 跨表约束）待拍板
    reserved_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
