"""原始 Excel 的覆盖层；原文件、坐标与原始单元格保持不可变。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now_utc():
    return datetime.now(UTC)


class WorkbookCollaboration(Base):
    __tablename__ = "workbook_collaboration"
    __table_args__ = (CheckConstraint("revision >= 0", name="revision"),)
    archive_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_archive.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WorkbookCellOverride(Base):
    __tablename__ = "workbook_cell_override"
    __table_args__ = (CheckConstraint("column_number BETWEEN 1 AND 64", name="column"),)
    row_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_archive_row.id"), primary_key=True)
    column_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[object | None] = mapped_column(JSONB(none_as_null=False), nullable=False)
    edit_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_edit.id"))


class WorkbookEdit(Base):
    __tablename__ = "workbook_edit"
    __table_args__ = (CheckConstraint("status IN ('previewed','applied')", name="status"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    archive_id: Mapped[UUID] = mapped_column(ForeignKey("workbook_archive.id"), index=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(16), default="previewed")
    expected_revision: Mapped[int] = mapped_column(Integer)
    applied_revision: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    changes: Mapped[list] = mapped_column(JSONB)
    plan: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
