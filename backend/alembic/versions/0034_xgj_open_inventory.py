"""Allow official storefront listings for SKUs without an upstream part ID."""

import sqlalchemy as sa
from alembic import op

revision = "0034_xgj_open_inventory"
down_revision = "0033_category_leaf_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("cycle_sell_listing", "part_id", nullable=True)
    op.alter_column("xgj_publish_job", "part_id", nullable=True)
    op.create_index(
        "uq_cycle_sell_open_sku",
        "cycle_sell_listing",
        ["sku_id"],
        unique=True,
        postgresql_where=sa.text("part_id IS NULL"),
    )


def downgrade() -> None:
    # SET NOT NULL refuses rollback if official listings or their audit jobs exist.
    op.alter_column("xgj_publish_job", "part_id", nullable=False)
    op.alter_column("cycle_sell_listing", "part_id", nullable=False)
    op.drop_index("uq_cycle_sell_open_sku", table_name="cycle_sell_listing")
