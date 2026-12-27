"""拆分增量与全量目录水位，保留旧 worker 的安全续点。"""

import sqlalchemy as sa
from alembic import op

revision = "0035_catalog_watermarks"
down_revision = "0034_xgj_open_inventory"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.add_column("catalog_import_state", sa.Column("incremental_cursor", sa.Text()))
    op.add_column("catalog_import_state", sa.Column(
        "full_generation", sa.Integer(), nullable=False, server_default="0",
    ))
    # 旧游标可能处于全扫中途，不能猜测其已完成或跳到当前时间。
    # 两路从最后已提交的位置接续；首次可能重放，绝不跳过尚未读取的行。
    op.execute("UPDATE catalog_import_state SET incremental_cursor=cursor")


def downgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    # cursor 一直是旧协议的完整续点：全扫进行中时为全扫位置，完成时为尾点。
    # 不把增量尾点复制过去，否则旧 worker 会把未完成全扫误判成已完成。
    op.drop_column("catalog_import_state", "full_generation")
    op.drop_column("catalog_import_state", "incremental_cursor")
