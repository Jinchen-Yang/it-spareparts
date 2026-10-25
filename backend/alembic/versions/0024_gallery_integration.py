"""itsp 图库开放接口：只新增写请求幂等留档表，不改商品与目录映射结构。

request_id 是跨系统幂等键，也是唯一主键；成功响应与业务写入同事务落库。
downgrade 只删除本表，pn／catalog_part_link／图片与上传会话全部保留。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024_gallery_integration"
down_revision = "0023_catalog_import"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "integration_request_log",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_system", sa.String(16), nullable=False),
        sa.Column("actor_user", sa.String(64), nullable=False),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column(
            "response_json", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )


def downgrade():
    op.drop_table("integration_request_log")
