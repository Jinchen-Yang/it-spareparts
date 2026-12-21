"""Record explicitly confirmed return types without guessing from condition."""

import sqlalchemy as sa

from alembic import op

revision = "c9710ae522b4"
down_revision = "cf821e96dba4"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "maintenance_rkd_return_line", sa.Column("return_type", sa.String(16), nullable=True)
    )
    op.create_check_constraint(
        "ck_maintenance_rkd_return_type",
        "maintenance_rkd_return_line",
        "return_type IN ('unused', 'replaced')",
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE maintenance_rkd_return_line IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM maintenance_rkd_return_line WHERE return_type IS NOT NULL) THEN
        RAISE EXCEPTION 'downgrade refused: confirmed return types exist; export and review first';
      END IF;
    END $$""")
    op.drop_constraint(
        "ck_maintenance_rkd_return_type", "maintenance_rkd_return_line", type_="check"
    )
    op.drop_column("maintenance_rkd_return_line", "return_type")
