"""完整工作簿留档及实收 PN 方向明细。"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_receipt_archive"
down_revision: str | Sequence[str] | None = "0009_import_skipped_rows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("import_batch", sa.Column("original_summary", postgresql.JSONB(), nullable=True))
    op.add_column(
        "import_batch",
        sa.Column("receipt_backfilled_at", sa.DateTime(timezone=True), nullable=True),
    )
    for name in ("ordered_pn", "received_pn"):
        op.add_column(
            "import_row", sa.Column(name, sa.String(256), server_default="", nullable=False)
        )
    op.add_column(
        "import_row",
        sa.Column("source_sheet", sa.String(100), server_default="备件明细", nullable=False),
    )
    op.drop_constraint(op.f("ck_stock_txn_kind"), "stock_txn", type_="check")
    op.create_check_constraint(
        op.f("ck_stock_txn_kind"),
        "stock_txn",
        "kind IN ('in','adjust','revert','opening','merge','reassign_out','reassign_in')",
    )
    op.create_table(
        "workbook_archive",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("file_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("sheets", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), sa.ForeignKey("import_batch.id"), unique=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('received','accepted','rejected')", name="status"),
    )
    op.create_table(
        "workbook_archive_row",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("archive_id", sa.Uuid(), sa.ForeignKey("workbook_archive.id"), nullable=False),
        sa.Column("sheet_name", sa.String(100), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("cells", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("archive_id", "sheet_name", "row_number"),
    )
    op.create_index("ix_workbook_archive_row_archive_id", "workbook_archive_row", ["archive_id"])


def downgrade() -> None:
    op.execute("LOCK TABLE workbook_archive, import_batch IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM workbook_archive)
        OR EXISTS (SELECT 1 FROM import_batch WHERE receipt_backfilled_at IS NOT NULL)
        THEN RAISE EXCEPTION '已有原始档案或重归属记录，不能降级删除审计数据'; END IF; END $$;""")
    op.drop_table("workbook_archive_row")
    op.drop_table("workbook_archive")
    op.drop_constraint(op.f("ck_stock_txn_kind"), "stock_txn", type_="check")
    op.create_check_constraint(
        op.f("ck_stock_txn_kind"), "stock_txn", "kind IN ('in','adjust','revert','opening','merge')"
    )
    for name in ("ordered_pn", "received_pn", "source_sheet"):
        op.drop_column("import_row", name)
    op.drop_column("import_batch", "original_summary")
    op.drop_column("import_batch", "receipt_backfilled_at")
