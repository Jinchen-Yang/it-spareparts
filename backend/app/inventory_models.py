"""数量账与后台导入明细；SN 不参与商品身份或前台展示。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.db import Base


def now_utc() -> datetime:
    return datetime.now(UTC)


class ImportBatch(Base):
    __tablename__ = "import_batch"
    __table_args__ = (
        CheckConstraint("status IN ('previewed','applied','reverted')", name="status"),
        CheckConstraint("rows >= 0", name="rows_nonnegative"),
        CheckConstraint("jsonb_typeof(skipped_rows) = 'array'", name="skipped_rows_array"),
        CheckConstraint(
            "rows > 0 OR (jsonb_array_length(skipped_rows) > 0 AND status = 'previewed')",
            name="empty_rows_preview_only",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    file_name: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    adapter_version: Mapped[str] = mapped_column(String(100))
    rows: Mapped[int] = mapped_column(Integer)
    skipped_rows: Mapped[list] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb"), deferred=True
    )
    skipped_count: Mapped[int] = column_property(func.jsonb_array_length(skipped_rows))
    summary: Mapped[list] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="previewed")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def total_rows(self) -> int:
        return self.rows + self.skipped_count


class ImportRow(Base):
    __tablename__ = "import_row"
    __table_args__ = (
        UniqueConstraint("batch_id", "row_number"),
        CheckConstraint("row_number > 0", name="row_number_positive"),
        CheckConstraint("grade IN ('good','bad')", name="grade"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("import_batch.id"), index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    pn_norm: Mapped[str] = mapped_column(String(256))
    grade: Mapped[str] = mapped_column(String(8))
    sn: Mapped[str | None] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    origin: Mapped[dict] = mapped_column(JSONB, default=dict)
    sku_id: Mapped[UUID | None] = mapped_column(ForeignKey("sku.id"))


class StockTxn(Base):
    __tablename__ = "stock_txn"
    __table_args__ = (
        CheckConstraint("kind IN ('in','adjust','revert','opening','merge')", name="kind"),
        CheckConstraint("balance_after >= 0", name="balance_nonnegative"),
        UniqueConstraint("batch_id", "row_number", "kind"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    sku_id: Mapped[UUID] = mapped_column(ForeignKey("sku.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    qty: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    sn: Mapped[str | None] = mapped_column(String(256))
    origin: Mapped[dict] = mapped_column(JSONB, default=dict)
    reason: Mapped[str] = mapped_column(Text)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("import_batch.id"), index=True)
    row_number: Mapped[int | None] = mapped_column(Integer)
    operator_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    external_reference: Mapped[str | None] = mapped_column(String(256), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
