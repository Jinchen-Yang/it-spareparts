"""复用闲管家授权表及订单收件箱，老订单的金额保持未知。"""

import sqlalchemy as sa
from alembic import op

revision = "0041_xgj_shops_sales"
down_revision = "0040_shop_stock"
branch_labels = None
depends_on = None

AMOUNTS = (
    "unit_price_cents",
    "paid_cents",
    "total_cents",
    "refund_cents",
    "express_cents",
    "paid_at",
)
AUTH = "xianguanjia_authorization"
ORDERS = "xgj_stock_order"


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.add_column(
        "xianguanjia_category",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(AUTH, sa.Column("shop_login", sa.String(128)))
    op.add_column(AUTH, sa.Column("identity_digest", sa.String(64)))
    op.add_column(AUTH, sa.Column("valid_until", sa.BigInteger()))
    op.create_unique_constraint("uq_xgj_shop_login", AUTH, ["shop_login"])
    # 已经存在的单店回执、预占和发送中命令必须保持原始业务键及原始请求体。
    op.add_column(
        ORDERS,
        sa.Column("legacy_receipt_key", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.alter_column(ORDERS, "legacy_receipt_key", server_default=sa.false())
    for name in AMOUNTS:
        op.add_column(ORDERS, sa.Column(name, sa.BigInteger()))
    op.create_index("ix_xgj_sold_sku", ORDERS, ["sku_id", "paid_at"])


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM xgj_stock_order WHERE NOT legacy_receipt_key
                     AND (stock_status='reserved' OR pending_action IS NOT NULL)) THEN
            RAISE EXCEPTION '仍有多店订单占用或未确认的库存命令，暂停降级';
          END IF;
        END $$;
    """)
    op.drop_column(ORDERS, "legacy_receipt_key")
    op.drop_column("xianguanjia_category", "active")
    op.drop_index("ix_xgj_sold_sku", table_name=ORDERS)
    for name in reversed(AMOUNTS):
        op.drop_column(ORDERS, name)
    op.drop_constraint("uq_xgj_shop_login", AUTH, type_="unique")
    for name in ("valid_until", "identity_digest", "shop_login"):
        op.drop_column(AUTH, name)
