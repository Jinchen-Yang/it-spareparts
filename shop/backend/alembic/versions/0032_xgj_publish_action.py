"""闲管家发件箱动作列：publish 之外支持 delist（下架）。"""

import sqlalchemy as sa
from alembic import op

revision = "0032_xgj_publish_action"
down_revision = "0031_xgj_publish_job"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "xgj_publish_job",
        sa.Column("action", sa.String(length=8), nullable=False, server_default="publish"),
    )
    op.create_check_constraint(
        "ck_xgj_publish_job_action", "xgj_publish_job", "action IN ('publish','delist')"
    )


def downgrade() -> None:
    # 存在 action='delist' 的行时删除该列会丢下架历史；先人工清空 delist 行再降级。
    op.drop_constraint("ck_xgj_publish_job_action", "xgj_publish_job", type_="check")
    op.drop_column("xgj_publish_job", "action")
