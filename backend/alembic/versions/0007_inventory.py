"""库存账与模板适配基础

迁移编号：0007_inventory
上一步：0004_cloud_image_intents
创建时间：2026-10-11 07:25:44.670802
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_inventory"
down_revision: str | Sequence[str] | None = "0004_cloud_image_intents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 本迁移由元数据生成并审阅。
    op.create_table(
        "import_batch",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("adapter_version", sa.String(length=100), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('previewed','applied','reverted')", name=op.f("ck_import_batch_status")
        ),
        sa.CheckConstraint("rows > 0", name=op.f("ck_import_batch_rows_positive")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_import_batch_created_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_batch")),
        sa.UniqueConstraint("file_sha256", name=op.f("uq_import_batch_file_sha256")),
    )
    op.create_table(
        "import_row",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("pn_norm", sa.String(length=256), nullable=False),
        sa.Column("grade", sa.String(length=8), nullable=False),
        sa.Column("sn", sa.String(length=256), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("origin", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sku_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("grade IN ('good','bad')", name=op.f("ck_import_row_grade")),
        sa.CheckConstraint("row_number > 0", name=op.f("ck_import_row_row_number_positive")),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["import_batch.id"], name=op.f("fk_import_row_batch_id_import_batch")
        ),
        sa.ForeignKeyConstraint(["sku_id"], ["sku.id"], name=op.f("fk_import_row_sku_id_sku")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_row")),
        sa.UniqueConstraint("batch_id", "row_number", name=op.f("uq_import_row_batch_id")),
    )
    op.create_index(op.f("ix_import_row_batch_id"), "import_row", ["batch_id"], unique=False)
    op.create_table(
        "stock_txn",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sku_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("sn", sa.String(length=256), nullable=True),
        sa.Column("origin", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("row_number", sa.Integer(), nullable=True),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("external_reference", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('in','adjust','revert','opening','merge')", name=op.f("ck_stock_txn_kind")
        ),
        sa.CheckConstraint("balance_after >= 0", name=op.f("ck_stock_txn_balance_nonnegative")),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["import_batch.id"], name=op.f("fk_stock_txn_batch_id_import_batch")
        ),
        sa.ForeignKeyConstraint(
            ["operator_id"], ["users.id"], name=op.f("fk_stock_txn_operator_id_users")
        ),
        sa.ForeignKeyConstraint(["sku_id"], ["sku.id"], name=op.f("fk_stock_txn_sku_id_sku")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_txn")),
        sa.UniqueConstraint("batch_id", "row_number", "kind", name=op.f("uq_stock_txn_batch_id")),
        sa.UniqueConstraint("external_reference", name=op.f("uq_stock_txn_external_reference")),
    )
    op.create_index(op.f("ix_stock_txn_batch_id"), "stock_txn", ["batch_id"], unique=False)
    op.create_index(op.f("ix_stock_txn_sku_id"), "stock_txn", ["sku_id"], unique=False)
    op.add_column(
        "sku", sa.Column("stock_revision", sa.Integer(), server_default="0", nullable=False)
    )
    # 迁移结束。


def downgrade() -> None:
    # 本迁移由元数据生成并审阅。
    op.drop_column("sku", "stock_revision")
    op.drop_index(op.f("ix_stock_txn_sku_id"), table_name="stock_txn")
    op.drop_index(op.f("ix_stock_txn_batch_id"), table_name="stock_txn")
    op.drop_table("stock_txn")
    op.drop_index(op.f("ix_import_row_batch_id"), table_name="import_row")
    op.drop_table("import_row")
    op.drop_table("import_batch")
    # 迁移结束。
