"""商城只存绑定、可重建的余额投影，以及分 SKU 运营资料。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0036_warehouse"
down_revision = "0035_catalog_watermarks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.create_table(
        "warehouse_binding",
        sa.Column("pn_id", sa.UUID(), sa.ForeignKey("pn.id"), primary_key=True),
        sa.Column("request_id", sa.UUID(), nullable=False, unique=True),
        sa.Column("tracked", sa.Boolean(), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
    )
    op.create_table(
        "warehouse_sku",
        sa.Column("sku_id", sa.UUID(), sa.ForeignKey("sku.id"), primary_key=True),
        sa.Column("tracked", sa.Boolean(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("on_hand", sa.Integer(), nullable=False),
        sa.Column("available", sa.Integer(), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "version >= 0 AND available >= 0 AND reserved >= 0 AND available + reserved <= on_hand",
            name="balances",
        ),
    )
    op.create_table(
        "warehouse_offer",
        sa.Column("sku_id", sa.UUID(), sa.ForeignKey("sku.id"), primary_key=True),
        sa.Column("price_cents", sa.Integer()),
        sa.Column("image_ids", postgresql.JSONB(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.UUID(), sa.ForeignKey("users.id"), nullable=False),
        sa.CheckConstraint("price_cents BETWEEN 1 AND 100000000", name="price"),
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.drop_table("warehouse_offer")
    op.drop_table("warehouse_sku")
    op.drop_table("warehouse_binding")
