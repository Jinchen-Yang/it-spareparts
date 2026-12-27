"""独立多维表格的受信映射与已应用快照；不保存 NocoDB 凭据。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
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


class NocoSheet(Base):
    __tablename__ = "nocodb_sheet"
    __table_args__ = (UniqueConstraint("archive_id", "sheet_name"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    archive_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_archive.id"), index=True)
    sheet_name: Mapped[str] = mapped_column(String(255))
    table_name: Mapped[str] = mapped_column(String(64), unique=True)
    columns: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NocoRowState(Base):
    __tablename__ = "nocodb_row_state"
    row_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_archive_row.id"), primary_key=True)
    sheet_id: Mapped[UUID] = mapped_column(ForeignKey("nocodb_sheet.id"), index=True)
    # 仅成功提交后更新；核心提交成功/投影提交未知时重试不会重复调整库存。
    accepted_cells: Mapped[dict] = mapped_column(JSONB)
    accepted_text: Mapped[dict] = mapped_column(JSONB)
    accepted_hash: Mapped[str] = mapped_column(String(64))
    applied_revision: Mapped[int] = mapped_column(Integer, default=0)
    last_edit_id: Mapped[UUID | None] = mapped_column(ForeignKey("workbook_edit.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NocoProjectionDirty(Base):
    """核心提交与 dirty 同事务，投影提交后按事件确认，允许安全重放。"""

    __tablename__ = "nocodb_projection_dirty"
    __table_args__ = (
        CheckConstraint("kind IN ('pn','row')", name="kind"),
        Index("ix_nocodb_projection_dirty_entity", "kind", "entity_id", "id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(8))
    entity_id: Mapped[UUID] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    failure_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NocoProjectionDeadLetter(Base):
    """确定性坏事件审计，仅记录身份与安全分类，不保存原单元格或SQL正文。"""

    __tablename__ = "nocodb_projection_dead_letter"
    __table_args__ = (CheckConstraint("kind IN ('pn','row')", name="kind"),)
    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    entity_id: Mapped[UUID] = mapped_column()
    error_code: Mapped[str] = mapped_column(String(64))
    failure_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    failed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
