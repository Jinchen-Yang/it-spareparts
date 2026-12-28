"""人工请求硬门、旧自动队列暂停；不触碰上传和缩略图任务。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020_manual_research"
down_revision = "0019_catalog_tasks"
branch_labels = None
depends_on = None
WORKER_LOCK_KEY = 0x495453484F504149


def upgrade():
    # 先取得旧 research worker 的同一个进程锁；转交事务锁后直到提交才放行。
    # 不能只在 upgrade() 返回时解锁，也不能让会话锁残留在连接池中。
    op.execute(f"""
        DO $guard$
        BEGIN
          IF NOT pg_try_advisory_lock({WORKER_LOCK_KEY}) THEN
            RAISE EXCEPTION '请先停止旧 research worker，再执行 0020 人工研究迁移';
          END IF;
          PERFORM pg_advisory_xact_lock({WORKER_LOCK_KEY});
          PERFORM pg_advisory_unlock({WORKER_LOCK_KEY});
          IF EXISTS (
            SELECT 1 FROM agent_job
            WHERE kind='research' AND status='running' AND locked_until > now()
          ) THEN
            RAISE EXCEPTION '仍有未到期的研究任务，请先停止旧进程并等待租约到期';
          END IF;
        END
        $guard$;
    """)
    op.add_column(
        "catalog_queue_state",
        sa.Column("research_paused", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "manual_research_request",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id"), nullable=False),
        sa.Column("capabilities", postgresql.JSONB(), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("budget_tokens", sa.Integer(), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("settled_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_searches", sa.Integer(), nullable=False),
        sa.Column("searches", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("external_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed','cancelled')", name="status"
        ),
        sa.CheckConstraint(
            "budget_tokens > 0 AND reserved_tokens >= 0 AND settled_tokens >= 0", name="budget"
        ),
        sa.CheckConstraint(
            "max_searches BETWEEN 1 AND 2 AND searches >= 0 AND external_calls >= 0", name="calls"
        ),
        sa.CheckConstraint(
            'jsonb_array_length(capabilities) > 0 AND capabilities <@ \'["text","images"]\'::jsonb',
            name="capabilities",
        ),
    )
    for column in ("actor_id", "pn_id", "status"):
        op.create_index(f"ix_manual_research_request_{column}", "manual_research_request", [column])
    op.add_column("agent_job", sa.Column("manual_request_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        None, "agent_job", "manual_research_request", ["manual_request_id"], ["request_id"]
    )
    op.create_unique_constraint(None, "agent_job", ["manual_request_id"])
    op.drop_constraint(op.f("ck_agent_job_status"), "agent_job", type_="check")
    op.create_check_constraint(
        "status", "agent_job", "status IN ('queued','running','done','failed','cancelled','paused')"
    )
    op.execute("""
        UPDATE agent_job SET status='paused', lease_token=NULL, locked_until=NULL,
          error='旧自动研究任务已暂停，请人工点击发起新请求'
        WHERE kind='research' AND status IN ('queued','running')
    """)
    op.execute("""
        UPDATE agent_run SET status='expired', finished_at=now(),
          error='旧自动研究任务已暂停，保留已有结果；请人工点击发起新请求'
        WHERE status IN ('running','waiting_cloud')
          AND job_id IN (SELECT id FROM agent_job WHERE kind='research' AND status='paused')
    """)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM manual_research_request)")):
        raise RuntimeError("已有人工请求及预算审计，拒绝破坏性降级；请关闭研究能力并前向修复")
    # 不能把暂停的旧任务恢复为 queued，否则旧应用会重新联网。
    op.execute("UPDATE agent_job SET status='cancelled' WHERE status='paused'")
    op.drop_constraint(op.f("ck_agent_job_status"), "agent_job", type_="check")
    op.create_check_constraint(
        "status", "agent_job", "status IN ('queued','running','done','failed','cancelled')"
    )
    op.drop_constraint("uq_agent_job_manual_request_id", "agent_job", type_="unique")
    op.drop_constraint(
        "fk_agent_job_manual_request_id_manual_research_request", "agent_job", type_="foreignkey"
    )
    op.drop_column("agent_job", "manual_request_id")
    op.drop_table("manual_research_request")
    op.drop_column("catalog_queue_state", "research_paused")
