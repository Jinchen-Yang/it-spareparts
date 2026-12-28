"""D-36 目录导入：主数据库 part 映射、冲突、水位与运行记录；不动商品身份规则。"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CatalogPartLink(Base):
    """商城 PN 与主数据库 part 的身份映射；pn_id 唯一，一个 PN 至多映射一个 part。"""

    __tablename__ = "catalog_part_link"
    __table_args__ = (
        CheckConstraint("status IN ('active','merged')", name="status"),
        Index(
            "uq_catalog_part_link_pn_id",
            "pn_id",
            unique=True,
            postgresql_where=text("pn_id IS NOT NULL"),
        ),
        Index("ix_catalog_part_link_target", "source_namespace", "merged_into_part_id"),
    )

    source_namespace: Mapped[str] = mapped_column(String(16), primary_key=True)
    part_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"))
    pn_std: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16))
    merged_into_part_id: Mapped[int | None] = mapped_column(BigInteger)
    upstream_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CatalogImportConflict(Base):
    """导入跳过行按（来源，part，类别）留档；处理干净后自动置 resolved。"""

    __tablename__ = "catalog_import_conflict"
    __table_args__ = (
        CheckConstraint("status IN ('open','resolved')", name="status"),
        UniqueConstraint(
            "source_namespace", "part_id", "kind", name="uq_catalog_import_conflict_identity"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_namespace: Mapped[str] = mapped_column(String(16), index=True)
    part_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(32))
    pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"), index=True)
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CatalogImportState(Base):
    """独立增量水位与全量进度；cursor 保留旧 worker 可安全接续的全量位置。"""

    __tablename__ = "catalog_import_state"

    source_namespace: Mapped[str] = mapped_column(String(16), primary_key=True)
    cursor: Mapped[str | None] = mapped_column(Text)
    incremental_cursor: Mapped[str | None] = mapped_column(Text)
    full_generation: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    full_pass_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_full_pass_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogImportRun(Base):
    """每次导入运行的页数与各类计数；供验收和 --report 汇总，不写任何凭据。"""

    __tablename__ = "catalog_import_run"
    __table_args__ = (
        CheckConstraint("status IN ('running','completed','failed')", name="status"),
        CheckConstraint("mode IN ('full','incremental')", name="mode"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_namespace: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="running")
    pages: Mapped[int] = mapped_column(Integer, default=0)
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    bound_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, default=0)
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0)
    tombstone_count: Mapped[int] = mapped_column(Integer, default=0)
    deactivated_count: Mapped[int] = mapped_column(Integer, default=0)
    conflict_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogDeliveryReceipt(Base):
    """单身份通知回执；与目录应用同事务提交，UUID 重放不能改变目标身份。"""

    __tablename__ = "catalog_delivery_receipt"
    __table_args__ = (
        CheckConstraint("part_id > 0", name="positive_part_id"),
        CheckConstraint("status IN ('applied','unchanged','conflict')", name="status"),
    )

    delivery_id: Mapped[UUID] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    upstream_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
