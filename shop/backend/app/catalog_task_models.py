"""PN 资料协作：分派与字段审计不改变商品身份、库存或 AI 原始记录。"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CatalogTask(Base):
    __tablename__ = "catalog_task"
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), primary_key=True)
    assignee_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CatalogFieldAudit(Base):
    __tablename__ = "catalog_field_audit"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), index=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    field: Mapped[str] = mapped_column(Text)
    before: Mapped[dict] = mapped_column(JSONB)
    after: Mapped[dict] = mapped_column(JSONB)
    catalog_revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CatalogQueueState(Base):
    __tablename__ = "catalog_queue_state"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claims: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    research_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
