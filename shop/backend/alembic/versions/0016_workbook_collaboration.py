"""原始 Excel 协作覆盖、预览和逐次可追溯重归属。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016_workbook_collaboration"
down_revision = "0015_ai_image_recovery"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workbook_collaboration",
        sa.Column("archive_id", sa.Uuid(), sa.ForeignKey("workbook_archive.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 0", name="revision"),
    )
    op.create_table(
        "workbook_edit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("archive_id", sa.Uuid(), sa.ForeignKey("workbook_archive.id"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expected_revision", sa.Integer(), nullable=False),
        sa.Column("applied_revision", sa.Integer()),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changes", postgresql.JSONB(), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('previewed','applied')", name="status"),
    )
    op.create_index("ix_workbook_edit_archive_id", "workbook_edit", ["archive_id"])
    op.create_table(
        "workbook_cell_override",
        sa.Column("row_id", sa.Uuid(), sa.ForeignKey("workbook_archive_row.id"), primary_key=True),
        sa.Column("column_number", sa.Integer(), primary_key=True),
        sa.Column("value", postgresql.JSONB(none_as_null=False), nullable=False),
        sa.Column("edit_id", sa.Uuid(), sa.ForeignKey("workbook_edit.id"), nullable=False),
        sa.CheckConstraint("column_number BETWEEN 1 AND 64", name="column"),
    )
    # 同一原行可反复校正；其他入库/撤销流水仍严格只记一次。
    op.drop_constraint("uq_stock_txn_batch_id", "stock_txn", type_="unique")
    op.create_index(
        "uq_stock_txn_batch_row_kind_once",
        "stock_txn",
        ["batch_id", "row_number", "kind"],
        unique=True,
        postgresql_where=sa.text("kind NOT IN ('reassign_out','reassign_in')"),
    )


def downgrade():
    # 多次重归属后强行退回旧约束会丢历史，数据库应拒绝这种不兼容回退。
    op.drop_index("uq_stock_txn_batch_row_kind_once", table_name="stock_txn")
    op.create_unique_constraint(
        "uq_stock_txn_batch_id", "stock_txn", ["batch_id", "row_number", "kind"]
    )
    op.drop_table("workbook_cell_override")
    op.drop_table("workbook_edit")
    op.drop_table("workbook_collaboration")
