"""单 PN 目录投递回执；不改商品、库存或批量水位结构。"""

import sqlalchemy as sa
from alembic import op

revision = "0027_catalog_delivery_receipt"
down_revision = "0026_pn_master_follow_merges"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "catalog_delivery_receipt",
        sa.Column("delivery_id", sa.UUID(), primary_key=True),
        sa.Column("part_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("upstream_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("part_id > 0", name="positive_part_id"),
        sa.CheckConstraint("status IN ('applied','unchanged','conflict')", name="status"),
    )


def downgrade():
    op.drop_table("catalog_delivery_receipt")
