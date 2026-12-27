"""PN 主数据增量同步：只新增单行水位表，不改商品、目录映射或图片结构。

downgrade 只删除本表；同步写入的 pn.itsp_snapshot 是普通业务快照，保留可读。
"""

import sqlalchemy as sa
from alembic import op

revision = "0025_pn_master_sync"
down_revision = "0024_gallery_integration"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "pn_master_sync_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cursor", sa.Text()),
        sa.Column("cursor_updated_at", sa.DateTime(timezone=True)),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.CheckConstraint("id = 1", name="single_row"),
    )


def downgrade():
    op.drop_table("pn_master_sync_state")
