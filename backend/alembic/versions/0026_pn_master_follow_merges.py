"""PN 主数据合并跟随：新增墓碑冲突表；不改商品、映射或库存结构。

downgrade 只删除本表；已跟随的 shop 合并是普通业务行，保留可读。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026_pn_master_follow_merges"
down_revision = "0025_pn_master_sync"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "pn_master_merge_conflict",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("source_part_id", sa.BigInteger(), nullable=False),
        sa.Column("target_part_id", sa.BigInteger(), nullable=False),
        sa.Column("pn_id", sa.UUID(), sa.ForeignKey("pn.id")),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('open','resolved')", name="status"),
        sa.UniqueConstraint(
            "source_part_id", "target_part_id", name="uq_pn_master_merge_conflict_direction"
        ),
    )


def downgrade():
    op.drop_table("pn_master_merge_conflict")
