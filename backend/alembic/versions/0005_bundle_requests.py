"""图库导出请求与固定快照。

迁移编号：0005_bundle_requests
上一步：0004_cloud_image_intents
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_bundle_requests"
down_revision: str | Sequence[str] | None = "0004_cloud_image_intents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bundle_request",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("pn_id", sa.Uuid(), nullable=False),
        sa.Column("pn_display", sa.String(256), nullable=False),
        sa.Column("grade", sa.String(8), nullable=False),
        sa.Column("gallery_revision", sa.Integer(), nullable=False),
        sa.Column("watermark", sa.Boolean(), nullable=False),
        sa.Column("watermark_text", sa.Text(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("image_count", sa.Integer(), nullable=False),
        sa.Column("total_bytes", sa.BigInteger(), nullable=False),
        sa.Column("images", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("archives", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("grade IN ('good','bad')", name=op.f("ck_bundle_request_grade")),
        sa.CheckConstraint(
            "gallery_revision >= 0", name=op.f("ck_bundle_request_gallery_revision")
        ),
        sa.CheckConstraint(
            "image_count > 0 AND total_bytes > 0", name=op.f("ck_bundle_request_dimensions")
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["agent_job.id"],
            name=op.f("fk_bundle_request_job_id_agent_job"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_bundle_request_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["pn_id"],
            ["pn.id"],
            name=op.f("fk_bundle_request_pn_id_pn"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bundle_request")),
        sa.UniqueConstraint("job_id", name=op.f("uq_bundle_request_job_id")),
    )
    for column in ("user_id", "pn_id", "fingerprint"):
        op.create_index(op.f(f"ix_bundle_request_{column}"), "bundle_request", [column])


def downgrade() -> None:
    for column in ("fingerprint", "pn_id", "user_id"):
        op.drop_index(op.f(f"ix_bundle_request_{column}"), table_name="bundle_request")
    op.drop_table("bundle_request")
