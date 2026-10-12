"""独立资料待办、人工编辑版本与逐字段审计。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019_catalog_tasks"
down_revision = "0018_image_inbox"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "pn", sa.Column("catalog_revision", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "agent_job", sa.Column("priority", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("agent_job", sa.Column("retry_of_id", sa.Uuid(), sa.ForeignKey("agent_job.id")))
    op.create_unique_constraint("uq_agent_job_retry_of_id", "agent_job", ["retry_of_id"])
    op.create_table(
        "catalog_task",
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id"), primary_key=True),
        sa.Column("assignee_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_catalog_task_assignee_id", "catalog_task", ["assignee_id"])
    op.execute(
        "INSERT INTO catalog_task(pn_id,revision,updated_at) "
        "SELECT id,0,now() FROM pn WHERE catalog_active AND merged_into_id IS NULL"
    )
    op.create_table(
        "catalog_field_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        sa.Column("after", postgresql.JSONB(), nullable=False),
        sa.Column("catalog_revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_catalog_field_audit_pn_id", "catalog_field_audit", ["pn_id"])
    op.create_table(
        "catalog_queue_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("claims", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("id=1", name="singleton"),
    )
    op.execute("INSERT INTO catalog_queue_state(id,claims) VALUES(1,0)")


def downgrade():
    op.drop_table("catalog_queue_state")
    op.drop_table("catalog_field_audit")
    op.drop_table("catalog_task")
    op.drop_constraint("uq_agent_job_retry_of_id", "agent_job", type_="unique")
    op.drop_column("agent_job", "retry_of_id")
    op.drop_column("agent_job", "priority")
    op.drop_column("pn", "catalog_revision")
