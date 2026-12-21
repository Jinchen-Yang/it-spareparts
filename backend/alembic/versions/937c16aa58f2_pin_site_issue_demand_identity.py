"""Preserve number-only issue references before WBDD renumbering or reassignment."""

import sqlalchemy as sa

from alembic import op


revision = "937c16aa58f2"
down_revision = "c9710ae522b4"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "maintenance_site_issue_line",
        sa.Column("demand_link_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # 旧单号可能复用，WBDD 明细也可能重挂。保留原证据，不据此倒推原单头。
    op.execute("""
        UPDATE maintenance_site_issue_line l
           SET demand_link_pending = true
          FROM maintenance_site_issue h
         WHERE h.issue_id = l.issue_id AND h.normalized_status IN ('confirmed', 'corrected')
           AND l.is_active AND l.delivery_line_id IS NULL
           AND nullif(btrim(l.source_order_id), '') IS NULL
           AND nullif(btrim(l.demand_order_no), '') IS NOT NULL
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE maintenance_site_issue_line IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM maintenance_site_issue_line WHERE demand_link_pending AND is_active) THEN
            RAISE EXCEPTION 'downgrade refused: unresolved issue references must be reviewed first';
        END IF;
    END $$""")
    op.drop_column("maintenance_site_issue_line", "demand_link_pending")
