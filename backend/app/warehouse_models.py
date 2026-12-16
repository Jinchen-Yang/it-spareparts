"""库存绑定及只读投影。分档销售资料和编辑版本由 Shop 管理。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class WarehouseBinding(Base):
    __tablename__ = "warehouse_binding"

    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(unique=True)
    tracked: Mapped[bool]
    completed: Mapped[bool]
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
