"""NocoDB 独立投影的受信行列映射及同步提交快照。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017_nocodb_bridge"
down_revision = "0016_workbook_collaboration"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nocodb_sheet",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("archive_id", sa.Uuid(), sa.ForeignKey("workbook_archive.id"), nullable=False),
        sa.Column("sheet_name", sa.String(255), nullable=False),
        sa.Column("table_name", sa.String(64), nullable=False),
        sa.Column("columns", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("archive_id", "sheet_name"),
        sa.UniqueConstraint("table_name"),
    )
    op.create_index("ix_nocodb_sheet_archive_id", "nocodb_sheet", ["archive_id"])
    op.create_table(
        "nocodb_row_state",
        sa.Column("row_id", sa.Uuid(), sa.ForeignKey("workbook_archive_row.id"), primary_key=True),
        sa.Column("sheet_id", sa.Uuid(), sa.ForeignKey("nocodb_sheet.id"), nullable=False),
        sa.Column("accepted_cells", postgresql.JSONB(), nullable=False),
        sa.Column("accepted_text", postgresql.JSONB(), nullable=False),
        sa.Column("accepted_hash", sa.String(64), nullable=False),
        sa.Column("applied_revision", sa.Integer(), nullable=False),
        sa.Column("last_edit_id", sa.Uuid(), sa.ForeignKey("workbook_edit.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_nocodb_row_state_sheet_id", "nocodb_row_state", ["sheet_id"])


def downgrade():
    op.drop_table("nocodb_row_state")
    op.drop_table("nocodb_sheet")
