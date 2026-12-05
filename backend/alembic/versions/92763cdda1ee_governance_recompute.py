"""治理合并后的持久化重算任务。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "92763cdda1ee"
down_revision = "1d9b6fa08c42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "governance_recompute_job",
        sa.Column("merge_log_id", sa.Integer, sa.ForeignKey("product_merge_logs.id"), primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("operation", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("result", postgresql.JSONB),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("version > 0 AND attempts >= 0", name="ck_governance_recompute_version"),
        sa.CheckConstraint("operation IN ('merge','unmerge')", name="ck_governance_recompute_operation"),
        sa.CheckConstraint("status IN ('pending','running','succeeded','failed','skipped')",
                           name="ck_governance_recompute_status"),
    )
    op.create_index("ix_governance_recompute_ready", "governance_recompute_job", ["merge_log_id"],
                    postgresql_where=sa.text("status IN ('pending','running')"))


def downgrade() -> None:
    # 与新登记/状态变更互斥，检查和 DROP 均在同一个迁移事务内。
    conn = op.get_bind()
    conn.execute(sa.text("LOCK TABLE governance_recompute_job IN ACCESS EXCLUSIVE MODE"))
    if conn.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM governance_recompute_job "
                           "WHERE status IN ('pending', 'running', 'failed'))")):
        raise RuntimeError("治理重算仍有待执行、进行中或失败的任务，请处理完毕后再降级")
    op.drop_table("governance_recompute_job")
