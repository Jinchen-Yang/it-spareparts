"""人工 PN 合并：准备与云复制期间不改变可见图库或数量。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now_utc():
    return datetime.now(UTC)


class AliasMerge(Base):
    __tablename__ = "pn_merge"
    __table_args__ = (
        CheckConstraint("source_pn_id <> target_pn_id", name="different_pn"),
        CheckConstraint(
            "status IN ('queued','running','failed','applied','cancelled')", name="status"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"))
    target_pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"))
    idempotency_key: Mapped[UUID] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    copy_manifest: Mapped[list] = mapped_column(JSONB, default=list)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[UUID | None]
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    error_code: Mapped[str | None] = mapped_column(String(100))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PnMergeReservation(Base):
    __tablename__ = "pn_merge_reservation"

    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), primary_key=True)
    merge_id: Mapped[UUID] = mapped_column(ForeignKey("pn_merge.id"), index=True)
