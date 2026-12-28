"""图片票据图库与任务队列

迁移编号：0003_images_queue
上一步：0002_accounts_pn
创建时间：2026-10-11 06:26:36.871504
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_images_queue"
down_revision: str | Sequence[str] | None = "0002_accounts_pn"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 迁移由 ORM 元数据生成并经审阅。
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("entity", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_audit_log_actor_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_table(
        "image",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("pn_id", sa.Uuid(), nullable=False),
        sa.Column("oss_key", sa.String(length=512), nullable=False),
        sa.Column("thumb_key", sa.String(length=512), nullable=True),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_defect", sa.Boolean(), nullable=False),
        sa.Column("thumbnail_status", sa.String(length=16), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source IN ('phone','upload','crawl','legacy')", name=op.f("ck_image_source")
        ),
        sa.CheckConstraint(
            "status IN ('gallery','candidate','deleted')", name=op.f("ck_image_status")
        ),
        sa.CheckConstraint(
            "thumbnail_status IN ('pending','ready','failed')",
            name=op.f("ck_image_thumbnail_status"),
        ),
        sa.CheckConstraint("sort_order >= 0", name=op.f("ck_image_sort_order")),
        sa.CheckConstraint(
            "width > 0 AND height > 0 AND bytes > 0", name=op.f("ck_image_dimensions")
        ),
        sa.ForeignKeyConstraint(
            ["pn_id"], ["pn.id"], name=op.f("fk_image_pn_id_pn"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"], ["users.id"], name=op.f("fk_image_uploaded_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_image")),
        sa.UniqueConstraint("oss_key", name=op.f("uq_image_oss_key")),
        sa.UniqueConstraint("pn_id", "sha256", name=op.f("uq_image_pn_id")),
    )
    op.create_index(op.f("ix_image_pn_id"), "image", ["pn_id"], unique=False)
    op.create_table(
        "agent_job",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("pn_id", sa.Uuid(), nullable=True),
        sa.Column("image_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed')", name=op.f("ck_agent_job_status")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_agent_job_attempts")),
        sa.ForeignKeyConstraint(
            ["image_id"], ["image.id"], name=op.f("fk_agent_job_image_id_image"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["pn_id"], ["pn.id"], name=op.f("fk_agent_job_pn_id_pn"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_job")),
        sa.UniqueConstraint("kind", "image_id", name=op.f("uq_agent_job_kind")),
    )
    op.create_index(op.f("ix_agent_job_available_at"), "agent_job", ["available_at"], unique=False)
    op.create_index(op.f("ix_agent_job_status"), "agent_job", ["status"], unique=False)
    op.create_table(
        "upload_session",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("staging_key", sa.String(length=512), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_image_id", sa.Uuid(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["consumed_image_id"],
            ["image.id"],
            name=op.f("fk_upload_session_consumed_image_id_image"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_upload_session_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_upload_session")),
        sa.UniqueConstraint("staging_key", name=op.f("uq_upload_session_staging_key")),
    )
    op.create_index(
        op.f("ix_upload_session_expires_at"), "upload_session", ["expires_at"], unique=False
    )
    op.create_index(op.f("ix_upload_session_user_id"), "upload_session", ["user_id"], unique=False)
    op.add_column(
        "pn", sa.Column("gallery_revision", sa.Integer(), server_default="0", nullable=False)
    )
    # 本步迁移结束。


def downgrade() -> None:
    # 迁移由 ORM 元数据生成并经审阅。
    op.drop_column("pn", "gallery_revision")
    op.drop_index(op.f("ix_upload_session_user_id"), table_name="upload_session")
    op.drop_index(op.f("ix_upload_session_expires_at"), table_name="upload_session")
    op.drop_table("upload_session")
    op.drop_index(op.f("ix_agent_job_status"), table_name="agent_job")
    op.drop_index(op.f("ix_agent_job_available_at"), table_name="agent_job")
    op.drop_table("agent_job")
    op.drop_index(op.f("ix_image_pn_id"), table_name="image")
    op.drop_table("image")
    op.drop_table("audit_log")
    # 本步迁移结束。
