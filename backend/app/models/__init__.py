"""PN 图库的新模型，SN 不参与商品身份。"""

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
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
    summary: Mapped[str] = mapped_column(Text, default="")
    has_image: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )
    skus: Mapped[list["SKU"]] = relationship(
        back_populates="pn", cascade="all, delete-orphan", order_by="SKU.grade.desc()"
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
    desc_status: Mapped[str] = mapped_column(String(24), default="pending")
    desc_confidence: Mapped[float | None]
    pn: Mapped[PN] = relationship(back_populates="skus")
