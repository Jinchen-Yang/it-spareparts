"""D-0087 维保项目汇总。表由专用 SQL 成批维护，模型与迁移保持一致。"""

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Identity, Numeric, String, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MaintenanceBoardSnapshot(Base):
    __tablename__ = "maintenance_board_snapshot"

    project_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    paid: Mapped[bool] = mapped_column(Boolean)
    ratio: Mapped[Decimal | None] = mapped_column(Numeric)


class MaintenanceBoardPublication(Base):
    __tablename__ = "maintenance_board_publication"
    __table_args__ = (CheckConstraint("singleton"),)

    singleton: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default=text("true"))
    generation: Mapped[int] = mapped_column(BigInteger)
    catalog_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    business_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    business_day: Mapped[date]
    sources: Mapped[dict] = mapped_column(JSONB)
    rules: Mapped[str] = mapped_column(Text)


class MaintenanceBoardEvent(Base):
    __tablename__ = "maintenance_board_event"
    __table_args__ = (
        CheckConstraint("scope IN ('global','request','project','order','issue')"),
        CheckConstraint("(scope IN ('global','request')) = (target IS NULL)"),
        UniqueConstraint("writer", "scope", "target", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    writer: Mapped[int] = mapped_column(BigInteger, server_default=text("txid_current()"))
    scope: Mapped[str] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
