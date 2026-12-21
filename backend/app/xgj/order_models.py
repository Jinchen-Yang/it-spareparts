"""闲管家订单收件箱。不保存买家资料、原始回调或签名。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now_utc


class StockOrder(Base):
    __tablename__ = "xgj_stock_order"
    __table_args__ = (
        CheckConstraint(
            "sync_status IN ('pending','done','review','ignored')", name="order_sync_status"
        ),
        CheckConstraint(
            "stock_status IN ('none','reserved','shipped','cancelled')", name="order_stock_status"
        ),
        CheckConstraint("quantity BETWEEN 1 AND 399960", name="order_quantity"),
        CheckConstraint(
            "(pending_action IS NULL AND expected_version IS NULL) OR "
            "(pending_action IS NOT NULL AND pending_action IN ('reserve','release','ship') "
            "AND expected_version IS NOT NULL AND sku_id IS NOT NULL AND quantity IS NOT NULL)",
            name="order_intent",
        ),
        Index("ix_xgj_sold_sku", "sku_id", "paid_at"),
        Index("ix_xgj_order_shortage", "shortage", "sku_id"),
        Index("ix_xgj_order_ready", "shop", "sync_status", "wake_at"),
        Index("ix_xgj_order_updated", "shop", "updated_at", "order_no"),
    )
    shop: Mapped[str] = mapped_column(String(128), primary_key=True)
    order_no: Mapped[str] = mapped_column(String(64), primary_key=True)
    legacy_receipt_key: Mapped[bool] = mapped_column(server_default=false())
    # 通知只决定是否要重新取详情，不能作为库存变更依据。
    notice_time: Mapped[int] = mapped_column(BigInteger)
    notice_status: Mapped[int]
    notice_refund: Mapped[int]
    remote_time: Mapped[int | None] = mapped_column(BigInteger)
    order_status: Mapped[int | None]
    refund_status: Mapped[int | None]
    sku_id: Mapped[UUID | None] = mapped_column(ForeignKey("sku.id"))
    product_id: Mapped[str | None] = mapped_column(String(64))
    item_id: Mapped[str | None] = mapped_column(String(64))
    quantity: Mapped[int | None]
    unit_price_cents: Mapped[int | None] = mapped_column(BigInteger)
    paid_cents: Mapped[int | None] = mapped_column(BigInteger)
    total_cents: Mapped[int | None] = mapped_column(BigInteger)
    refund_cents: Mapped[int | None] = mapped_column(BigInteger)
    express_cents: Mapped[int | None] = mapped_column(BigInteger)
    paid_at: Mapped[int | None] = mapped_column(BigInteger)
    stock_status: Mapped[str] = mapped_column(String(16), default="none")
    sync_status: Mapped[str] = mapped_column(String(16), default="pending")
    shortage: Mapped[bool] = mapped_column(default=False)
    reason: Mapped[str | None] = mapped_column(String(180))
    # 先保存同一订单行的命令，再到仓库执行。超时也必须按原版本和同一业务号查回执。
    pending_action: Mapped[str | None] = mapped_column(String(16))
    expected_version: Mapped[int | None] = mapped_column(BigInteger)
    reservation_receipt: Mapped[UUID | None]
    settlement_receipt: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(default=0)
    lease: Mapped[UUID | None]
    wake_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class OrderCursor(Base):
    __tablename__ = "xgj_order_cursor"
    shop: Mapped[str] = mapped_column(String(128), primary_key=True)
    through: Mapped[int] = mapped_column(BigInteger)
