"""PN别名两阶段合并

迁移编号：0008_alias_merges
上一步：0007_inventory
创建时间：2026-10-11 07:41:14.429506
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_alias_merges"
down_revision: str | Sequence[str] | None = "0007_inventory"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 本迁移由元数据生成并审阅。
    op.create_table(
        "pn_merge",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_pn_id", sa.Uuid(), nullable=False),
        sa.Column("target_pn_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("copy_manifest", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','failed','applied','cancelled')",
            name=op.f("ck_pn_merge_status"),
        ),
        sa.CheckConstraint("source_pn_id <> target_pn_id", name=op.f("ck_pn_merge_different_pn")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_pn_merge_created_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["source_pn_id"], ["pn.id"], name=op.f("fk_pn_merge_source_pn_id_pn")
        ),
        sa.ForeignKeyConstraint(
            ["target_pn_id"], ["pn.id"], name=op.f("fk_pn_merge_target_pn_id_pn")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pn_merge")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_pn_merge_idempotency_key")),
    )
    op.create_index(op.f("ix_pn_merge_status"), "pn_merge", ["status"], unique=False)
    op.create_table(
        "pn_merge_reservation",
        sa.Column("pn_id", sa.Uuid(), nullable=False),
        sa.Column("merge_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["merge_id"], ["pn_merge.id"], name=op.f("fk_pn_merge_reservation_merge_id_pn_merge")
        ),
        sa.ForeignKeyConstraint(
            ["pn_id"], ["pn.id"], name=op.f("fk_pn_merge_reservation_pn_id_pn")
        ),
        sa.PrimaryKeyConstraint("pn_id", name=op.f("pk_pn_merge_reservation")),
    )
    op.create_index(
        op.f("ix_pn_merge_reservation_merge_id"), "pn_merge_reservation", ["merge_id"], unique=False
    )
    op.add_column("pn", sa.Column("merged_into_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_pn_merged_into_id"), "pn", ["merged_into_id"], unique=False)
    op.create_foreign_key(op.f("fk_pn_merged_into_id_pn"), "pn", "pn", ["merged_into_id"], ["id"])
    # 迁移结束。


def downgrade() -> None:
    # 本迁移由元数据生成并审阅。
    op.drop_constraint(op.f("fk_pn_merged_into_id_pn"), "pn", type_="foreignkey")
    op.drop_index(op.f("ix_pn_merged_into_id"), table_name="pn")
    op.drop_column("pn", "merged_into_id")
    op.drop_index(op.f("ix_pn_merge_reservation_merge_id"), table_name="pn_merge_reservation")
    op.drop_table("pn_merge_reservation")
    op.drop_index(op.f("ix_pn_merge_status"), table_name="pn_merge")
    op.drop_table("pn_merge")
    # 迁移结束。
