"""记录导入跳过行，并允许保留全部跳过的预览。

迁移编号：0009_import_skipped_rows
上一步：0008_alias_merges
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_import_skipped_rows"
down_revision: str | Sequence[str] | None = "0008_alias_merges"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "import_batch",
        sa.Column(
            "skipped_rows",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.drop_constraint(op.f("ck_import_batch_rows_positive"), "import_batch", type_="check")
    op.create_check_constraint(
        op.f("ck_import_batch_rows_nonnegative"), "import_batch", "rows >= 0"
    )
    op.create_check_constraint(
        op.f("ck_import_batch_skipped_rows_array"),
        "import_batch",
        "jsonb_typeof(skipped_rows) = 'array'",
    )
    op.create_check_constraint(
        op.f("ck_import_batch_empty_rows_preview_only"),
        "import_batch",
        "rows > 0 OR (jsonb_array_length(skipped_rows) > 0 AND status = 'previewed')",
    )


def downgrade() -> None:
    # 跳过报告是审计记录，不能为降级静默删掉；锁表后检查，避免并发创建报告。
    op.execute("LOCK TABLE import_batch IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM import_batch WHERE jsonb_array_length(skipped_rows) > 0
            ) THEN
                RAISE EXCEPTION '导入批次含跳过记录，不能降级删除审计报告';
            END IF;
        END $$;
        """
    )
    op.drop_constraint(
        op.f("ck_import_batch_empty_rows_preview_only"), "import_batch", type_="check"
    )
    op.drop_constraint(op.f("ck_import_batch_skipped_rows_array"), "import_batch", type_="check")
    op.drop_constraint(op.f("ck_import_batch_rows_nonnegative"), "import_batch", type_="check")
    op.create_check_constraint(op.f("ck_import_batch_rows_positive"), "import_batch", "rows > 0")
    op.drop_column("import_batch", "skipped_rows")
