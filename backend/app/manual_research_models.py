"""人工联网请求与阶段额度；历史自动任务不补造人工来源。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ManualResearchRequest(Base):
    __tablename__ = "manual_research_request"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed','cancelled')", name="status"
        ),
        CheckConstraint(
            "budget_tokens > 0 AND reserved_tokens >= 0 AND settled_tokens >= 0", name="budget"
        ),
        CheckConstraint(
            "max_searches BETWEEN 1 AND 2 AND searches >= 0 AND external_calls >= 0", name="calls"
        ),
        CheckConstraint(
            'jsonb_array_length(capabilities) > 0 AND capabilities <@ \'["text","images"]\'::jsonb',
            name="capabilities",
        ),
    )
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), index=True)
    capabilities: Mapped[list] = mapped_column(JSONB)
    body_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    budget_tokens: Mapped[int] = mapped_column(Integer)
    reserved_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    settled_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_searches: Mapped[int] = mapped_column(Integer)
    searches: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    external_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
