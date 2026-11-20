"""闲管家上架数据地基：挂牌回写列、店铺授权、类目快照与 PN 类目映射。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0030_xgj_listing_groundwork"
down_revision = "0029_cycle_sell_qty"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cycle_sell_listing",
        sa.Column("external_listing_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "cycle_sell_listing",
        sa.Column(
            "publish_detail", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )
    op.add_column(
        "cycle_sell_listing",
        sa.Column("reserved_qty", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_cycle_sell_listing_reserved", "cycle_sell_listing", "reserved_qty >= 0"
    )
    op.create_index(
        "ix_cycle_sell_listing_external_listing_id", "cycle_sell_listing", ["external_listing_id"]
    )
    op.create_table(
        "xianguanjia_authorization",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.Column("authorize_id", sa.BigInteger(), nullable=False),
        sa.Column("shop_name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("last_validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("authorize_id", name="uq_xgj_authorization_authorize_id"),
        sa.CheckConstraint("status IN ('active','disabled')", name="ck_xgj_authorization_status"),
    )
    op.create_index(
        "ix_xianguanjia_authorization_user_id", "xianguanjia_authorization", ["user_id"]
    )
    op.create_table(
        "xianguanjia_category",
        sa.Column("category_id", sa.BigInteger(), primary_key=True),
        sa.Column("channel_cat_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("parent_id", sa.BigInteger(), nullable=True),
        sa.Column("raw", JSONB(), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "pn_listing_category",
        sa.Column("pn_id", sa.UUID(), primary_key=True),
        sa.Column("category_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["pn_id"], ["pn.id"]),
        sa.ForeignKeyConstraint(["category_id"], ["xianguanjia_category.category_id"]),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
        sa.CheckConstraint("source IN ('manual','ai','rule')", name="ck_pn_listing_category_source"),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pn_listing_category_category_id", "pn_listing_category", ["category_id"])


def downgrade() -> None:
    # 三张新表在 0030 上线时无数据。注意：cycle_sell_listing 的 publish_detail 上线后
    # 会累积真实投递的发布快照，降级即丢弃；external_listing_id 在真实适配器启用前
    # 恒为空。执行降级前按仓库惯例备份并确认快照可弃。
    op.drop_table("pn_listing_category")
    op.drop_table("xianguanjia_category")
    op.drop_table("xianguanjia_authorization")
    op.drop_index(
        "ix_cycle_sell_listing_external_listing_id", table_name="cycle_sell_listing"
    )
    op.drop_constraint("ck_cycle_sell_listing_reserved", "cycle_sell_listing", type_="check")
    op.drop_column("cycle_sell_listing", "reserved_qty")
    op.drop_column("cycle_sell_listing", "publish_detail")
    op.drop_column("cycle_sell_listing", "external_listing_id")
