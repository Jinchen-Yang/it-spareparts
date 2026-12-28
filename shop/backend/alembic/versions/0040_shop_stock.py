"""Shop 单库管理库位、SN、占用与过账流水。已接入旧仓者不猜测库位。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0040_shop_stock"
down_revision = "0039_warehouse_guards"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.add_column(
        "warehouse_binding",
        sa.Column("local_stock", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "warehouse_position",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("pn_id", sa.UUID(), sa.ForeignKey("warehouse_binding.pn_id"), nullable=False),
        sa.Column("sku_id", sa.UUID(), sa.ForeignKey("warehouse_sku.sku_id"), nullable=False),
        sa.Column("location", sa.String(80), nullable=False),
        sa.Column("serial", sa.String(100)),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "quantity >= reserved AND reserved >= 0 AND (serial IS NULL OR quantity IN (0, 1))"
            " AND (location <> 'HOLD' OR reserved = 0)",
            name="quantity",
        ),
    )
    op.create_index("ix_warehouse_position_sku_id", "warehouse_position", ["sku_id"])
    op.create_index(
        "uq_warehouse_position_serial",
        "warehouse_position",
        ["pn_id", "serial"],
        unique=True,
        postgresql_where=sa.text("serial IS NOT NULL"),
    )
    op.create_index(
        "uq_warehouse_position_bin",
        "warehouse_position",
        ["sku_id", "location"],
        unique=True,
        postgresql_where=sa.text("serial IS NULL"),
    )
    op.create_table(
        "warehouse_reservation",
        sa.Column("id", sa.String(160), primary_key=True),
        sa.Column("sku_id", sa.UUID(), sa.ForeignKey("warehouse_sku.sku_id"), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("allocation", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("state IN ('reserved','released','shipped')", name="state"),
        sa.CheckConstraint("quantity > 0", name="positive"),
    )
    op.create_index("ix_warehouse_reservation_sku_id", "warehouse_reservation", ["sku_id"])
    op.create_table(
        "warehouse_receipt",
        sa.Column("request_id", sa.UUID(), primary_key=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "warehouse_movement",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "request_id", sa.UUID(), sa.ForeignKey("warehouse_receipt.request_id"), nullable=False
        ),
        sa.Column("sku_id", sa.UUID(), sa.ForeignKey("warehouse_sku.sku_id"), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_warehouse_movement_sku_id_id", "warehouse_movement", ["sku_id", "id"])
    op.create_index("ix_warehouse_movement_request_id", "warehouse_movement", ["request_id"])
    op.execute("""
        CREATE FUNCTION shop_stock_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('shop.inventree', true) IS DISTINCT FROM 'on'
               OR TG_OP='DELETE' OR (TG_OP='UPDATE' AND
                    TG_TABLE_NAME IN ('warehouse_receipt','warehouse_movement')) THEN
                RAISE EXCEPTION '仅可从库房入口过账，流水和回执不可覆盖' USING ERRCODE='23514';
            END IF;
            IF TG_TABLE_NAME = 'warehouse_position' THEN
                IF TG_OP='UPDATE' AND (
                    OLD.id<>NEW.id OR OLD.pn_id<>NEW.pn_id OR OLD.serial IS DISTINCT FROM NEW.serial
                    OR (OLD.reserved>0 AND (OLD.location<>NEW.location OR OLD.sku_id<>NEW.sku_id))
                ) THEN
                    RAISE EXCEPTION '不能改写实物身份或移动占用件' USING ERRCODE='23514';
                END IF;
                IF NOT EXISTS(
                    SELECT FROM sku s JOIN warehouse_binding b ON b.pn_id=s.pn_id
                    WHERE s.id=NEW.sku_id AND b.pn_id=NEW.pn_id
                    AND b.local_stock AND b.completed AND b.tracked=(NEW.serial IS NOT NULL)
                ) THEN
                    RAISE EXCEPTION '库位记录与 PN 绑定不一致' USING ERRCODE='23514';
                END IF;
            ELSIF TG_TABLE_NAME = 'warehouse_reservation' THEN
                IF TG_OP='INSERT' THEN
                    IF NEW.state<>'reserved' OR NOT EXISTS(
                        SELECT FROM sku s JOIN warehouse_binding b ON b.pn_id=s.pn_id
                        WHERE s.id=NEW.sku_id AND b.local_stock AND b.completed
                    ) THEN
                        RAISE EXCEPTION '订单占用与库房绑定不一致' USING ERRCODE='23514';
                    END IF;
                ELSIF OLD.state<>'reserved' OR NEW.state NOT IN ('shipped','released')
                      OR (to_jsonb(OLD)-'state')<>(to_jsonb(NEW)-'state') THEN
                    RAISE EXCEPTION '订单占用只能原单发货或释放一次' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    for table in (
        "warehouse_position",
        "warehouse_reservation",
        "warehouse_receipt",
        "warehouse_movement",
    ):
        op.execute(f"""
            CREATE TRIGGER shop_stock_guard BEFORE INSERT OR UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION shop_stock_guard()
        """)


def downgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM warehouse_binding WHERE local_stock)
               OR EXISTS (SELECT FROM warehouse_receipt) THEN
                RAISE EXCEPTION '已有商城库房实物或回执，禁止直接降级';
            END IF;
        END $$
    """)
    for table in (
        "warehouse_movement",
        "warehouse_receipt",
        "warehouse_reservation",
        "warehouse_position",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION shop_stock_guard()")
    op.drop_column("warehouse_binding", "local_stock")
