"""新增账号、可撤销会话、PN 与好坏件 SKU。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_accounts_pn"
down_revision: str = "0001_baseline"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.CheckConstraint("role IN ('admin', 'user')", name=op.f("ck_users_role")),
    )
    op.create_table(
        "auth_session",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_auth_session_token_hash"),
    )
    op.create_index("ix_auth_session_user_id", "auth_session", ["user_id"])
    op.create_index("ix_auth_session_expires_at", "auth_session", ["expires_at"])
    op.create_table(
        "pn",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("pn_norm", sa.String(256), nullable=False),
        sa.Column("pn_display", sa.String(256), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("fill_status", sa.String(24), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("category_major", sa.String(100), nullable=False),
        sa.Column("category_minor", sa.String(100), nullable=False),
        sa.Column("brand", sa.String(100), nullable=False),
        sa.Column("specs", postgresql.JSONB(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("has_image", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("pn_norm", name="uq_pn_pn_norm"),
        sa.CheckConstraint("source IN ('self', 'itsp')", name=op.f("ck_pn_source")),
        sa.CheckConstraint(
            "fill_status IN ('pending','ai_filled','confirmed','needs_review')",
            name=op.f("ck_pn_fill_status"),
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name=op.f("ck_pn_confidence"),
        ),
    )
    op.create_table(
        "sku",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id", ondelete="CASCADE"), nullable=False),
        sa.Column("grade", sa.String(8), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("qty_on_hand", sa.Integer(), nullable=False),
        sa.Column("desc_status", sa.String(24), nullable=False),
        sa.Column("desc_confidence", sa.Float(), nullable=True),
        sa.UniqueConstraint("pn_id", "grade", name="uq_sku_pn_id"),
        sa.CheckConstraint("grade IN ('good', 'bad')", name=op.f("ck_sku_grade")),
        sa.CheckConstraint("qty_on_hand >= 0", name=op.f("ck_sku_qty_nonnegative")),
        sa.CheckConstraint(
            "desc_status IN ('pending','ai_filled','confirmed','needs_review')",
            name=op.f("ck_sku_desc_status"),
        ),
        sa.CheckConstraint(
            "desc_confidence IS NULL OR (desc_confidence >= 0 AND desc_confidence <= 1)",
            name=op.f("ck_sku_desc_confidence"),
        ),
    )
    op.create_index("ix_sku_pn_id", "sku", ["pn_id"])


def downgrade() -> None:
    op.drop_table("sku")
    op.drop_table("pn")
    op.drop_table("auth_session")
    op.drop_table("users")
