"""每次合并日志的最新成本重算版本；撤销会取代原版本。"""
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models._types import TZDateTime


class GovernanceRecomputeJob(Base):
    __tablename__ = "governance_recompute_job"

    merge_log_id: Mapped[int] = mapped_column(ForeignKey("product_merge_logs.id"), primary_key=True)
    version: Mapped[int]
    operation: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))
    attempts: Mapped[int]
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())

    __table_args__ = (
        CheckConstraint("version > 0 AND attempts >= 0", name="ck_governance_recompute_version"),
        CheckConstraint("operation IN ('merge','unmerge')", name="ck_governance_recompute_operation"),
        CheckConstraint("status IN ('pending','running','succeeded','failed','skipped')",
                        name="ck_governance_recompute_status"),
        Index("ix_governance_recompute_ready", "merge_log_id",
              postgresql_where=text("status IN ('pending', 'running')")),
    )
