"""按管理员与请求 ID 持久化批次回执，复用已有闲管家任务。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0037_listing_batches"
down_revision = "0036_warehouse"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.create_table(
        "xgj_listing_batch",
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("request_id", sa.UUID(), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("items", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_xgj_listing_batch_owner_created", "xgj_listing_batch", ["created_by", "created_at"]
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.drop_table("xgj_listing_batch")
