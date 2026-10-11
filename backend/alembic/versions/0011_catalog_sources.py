"""逐字段商品来源、辅助下单 PN 与可取消 AI 队列。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_catalog_sources"
down_revision = "0010_receipt_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "pn", sa.Column("manufacturer", sa.String(100), nullable=False, server_default="")
    )
    op.add_column(
        "pn", sa.Column("catalog_active", sa.Boolean(), nullable=False, server_default="true")
    )
    op.add_column("pn", sa.Column("search_text", sa.Text(), nullable=False, server_default=""))
    for name in ("ordered_pns", "excel_descriptions"):
        op.add_column(
            "pn", sa.Column(name, postgresql.JSONB(), nullable=False, server_default="[]")
        )
    for name in (
        "field_sources",
        "source_conflicts",
        "itsp_snapshot",
        "manual_catalog",
        "ai_catalog",
    ):
        op.add_column(
            "pn", sa.Column(name, postgresql.JSONB(), nullable=False, server_default="{}")
        )
    op.drop_constraint(op.f("ck_agent_job_status"), "agent_job", type_="check")
    op.create_check_constraint(
        op.f("ck_agent_job_status"),
        "agent_job",
        "status IN ('queued','running','done','failed','cancelled')",
    )
    op.execute(
        "UPDATE pn SET search_text = concat_ws(' ', pn_display, brand, "
        "category_major, category_minor, summary, specs::text)"
    )


def downgrade() -> None:
    op.execute("UPDATE agent_job SET status='failed' WHERE status='cancelled'")
    op.drop_constraint(op.f("ck_agent_job_status"), "agent_job", type_="check")
    op.create_check_constraint(
        op.f("ck_agent_job_status"), "agent_job", "status IN ('queued','running','done','failed')"
    )
    for name in (
        "manufacturer",
        "catalog_active",
        "search_text",
        "ordered_pns",
        "excel_descriptions",
        "field_sources",
        "source_conflicts",
        "itsp_snapshot",
        "manual_catalog",
        "ai_catalog",
    ):
        op.drop_column("pn", name)
