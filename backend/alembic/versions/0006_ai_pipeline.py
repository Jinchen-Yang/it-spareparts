"""AI 补全运行记录与人工字段修订保护。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_ai_pipeline"
down_revision = "0004_cloud_image_intents"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pn", sa.Column("ai_revision", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(
        "pn",
        sa.Column("ai_field_revisions", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "image",
        sa.Column("has_foreign_watermark", sa.Boolean(), nullable=False, server_default="false"),
    )
    # 本迁移前没有 AI 写入；保留历史所有非空人工资料，空字段仍能补全。
    op.execute("""UPDATE pn SET ai_revision=1, ai_field_revisions=jsonb_strip_nulls(
        jsonb_build_object(
        'brand',CASE WHEN brand<>'' THEN 1 END,
        'category_major',CASE WHEN category_major<>'' THEN 1 END,
        'category_minor',CASE WHEN category_minor<>'' THEN 1 END,
        'summary',CASE WHEN summary<>'' THEN 1 END,
        'specs',CASE WHEN specs<>'{}'::jsonb THEN 1 END,
        'good_title',CASE WHEN EXISTS(SELECT 1 FROM sku WHERE sku.pn_id=pn.id
            AND grade='good' AND title<>'') THEN 1 END,
        'good_description',CASE WHEN EXISTS(SELECT 1 FROM sku WHERE sku.pn_id=pn.id
            AND grade='good' AND description<>'') THEN 1 END,
        'bad_title',CASE WHEN EXISTS(SELECT 1 FROM sku WHERE sku.pn_id=pn.id
            AND grade='bad' AND title<>'') THEN 1 END,
        'bad_description',CASE WHEN EXISTS(SELECT 1 FROM sku WHERE sku.pn_id=pn.id
            AND grade='bad' AND description<>'') THEN 1 END))""")
    op.create_table(
        "agent_run",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id", sa.Uuid(), sa.ForeignKey("agent_job.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("pn_revision", sa.Integer(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("steps", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("models", postgresql.JSONB(), nullable=False),
        sa.Column("cost_tokens", sa.BigInteger(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("job_id", "attempt"),
        sa.CheckConstraint("status IN ('running','done','failed','expired')", name="status"),
    )
    op.create_index("ix_agent_run_job_id", "agent_run", ["job_id"])
    op.create_index("ix_agent_run_pn_id", "agent_run", ["pn_id"])
    op.create_index("ix_agent_job_pn_kind_created", "agent_job", ["pn_id", "kind", "created_at"])


def downgrade():
    op.drop_index("ix_agent_job_pn_kind_created", table_name="agent_job")
    op.drop_table("agent_run")
    op.drop_column("image", "has_foreign_watermark")
    op.drop_column("pn", "ai_field_revisions")
    op.drop_column("pn", "ai_revision")
