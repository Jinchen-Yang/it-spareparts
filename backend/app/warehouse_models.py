"""商城库房的实物、占用、批次回执与余额。分档销售资料和编辑版本由 Shop 管理。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class WarehouseBinding(Base):
    __tablename__ = "warehouse_binding"

    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(unique=True)
    tracked: Mapped[bool]
    completed: Mapped[bool]
    local_stock: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    payload_hash: Mapped[str] = mapped_column(String(64))


class WarehouseSku(Base):
    __tablename__ = "warehouse_sku"
    __table_args__ = (
        CheckConstraint(
            "version >= 0 AND available >= 0 AND reserved >= 0 AND available + reserved <= on_hand",
            name="balances",
        ),
    )

    sku_id: Mapped[UUID] = mapped_column(ForeignKey("sku.id"), primary_key=True)
    tracked: Mapped[bool]
    version: Mapped[int] = mapped_column(BigInteger)
    on_hand: Mapped[int]
    available: Mapped[int]
    reserved: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WarehouseOffer(Base):
    __tablename__ = "warehouse_offer"
    __table_args__ = (CheckConstraint("price_cents BETWEEN 1 AND 100000000", name="price"),)

    sku_id: Mapped[UUID] = mapped_column(ForeignKey("sku.id"), primary_key=True)
    price_cents: Mapped[int | None]
    image_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    version: Mapped[int] = mapped_column(BigInteger)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WarehousePosition(Base):
    """普通件每档每库位一行，追踪件在同一 PN 的两档中共享唯一 SN。"""

    __tablename__ = "warehouse_position"
    __table_args__ = (
        CheckConstraint(
            "quantity >= reserved AND reserved >= 0 AND (serial IS NULL OR quantity IN (0, 1))"
            " AND (location <> 'HOLD' OR reserved = 0)",
            name="quantity",
        ),
        Index(
            "uq_warehouse_position_serial",
            "pn_id",
            "serial",
            unique=True,
            postgresql_where=text("serial IS NOT NULL"),
        ),
        Index(
            "uq_warehouse_position_bin",
            "sku_id",
            "location",
            unique=True,
            postgresql_where=text("serial IS NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("warehouse_binding.pn_id"))
    sku_id: Mapped[UUID] = mapped_column(ForeignKey("warehouse_sku.sku_id"), index=True)
    location: Mapped[str] = mapped_column(String(80))
    serial: Mapped[str | None] = mapped_column(String(100))
    quantity: Mapped[int]
    reserved: Mapped[int] = mapped_column(default=0)


class WarehouseReservation(Base):
    __tablename__ = "warehouse_reservation"
    __table_args__ = (
        CheckConstraint("state IN ('reserved','released','shipped')", name="state"),
        CheckConstraint("quantity > 0", name="positive"),
    )
    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    sku_id: Mapped[UUID] = mapped_column(ForeignKey("warehouse_sku.sku_id"), index=True)
    quantity: Mapped[int]
    state: Mapped[str] = mapped_column(String(16))
    allocation: Mapped[dict[str, int]] = mapped_column(JSONB)


class WarehouseReceipt(Base):
    __tablename__ = "warehouse_receipt"
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(100))
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WarehouseMovement(Base):
    __tablename__ = "warehouse_movement"
    __table_args__ = (Index("ix_warehouse_movement_sku_id_id", "sku_id", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("warehouse_receipt.request_id"), index=True)
    sku_id: Mapped[UUID] = mapped_column(ForeignKey("warehouse_sku.sku_id"))
    details: Mapped[dict] = mapped_column(JSONB)
