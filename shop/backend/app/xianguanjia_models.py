"""闲管家店铺授权、可发布类目快照、PN 类目映射与发布任务。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now_utc() -> datetime:
    return datetime.now(UTC)


class XianguanjiaAuthorization(Base):
    """闲管家店铺授权（authorize_id）登记。

    归属政策未拍板：员工个人号（user_id 指向员工）与公司主体号多人代管
    （user_id 为空）都留口子；一条授权归属多人或多号的操作关系不在本表表达。
    """

    __tablename__ = "xianguanjia_authorization"
    __table_args__ = (
        CheckConstraint("status IN ('active','disabled')", name="ck_xgj_authorization_status"),
        UniqueConstraint("shop_login", name="uq_xgj_shop_login"),
        UniqueConstraint("authorize_id", name="uq_xgj_authorization_authorize_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    authorize_id: Mapped[int] = mapped_column(BigInteger)
    shop_login: Mapped[str | None] = mapped_column(String(128))
    identity_digest: Mapped[str | None] = mapped_column(String(64))
    is_pro: Mapped[bool | None] = mapped_column(Boolean)
    valid_until: Mapped[int | None] = mapped_column(BigInteger)
    shop_name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class XianguanjiaCategory(Base):
    """闲鱼类目快照：叶子以 (category_id, channel_cat_id) 复合键唯一。

    实测多个叶子共享同一 category_id（如硬盘/内存/CPU 同为 50025387 电脑硬件
    及周边），save 契约两字段必须取自同一叶子，见迁移 0033。
    """

    __tablename__ = "xianguanjia_category"

    category_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_cat_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    parent_id: Mapped[int | None] = mapped_column(BigInteger)
    raw: Mapped[dict] = mapped_column(JSONB, default=dict)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PnListingCategory(Base):
    """商品（PN）到闲鱼类目的映射。

    一个 PN 一个类目、好坏件共用——这是待验假设（闲管家分类与成色是否独立
    字段、坏件是否需「拆机件」类目模板，未见官方字段规范）；若将来需分好坏
    拆分，迁移映射行即可。
    """

    __tablename__ = "pn_listing_category"
    __table_args__ = (
        ForeignKeyConstraint(
            ["category_id", "channel_cat_id"],
            ["xianguanjia_category.category_id", "xianguanjia_category.channel_cat_id"],
            name="fk_pn_listing_category_category_xianguanjia_category",
        ),
        CheckConstraint("source IN ('manual','ai','rule')", name="ck_pn_listing_category_source"),
    )

    pn_id: Mapped[UUID] = mapped_column(ForeignKey("pn.id"), primary_key=True)
    category_id: Mapped[int] = mapped_column(BigInteger, index=True)
    # 叶子 hash：与 category_id 成对（同一 cid 有多个叶子）；空串=未落叶子
    channel_cat_id: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(16), default="manual")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class XgjPublishJob(Base):
    """闲管家操作发件箱，保留旧路由任务和官方开放平台任务。

    真发布记录要求管理员确认。开放平台 worker 只领取标记为官方路由的任务。
    """

    __tablename__ = "xgj_publish_job"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_xgj_publish_job_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_xgj_publish_job_attempts"),
        CheckConstraint("publish_way IN (1, 3)", name="ck_xgj_publish_job_publish_way"),
        CheckConstraint(
            "publish_way = 3 OR (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL)",
            name="ck_xgj_publish_job_confirm_required",
        ),
        CheckConstraint("condition_bucket IN ('good','bad')", name="ck_xgj_publish_job_bucket"),
        CheckConstraint("action IN ('publish','delist')", name="ck_xgj_publish_job_action"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    listing_id: Mapped[UUID] = mapped_column(
        ForeignKey("cycle_sell_listing.id"), index=True
    )
    part_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(8), default="publish", server_default="publish")
    condition_bucket: Mapped[str] = mapped_column(String(8))
    request: Mapped[dict] = mapped_column(JSONB)
    publish_way: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, index=True
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
