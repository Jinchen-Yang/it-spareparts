"""PN 主数据增量同步的单行水位；与目录导入水位分开，互不推进。"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PnMasterSyncState(Base):
    """单行状态：cursor 为 itsp 返回的 next_cursor，cursor_updated_at 用于回退重叠窗口。"""

    __tablename__ = "pn_master_sync_state"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    cursor: Mapped[str | None] = mapped_column(Text)
    cursor_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class PnMasterMergeConflict(Base):
    """itsp 合并墓碑无法自动跟随时的冲突明细；同一方向重复出现只刷新时间。"""

    __tablename__ = "pn_master_merge_conflict"
    __table_args__ = (
        CheckConstraint("status IN ('open','resolved')", name="status"),
        UniqueConstraint(
            "source_part_id", "target_part_id", name="uq_pn_master_merge_conflict_direction"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_part_id: Mapped[int] = mapped_column(BigInteger)
    target_part_id: Mapped[int] = mapped_column(BigInteger)
    pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"))
    kind: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
