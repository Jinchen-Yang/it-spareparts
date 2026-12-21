"""Keep reviewed warehouse issue allocation separate from immutable CKD provenance."""

import sqlalchemy as sa

from alembic import op


revision = "78dbf1c1a544"
down_revision = "937c16aa58f2"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "maintenance_site_issue_line", sa.Column("warehouse_demand_order_id", sa.String(64), nullable=True)
    )
    op.create_check_constraint(
        "ck_site_issue_warehouse_demand_link", "maintenance_site_issue_line",
        "warehouse_demand_order_id IS NULL OR "
        "(delivery_line_id IS NOT NULL AND btrim(warehouse_demand_order_id) <> '' "
        "AND (demand_order_no IS NULL OR btrim(demand_order_no) <> ''))",
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE maintenance_site_issue_line IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM maintenance_site_issue_line WHERE warehouse_demand_order_id IS NOT NULL) THEN
            RAISE EXCEPTION 'downgrade refused: reviewed warehouse allocations exist';
        END IF;
    END $$""")
    op.drop_constraint("ck_site_issue_warehouse_demand_link", "maintenance_site_issue_line", type_="check")
    op.drop_column("maintenance_site_issue_line", "warehouse_demand_order_id")
