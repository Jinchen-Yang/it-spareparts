"""PN 图库的新模型，SN 不参与商品身份。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    cast,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from app.db import Base


def now_utc() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin', 'user')", name="role"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(16), default="user")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # 管理员逐人授予的历史采购价查看权限；role=admin 恒有权，不依赖该列。
    can_view_purchase: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AuthSession(Base):
    __tablename__ = "auth_session"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    user: Mapped[User] = relationship()


class PN(Base):
    __tablename__ = "pn"
    __table_args__ = (
        Index(
            "ix_pn_search_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "public.gin_trgm_ops"},
            postgresql_where=text("catalog_active AND merged_into_id IS NULL"),
        ),
        Index("ix_pn_ordered_pns", "ordered_pns", postgresql_using="gin"),
        # PG反射只返回列名、不反射索引collation；0021显式建C索引，迁移测试查pg_indexes。
        Index("ix_pn_norm_c_id", "pn_norm", "id"),
        # 0023 建：目录导入按 itsp_snapshot->>'part_id' 反查既有快照身份，部分表达式索引。
        Index(
            "ix_pn_itsp_snapshot_part",
            text("(itsp_snapshot->>'part_id')"),
            postgresql_where=text("(itsp_snapshot->>'status') = 'exact'"),
        ),
        CheckConstraint("source IN ('self', 'itsp')", name="source"),
        CheckConstraint(
            "fill_status IN ('pending','ai_filled','confirmed','needs_review')", name="fill_status"
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="confidence"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pn_norm: Mapped[str] = mapped_column(String(256), unique=True)
    pn_display: Mapped[str] = mapped_column(String(256))
    source: Mapped[str] = mapped_column(String(16), default="self")
    fill_status: Mapped[str] = mapped_column(String(24), default="pending")
    confidence: Mapped[float | None]
    category_major: Mapped[str] = mapped_column(String(100), default="")
    category_minor: Mapped[str] = mapped_column(String(100), default="")
    brand: Mapped[str] = mapped_column(String(100), default="")
    specs: Mapped[dict] = mapped_column(JSONB, default=dict)
    # JSONB读取为float会舍入长小数/极小正数；完整度用原十进制文本，不改业务JSON。
    # ORM只读表达式，无新增列。修改specs后随flush过期，重新读取持久值。
    specs_validation_text: Mapped[str] = column_property(cast(specs, Text))
    summary: Mapped[str] = mapped_column(Text, default="")
    manufacturer: Mapped[str] = mapped_column(String(100), default="", server_default="")
    catalog_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    catalog_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    ordered_pns: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    search_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    field_sources: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    source_conflicts: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    excel_descriptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    itsp_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    manual_catalog: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    ai_catalog: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    has_image: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ai_field_revisions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    merged_into_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"), index=True)
    next_image_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    gallery_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )
    skus: Mapped[list["SKU"]] = relationship(
        back_populates="pn", cascade="all, delete-orphan", order_by="SKU.grade.desc()"
    )
    images: Mapped[list["Image"]] = relationship(
        order_by="Image.sort_order, Image.created_at, Image.id"
    )


class SKU(Base):
    __tablename__ = "sku"
    __table_args__ = (
        UniqueConstraint("pn_id", "grade"),
        CheckConstraint("grade IN ('good', 'bad')", name="grade"),
        CheckConstraint("qty_on_hand >= 0", name="qty_nonnegative"),
        CheckConstraint(
            "desc_status IN ('pending','ai_filled','confirmed','needs_review')", name="desc_status"
        ),
        CheckConstraint(
            "desc_confidence IS NULL OR (desc_confidence >= 0 AND desc_confidence <= 1)",
            name="desc_confidence",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id", ondelete="CASCADE"), index=True)
    grade: Mapped[str] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    qty_on_hand: Mapped[int] = mapped_column(Integer, default=0)
    stock_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    desc_status: Mapped[str] = mapped_column(String(24), default="pending")
    desc_confidence: Mapped[float | None]
    pn: Mapped[PN] = relationship(back_populates="skus")


class Image(Base):
    __tablename__ = "image"
    __table_args__ = (
        UniqueConstraint("pn_id", "sha256"),
        UniqueConstraint("pn_id", "file_no", name="uq_image_pn_file_no"),
        CheckConstraint("file_no > 0", name="file_no"),
        CheckConstraint("status IN ('processing','gallery','candidate','deleted')", name="status"),
        CheckConstraint("source IN ('phone','upload','crawl','legacy')", name="source"),
        CheckConstraint(
            "thumbnail_status IN ('pending','ready','failed')", name="thumbnail_status"
        ),
        CheckConstraint("width > 0 AND height > 0 AND bytes > 0", name="dimensions"),
        CheckConstraint("sort_order >= 0", name="sort_order"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id", ondelete="CASCADE"), index=True)
    file_no: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(255))
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    oss_key: Mapped[str] = mapped_column(String(512), unique=True)
    thumb_key: Mapped[str | None] = mapped_column(String(512))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    source_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="gallery")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_defect: Mapped[bool] = mapped_column(Boolean, default=False)
    has_foreign_watermark: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    thumbnail_status: Mapped[str] = mapped_column(String(16), default="pending")
    uploaded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UploadSession(Base):
    __tablename__ = "upload_session"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    target_pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"))
    staging_key: Mapped[str] = mapped_column(String(512), unique=True)
    filename: Mapped[str] = mapped_column(String(255))
    bytes: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    consumed_image_id: Mapped[UUID | None] = mapped_column(ForeignKey("image.id"))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResumableUpload(Base):
    """只保存分片元数据；文件字节始终由浏览器直接上传 OSS。"""

    __tablename__ = "resumable_upload"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id"),
        CheckConstraint(
            "status IN ('initializing','uploading','completing','completed',"
            "'cancelling','cancelled','expired')",
            name="status",
        ),
        CheckConstraint("part_size = 1048576", name="part_size"),
    )

    upload_id: Mapped[UUID] = mapped_column(ForeignKey("upload_session.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    client_request_id: Mapped[UUID] = mapped_column()
    storage_upload_id: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16), default="initializing", index=True)
    part_size: Mapped[int] = mapped_column(Integer, default=1048576)
    parts: Mapped[list] = mapped_column(JSONB, default=list)
    operation_token: Mapped[UUID | None] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UploadIntent(Base):
    """先提交意图再执行云端复制；中断后按同一编号恢复，不产生无主对象。"""

    __tablename__ = "upload_intent"
    __table_args__ = (
        CheckConstraint("status IN ('prepared','done')", name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
    )

    upload_id: Mapped[UUID] = mapped_column(ForeignKey("upload_session.id"), primary_key=True)
    image_id: Mapped[UUID] = mapped_column(ForeignKey("image.id"), index=True)
    source_etag: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default="prepared", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))


class AgentJob(Base):
    __tablename__ = "agent_job"
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    retry_of_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_job.id"), unique=True)
    manual_request_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("manual_research_request.request_id"), unique=True
    )
    __table_args__ = (
        UniqueConstraint("kind", "image_id"),
        Index("ix_agent_job_pn_kind_created", "pn_id", "kind", "created_at"),
        CheckConstraint(
            "status IN ('queued','running','done','failed','cancelled','paused')", name="status"
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(32))
    pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id", ondelete="CASCADE"))
    image_id: Mapped[UUID | None] = mapped_column(ForeignKey("image.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, index=True
    )
    lease_token: Mapped[UUID | None]
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class BundleRequest(Base):
    __tablename__ = "bundle_request"
    __table_args__ = (
        CheckConstraint("grade IN ('good','bad')", name="grade"),
        CheckConstraint("gallery_revision >= 0", name="gallery_revision"),
        CheckConstraint("image_count > 0 AND total_bytes > 0", name="dimensions"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(
        ForeignKey("agent_job.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id", ondelete="CASCADE"), index=True)
    pn_display: Mapped[str] = mapped_column(String(256))
    grade: Mapped[str] = mapped_column(String(8))
    gallery_revision: Mapped[int] = mapped_column(Integer)
    watermark: Mapped[bool] = mapped_column(Boolean, default=False)
    watermark_text: Mapped[str] = mapped_column(Text, default="")
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    image_count: Mapped[int] = mapped_column(Integer)
    total_bytes: Mapped[int] = mapped_column(BigInteger)
    images: Mapped[list[dict]] = mapped_column(JSONB)
    archives: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[UUID]
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AgentRun(Base):
    __tablename__ = "agent_run"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt"),
        CheckConstraint(
            "status IN ('running','done','failed','expired','waiting_cloud')", name="status"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("agent_job.id", ondelete="CASCADE"), index=True)
    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id", ondelete="CASCADE"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="running")
    threshold: Mapped[float]
    pn_revision: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    models: Mapped[dict] = mapped_column(JSONB, default=dict)
    cost_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# 独立模块避免图片、数量账的模型相互混杂。
from app.ai_image_recovery_models import AiImageRecovery  # noqa: E402, F401
from app.alias_models import AliasMerge, PnMergeReservation  # noqa: E402, F401
from app.catalog_import_models import (  # noqa: E402, F401
    CatalogDeliveryReceipt,
    CatalogImportConflict,
    CatalogImportRun,
    CatalogImportState,
    CatalogPartLink,
)
from app.catalog_task_models import (  # noqa: E402, F401
    CatalogFieldAudit,
    CatalogQueueState,
    CatalogTask,
)
from app.cloud_service_models import CloudServiceState  # noqa: E402, F401
from app.collaboration_models import (  # noqa: E402, F401
    WorkbookCellOverride,
    WorkbookCollaboration,
    WorkbookEdit,
)
from app.cycle_sell_models import CycleSellDelivery, CycleSellListing, CycleSellSetting  # noqa: E402, F401
from app.inbox_models import ImageInbox, InboxJob  # noqa: E402, F401
from app.integration_models import IntegrationRequestLog  # noqa: E402, F401
from app.inventory_models import ImportBatch, ImportRow, StockTxn  # noqa: E402, F401
from app.manual_research_models import ManualResearchRequest  # noqa: E402, F401
from app.nocodb_bridge_models import NocoRowState, NocoSheet  # noqa: E402, F401
from app.pn_master_models import PnMasterSyncState  # noqa: E402, F401
from app.warehouse_models import WarehouseBinding, WarehouseOffer, WarehouseSku  # noqa: E402, F401
from app.xgj import order_models  # noqa: E402, F401
from app.xgj_batch_models import XgjListingBatch  # noqa: E402, F401
from app.xianguanjia_models import (  # noqa: E402, F401
    PnListingCategory,
    XgjPublishJob,
    XianguanjiaAuthorization,
    XianguanjiaCategory,
)
