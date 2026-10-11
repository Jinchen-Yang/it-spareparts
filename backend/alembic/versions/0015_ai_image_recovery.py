"""AI 预留图片的可重试恢复状态与独立租约。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_ai_image_recovery"
down_revision = "0014_cloud_service_pause"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ai_image_recovery",
        sa.Column(
            "image_id", sa.Uuid(), sa.ForeignKey("image.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_run.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('pending','running','waiting_cloud','recovered','failed','skipped')",
            name="status",
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts"),
    )
    op.create_index("ix_ai_image_recovery_pn_id", "ai_image_recovery", ["pn_id"])
    op.create_index("ix_ai_image_recovery_status", "ai_image_recovery", ["status"])


def downgrade():
    op.drop_table("ai_image_recovery")
