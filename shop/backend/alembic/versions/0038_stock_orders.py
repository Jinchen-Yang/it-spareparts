"""闲管家订单库存回执、重试与补查水位。"""

import sqlalchemy as sa
from alembic import op

revision = "0038_stock_orders"
down_revision = "0037_listing_batches"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "xgj_stock_order",
        sa.Column("shop", sa.String(128), primary_key=True),
        sa.Column("order_no", sa.String(64), primary_key=True),
        sa.Column("notice_time", sa.BigInteger(), nullable=False),
        sa.Column("notice_status", sa.Integer(), nullable=False),
        sa.Column("notice_refund", sa.Integer(), nullable=False),
        sa.Column("remote_time", sa.BigInteger()),
        sa.Column("order_status", sa.Integer()),
        sa.Column("refund_status", sa.Integer()),
        sa.Column("sku_id", sa.Uuid(), sa.ForeignKey("sku.id")),
        sa.Column("product_id", sa.String(64)),
        sa.Column("item_id", sa.String(64)),
        sa.Column("quantity", sa.Integer()),
        sa.Column("stock_status", sa.String(16), nullable=False),
        sa.Column("sync_status", sa.String(16), nullable=False),
        sa.Column("shortage", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(180)),
        sa.Column("pending_action", sa.String(16)),
        sa.Column("expected_version", sa.BigInteger()),
        sa.Column("reservation_receipt", sa.Uuid()),
        sa.Column("settlement_receipt", sa.Uuid()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Uuid()),
        sa.Column("wake_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "sync_status IN ('pending','done','review','ignored')", name="order_sync_status"
        ),
        sa.CheckConstraint(
            "stock_status IN ('none','reserved','shipped','cancelled')", name="order_stock_status"
        ),
        sa.CheckConstraint("quantity BETWEEN 1 AND 399960", name="order_quantity"),
        sa.CheckConstraint(
            "(pending_action IS NULL AND expected_version IS NULL) OR "
            "(pending_action IS NOT NULL AND pending_action IN ('reserve','release','ship') "
            "AND expected_version IS NOT NULL AND sku_id IS NOT NULL AND quantity IS NOT NULL)",
            name="order_intent",
        ),
    )
    op.create_index("ix_xgj_order_shortage", "xgj_stock_order", ["shortage", "sku_id"])
    op.create_index("ix_xgj_order_ready", "xgj_stock_order", ["shop", "sync_status", "wake_at"])
    op.create_index("ix_xgj_order_updated", "xgj_stock_order", ["shop", "updated_at", "order_no"])
    op.create_table(
        "xgj_order_cursor",
        sa.Column("shop", sa.String(128), primary_key=True),
        sa.Column("through", sa.BigInteger(), nullable=False),
    )


def downgrade():
    op.drop_table("xgj_order_cursor")
    op.drop_table("xgj_stock_order")
