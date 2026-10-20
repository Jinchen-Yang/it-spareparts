"""用户表增加采购价查看授权布尔列；管理员逐人授予并写审计。"""

import sqlalchemy as sa
from alembic import op

revision = "0022_purchase_price_grant"
down_revision = "0021_nocodb_incremental"
branch_labels = None
depends_on = None


def upgrade():
    # ADD/DROP COLUMN 需要 users 的 ACCESS EXCLUSIVE 锁，会被持有外键 FOR KEY SHARE
    # 的业务事务阻塞；设 lock_timeout 让它以 55P03 快速失败，而不是等到 5s
    # statement_timeout 或排队阻塞后续请求。
    op.execute("SET LOCAL lock_timeout='3s'")
    op.add_column(
        "users",
        sa.Column("can_view_purchase", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade():
    # ADD/DROP COLUMN 需要 users 的 ACCESS EXCLUSIVE 锁，会被持有外键 FOR KEY SHARE
    # 的业务事务阻塞；设 lock_timeout 让它以 55P03 快速失败，而不是等到 5s
    # statement_timeout 或排队阻塞后续请求。
    op.execute("SET LOCAL lock_timeout='3s'")
    # 降级丢弃授权标志，语义回到 0021 的“仅管理员可见采购价”；
    # 与 0020/0021 不同，这里没有需要守卫的业务数据，可直接回退。
    op.drop_column("users", "can_view_purchase")
