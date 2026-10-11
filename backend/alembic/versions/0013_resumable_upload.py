"""浏览器直传分片会话、幂等与操作租约。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_resumable_upload"
down_revision = "0012_catalog_search"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "resumable_upload",
        sa.Column("upload_id", sa.Uuid(), sa.ForeignKey("upload_session.id"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("storage_upload_id", sa.String(512)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("part_size", sa.Integer(), nullable=False),
        sa.Column("parts", postgresql.JSONB(), nullable=False),
        sa.Column("operation_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("cleaned_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "client_request_id"),
        sa.CheckConstraint(
            "status IN ('initializing','uploading','completing','completed',"
            "'cancelling','cancelled','expired')",
            name="status",
        ),
        sa.CheckConstraint("part_size = 1048576", name="part_size"),
    )
    op.create_index("ix_resumable_upload_status", "resumable_upload", ["status"])


def downgrade():
    op.drop_table("resumable_upload")
