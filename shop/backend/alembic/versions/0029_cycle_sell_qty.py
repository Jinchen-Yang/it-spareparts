"""维修循环投递按件数接收：qty 1–1000，并记下 schema_version。"""

import sqlalchemy as sa
from alembic import op

revision = "0029_cycle_sell_qty"
down_revision = "0028_cycle_sell"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_cycle_sell_delivery_qty", "cycle_sell_delivery", type_="check")
    op.create_check_constraint(
        "ck_cycle_sell_delivery_qty",
        "cycle_sell_delivery",
        "qty BETWEEN 1 AND 1000",
    )
    op.add_column(
        "cycle_sell_delivery",
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_cycle_sell_delivery_schema_version",
        "cycle_sell_delivery",
        "schema_version IN (1, 2)",
    )


def downgrade() -> None:
    # 存在 qty ≠ 1 的行时，恢复 qty = 1 会被数据库拒绝，整个降级回滚，不删流水。
    op.drop_constraint(
        "ck_cycle_sell_delivery_schema_version", "cycle_sell_delivery", type_="check"
    )
    op.drop_column("cycle_sell_delivery", "schema_version")
    op.drop_constraint("ck_cycle_sell_delivery_qty", "cycle_sell_delivery", type_="check")
    op.create_check_constraint(
        "ck_cycle_sell_delivery_qty",
        "cycle_sell_delivery",
        "qty = 1",
    )
