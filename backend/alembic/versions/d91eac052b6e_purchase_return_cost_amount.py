"""保留仓单直采直退的单头成本快照。"""

import sqlalchemy as sa
from alembic import op

revision = "d91eac052b6e"
down_revision = "e27a94d6b318"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("warehouse_analytics_document", sa.Column("return_cost_amount", sa.Numeric(14, 2)))
    op.add_column("warehouse_analytics_document", sa.Column("return_cost_observed_at", sa.DateTime()))


def downgrade() -> None:
    op.drop_column("warehouse_analytics_document", "return_cost_observed_at")
    op.drop_column("warehouse_analytics_document", "return_cost_amount")
