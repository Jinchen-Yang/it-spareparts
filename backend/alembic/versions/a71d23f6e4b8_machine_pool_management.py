"""机型池回收站、明细资料及复制后的适用性待核。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a71d23f6e4b8"
down_revision = "d91eac052b6e"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("machine_model", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.add_column(
        "machine_model",
        sa.Column("merged_into_id", sa.Integer(), sa.ForeignKey("machine_model.id")),
    )
    op.add_column("machine_model_member", sa.Column("quantity", sa.Integer()))
    op.add_column(
        "machine_model_member",
        sa.Column(
            "quantity_needs_review",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "machine_model_member",
        sa.Column("note", sa.Text(), server_default="", nullable=False),
    )
    op.create_check_constraint(
        "ck_machine_model_member_quantity", "machine_model_member", "quantity > 0"
    )
    op.add_column(
        "machine_model_pending", sa.Column("copied_member", postgresql.JSONB())
    )
    op.drop_constraint(
        "uq_machine_model_pending_raw", "machine_model_pending", type_="unique"
    )
    op.create_index(
        "ix_machine_model_pending_raw", "machine_model_pending", ["model_id", "raw_key"]
    )


def downgrade():
    # The old schema cannot store distinct pending evidence for a shared raw PN.
    # Its unique constraint will reject a lossy downgrade inside the migration transaction.
    op.create_unique_constraint(
        "uq_machine_model_pending_raw", "machine_model_pending", ["model_id", "raw_key"]
    )
    op.drop_index("ix_machine_model_pending_raw", table_name="machine_model_pending")
    op.drop_column("machine_model_pending", "copied_member")
    op.drop_constraint(
        "ck_machine_model_member_quantity", "machine_model_member", type_="check"
    )
    op.drop_column("machine_model_member", "note")
    op.drop_column("machine_model_member", "quantity_needs_review")
    op.drop_column("machine_model_member", "quantity")
    op.drop_column("machine_model", "merged_into_id")
    op.drop_column("machine_model", "archived_at")
