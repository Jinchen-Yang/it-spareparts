"""商品描述、辅助编号的本地包含查询索引。"""

from alembic import op

revision = "0012_catalog_search"
down_revision = "0011_catalog_sources"
branch_labels = None
depends_on = None


def upgrade():
    # 使用公共扩展；测试 schema 删除不应级联删除其他测试的扩展。
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    op.execute(
        "CREATE INDEX ix_pn_search_trgm ON pn USING gin "
        "(search_text public.gin_trgm_ops) WHERE catalog_active AND merged_into_id IS NULL"
    )
    op.execute("CREATE INDEX ix_pn_ordered_pns ON pn USING gin (ordered_pns)")


def downgrade():
    op.drop_index("ix_pn_ordered_pns", table_name="pn")
    op.drop_index("ix_pn_search_trgm", table_name="pn")
