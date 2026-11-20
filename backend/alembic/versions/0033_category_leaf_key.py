"""类目叶子键修正：多叶子共享 category_id，改复合主键并给 PN 映射加 hash 列。

实测（2026-11-18，getCategory 接口）：硬盘/内存/CPU/服务器等叶子的 category_id
同为 50025387（电脑硬件及周边），靠 32 位 channel_cat_id hash 区分——单列主键
存不下多叶子，save 契约两字段必须成对取自同一叶子。
"""

import sqlalchemy as sa
from alembic import op

revision = "0033_category_leaf_key"
down_revision = "0032_xgj_publish_action"
branch_labels = None
depends_on = None

FK_NAME = "fk_pn_listing_category_category_id_xianguanjia_category"


def upgrade() -> None:
    # 先加列（复合 FK 需要），再摘旧 FK，换主键，最后重建指向复合键的 FK
    op.add_column(
        "pn_listing_category",
        # 存量行由应用回填叶子 hash；空串视为未落叶子，回填时不采用
        sa.Column("channel_cat_id", sa.String(length=64), nullable=False, server_default="")
    )
    op.execute("""
        UPDATE pn_listing_category AS mapping
        SET channel_cat_id = category.channel_cat_id
        FROM xianguanjia_category AS category
        WHERE category.category_id = mapping.category_id
    """)
    op.drop_constraint(FK_NAME, "pn_listing_category", type_="foreignkey")
    op.drop_constraint("pk_xianguanjia_category", "xianguanjia_category", type_="primary")
    op.create_primary_key(
        "pk_xianguanjia_category", "xianguanjia_category", ["category_id", "channel_cat_id"]
    )
    op.create_foreign_key(
        "fk_pn_listing_category_category_xianguanjia_category",
        "pn_listing_category",
        "xianguanjia_category",
        ["category_id", "channel_cat_id"],
        ["category_id", "channel_cat_id"],
    )


def downgrade() -> None:
    # 同 category_id 多叶子的行会违反单列主键；先人工清到每 cid 至多一行再降级
    op.drop_constraint(
        "fk_pn_listing_category_category_xianguanjia_category",
        "pn_listing_category",
        type_="foreignkey",
    )
    op.drop_constraint("pk_xianguanjia_category", "xianguanjia_category", type_="primary")
    op.create_primary_key("pk_xianguanjia_category", "xianguanjia_category", ["category_id"])
    op.create_foreign_key(
        FK_NAME, "pn_listing_category", "xianguanjia_category", ["category_id"], ["category_id"]
    )
    op.drop_column("pn_listing_category", "channel_cat_id")
