"""持久化云故障暂停和同一次 AI 尝试续跑。"""

import sqlalchemy as sa
from alembic import op

revision = "0014_cloud_service_pause"
down_revision = "0013_resumable_upload"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cloud_service_state",
        sa.Column("name", sa.String(16), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(32)),
        sa.Column("generation", sa.Integer(), nullable=False),
        *[
            sa.Column(key, sa.DateTime(timezone=True))
            for key in (
                "paused_at",
                "last_failure_at",
                "next_probe_at",
                "last_probe_at",
                "recovered_at",
                "probe_until",
            )
        ],
        sa.Column("probe_token", sa.Uuid()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("name = 'images'", name="name"),
        sa.CheckConstraint("state IN ('ready','paused')", name="state"),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('debt','unavailable','authentication')",
            name="reason",
        ),
    )
    op.drop_constraint(op.f("ck_agent_run_status"), "agent_run", type_="check")
    op.create_check_constraint(
        "status", "agent_run", "status IN ('running','done','failed','expired','waiting_cloud')"
    )


def downgrade():
    op.execute("UPDATE agent_run SET status = 'failed' WHERE status = 'waiting_cloud'")
    op.drop_constraint(op.f("ck_agent_run_status"), "agent_run", type_="check")
    op.create_check_constraint(
        "status", "agent_run", "status IN ('running','done','failed','expired')"
    )
    op.drop_table("cloud_service_state")
