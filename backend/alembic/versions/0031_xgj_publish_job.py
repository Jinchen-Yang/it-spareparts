"""闲管家发件箱：事务内排队，独立 worker 事务外处理。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0031_xgj_publish_job"
down_revision = "0030_xgj_listing_groundwork"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "xgj_publish_job",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("listing_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["cycle_sell_listing.id"]),
        sa.Column("part_id", sa.BigInteger(), nullable=False),
        sa.Column("condition_bucket", sa.String(length=8), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("publish_way", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("result", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["confirmed_by"], ["users.id"]),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('queued','running','done','failed')", name="ck_xgj_publish_job_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_xgj_publish_job_attempts"),
        sa.CheckConstraint("publish_way IN (1, 3)", name="ck_xgj_publish_job_publish_way"),
        sa.CheckConstraint(
            "publish_way = 3 OR (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL)",
            name="ck_xgj_publish_job_confirm_required",
        ),
        sa.CheckConstraint("condition_bucket IN ('good','bad')", name="ck_xgj_publish_job_bucket"),
    )
    op.create_index("ix_xgj_publish_job_listing_id", "xgj_publish_job", ["listing_id"])
    op.create_index("ix_xgj_publish_job_status", "xgj_publish_job", ["status"])
    op.create_index("ix_xgj_publish_job_available_at", "xgj_publish_job", ["available_at"])


def downgrade() -> None:
    # 降级会丢弃发布任务历史。启用后优先使用关闭开关回退。
    op.drop_table("xgj_publish_job")
