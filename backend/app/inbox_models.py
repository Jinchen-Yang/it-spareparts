"""共享图片收件箱与持久队列；收件箱图片尚不属于任何商品。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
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


def now():
    return datetime.now(UTC)


class ImageInbox(Base):
    __tablename__ = "image_inbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('receiving','ready','assigning','assigned','failed','deleted')",
            name="status",
        ),
        CheckConstraint("revision >= 0", name="revision"),
        CheckConstraint("client_order >= 0", name="client_order"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    upload_id: Mapped[UUID] = mapped_column(ForeignKey("upload_session.id"), unique=True)
    group_id: Mapped[UUID] = mapped_column(index=True)
    client_order: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(255))
    uploaded_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(16), default="receiving", index=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    durable_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256: Mapped[str | None] = mapped_column(String(64))
    source_etag: Mapped[str | None] = mapped_column(String(256))
    bytes: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    thumb_key: Mapped[str | None] = mapped_column(String(512))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recognition_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    recognition_status: Mapped[str] = mapped_column(String(16), default="pending")
    # 必须保持 JSON 数组以兼容旧版 list[RecognizedCandidate] 读取；识别品类
    # 与置信度挂在每个候选元素上（旧模型忽略额外字段），无候选时不保存品类。
    candidates: Mapped[list | dict] = mapped_column(JSONB, default=list)
    recognition_error: Mapped[str | None] = mapped_column(Text)
    claimed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    classified_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    target_pn_id: Mapped[UUID | None] = mapped_column(ForeignKey("pn.id"))
    image_id: Mapped[UUID | None] = mapped_column(ForeignKey("image.id"))
    assignment_key: Mapped[UUID | None] = mapped_column(unique=True)
    intake_payload: Mapped[dict] = mapped_column(JSONB)
    assignment_payload: Mapped[dict | None] = mapped_column(JSONB)
    is_defect: Mapped[bool] = mapped_column(Boolean, default=False)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class InboxJob(Base):
    __tablename__ = "inbox_job"
    __table_args__ = (
        UniqueConstraint("inbox_id", "kind"),
        CheckConstraint("kind IN ('receive','thumbnail','recognize','archive')", name="kind"),
        CheckConstraint(
            "status IN ('queued','running','waiting_cloud','done','failed','cancelled')",
            name="status",
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inbox_id: Mapped[UUID] = mapped_column(ForeignKey("image_inbox.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    lease_token: Mapped[UUID | None] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
