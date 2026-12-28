"""跨 API/worker 持久共享的云图片服务闸门。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CloudServiceState(Base):
    __tablename__ = "cloud_service_state"
    __table_args__ = (
        CheckConstraint("name = 'images'", name="name"),
        CheckConstraint("state IN ('ready','paused')", name="state"),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('debt','unavailable','authentication')",
            name="reason",
        ),
    )
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    state: Mapped[str] = mapped_column(String(16), default="ready")
    reason_code: Mapped[str | None] = mapped_column(String(32))
    generation: Mapped[int] = mapped_column(Integer, default=0)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_probe_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_probe_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    probe_token: Mapped[UUID | None]
    probe_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
