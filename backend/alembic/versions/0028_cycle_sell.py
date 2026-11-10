"""维修循环入库：投递账、可买合帖、可填写的经办人。"""

import sqlalchemy as sa
from alembic import op

revision = "0028_cycle_sell"
down_revision = "0027_catalog_delivery_receipt"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cycle_sell_setting",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("operator_user_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["operator_user_id"], ["users.id"]),
        sa.CheckConstraint("id = 1", name="ck_cycle_sell_setting_singleton"),
    )
    op.create_table(
        "cycle_sell_delivery",
        sa.Column("delivery_id", sa.UUID(), primary_key=True),
        sa.Column("unit_id", sa.BigInteger(), nullable=False),
        sa.Column("part_id", sa.BigInteger(), nullable=False),
        sa.Column("condition_bucket", sa.String(8), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("stock_applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("block_code", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("condition_bucket IN ('good','bad')", name="ck_cycle_sell_delivery_bucket"),
        sa.CheckConstraint("qty = 1", name="ck_cycle_sell_delivery_qty"),
        sa.CheckConstraint("status IN ('applied','blocked','conflict')", name="ck_cycle_sell_delivery_status"),
    )
    op.create_table(
        "cycle_sell_listing",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("part_id", sa.BigInteger(), nullable=False),
        sa.Column("condition_bucket", sa.String(8), nullable=False),
        sa.Column("pn_id", sa.UUID(), nullable=False),
        sa.Column("sku_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="buyable"),
        sa.Column("list_price_cents", sa.Integer(), nullable=True),
        sa.Column("publish_status", sa.String(16), nullable=False, server_default="held"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["pn_id"], ["pn.id"]),
        sa.ForeignKeyConstraint(["sku_id"], ["sku.id"]),
        sa.UniqueConstraint("part_id", "condition_bucket", name="uq_cycle_sell_listing_identity"),
        sa.CheckConstraint("condition_bucket IN ('good','bad')", name="ck_cycle_sell_listing_bucket"),
        sa.CheckConstraint("status IN ('buyable')", name="ck_cycle_sell_listing_status"),
        sa.CheckConstraint("list_price_cents IS NULL OR list_price_cents >= 0", name="ck_cycle_sell_listing_price"),
    )


def downgrade():
    op.drop_table("cycle_sell_listing")
    op.drop_table("cycle_sell_delivery")
    op.drop_table("cycle_sell_setting")
