"""共享图片收件箱与可恢复后台队列，不修改Image商品归属约束。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_image_inbox"
down_revision = "0017_nocodb_bridge"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "image_inbox",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "upload_id", sa.Uuid(), sa.ForeignKey("upload_session.id"), unique=True, nullable=False
        ),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("client_order", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("durable_key", sa.String(512), unique=True, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("source_etag", sa.String(256), nullable=True),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("thumb_key", sa.String(512), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recognition_requested", sa.Boolean(), nullable=False),
        sa.Column("recognition_status", sa.String(16), nullable=False),
        sa.Column("candidates", postgresql.JSONB(), nullable=False),
        sa.Column("recognition_error", sa.Text(), nullable=True),
        sa.Column("claimed_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("classified_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("target_pn_id", sa.Uuid(), sa.ForeignKey("pn.id"), nullable=True),
        sa.Column("image_id", sa.Uuid(), sa.ForeignKey("image.id"), nullable=True),
        sa.Column("assignment_key", sa.Uuid(), unique=True, nullable=True),
        sa.Column("intake_payload", postgresql.JSONB(), nullable=False),
        sa.Column("assignment_payload", postgresql.JSONB(), nullable=True),
        sa.Column("is_defect", sa.Boolean(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('receiving','ready','assigning','assigned','failed','deleted')",
            name="status",
        ),
        sa.CheckConstraint("revision >= 0", name="revision"),
        sa.CheckConstraint("client_order >= 0", name="client_order"),
    )
    op.create_index("ix_image_inbox_group_id", "image_inbox", ["group_id"])
    op.create_index("ix_image_inbox_status", "image_inbox", ["status"])
    op.create_table(
        "inbox_job",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("inbox_id", sa.Uuid(), sa.ForeignKey("image_inbox.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("inbox_id", "kind"),
        sa.CheckConstraint("kind IN ('receive','thumbnail','recognize','archive')", name="kind"),
        sa.CheckConstraint(
            "status IN ('queued','running','waiting_cloud','done','failed','cancelled')",
            name="status",
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts"),
    )
    op.create_index("ix_inbox_job_inbox_id", "inbox_job", ["inbox_id"])
    op.create_index("ix_inbox_job_status", "inbox_job", ["status"])


def downgrade():
    op.drop_table("inbox_job")
    op.drop_table("image_inbox")
