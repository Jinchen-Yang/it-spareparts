"""D-0087 目录查询版本和结构化浏览正则索引。"""

from alembic import op
import sqlalchemy as sa

revision = "8a7ee280df36"
down_revision = "b871eb9298d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 原列的 ~* 查询不能使用 pn_compact、search_doc 上的索引。OR 两侧都需要支持。
    for col in ("pn_std", "description"):
        op.create_index(
            f"ix_part_{col}_trgm", "dim_part", [col],
            postgresql_using="gin", postgresql_ops={col: "gin_trgm_ops"},
        )
    for col in ("catalog_generation", "business_generation"):
        op.add_column("maintenance_board_publication", sa.Column(
            col, sa.BigInteger(), nullable=False, server_default=sa.text("0"),
        ))
    # 计入查询版本的可见事件在发布清理时等量转入累计数。跟随实际删除集合，
    # 晚提交、强制构建或仍由上一版构建器执行清理都不会把目录版本变回旧值。
    op.execute("""
        CREATE FUNCTION public.maintenance_catalog_publish() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            consumed bigint;
            catalog bigint;
        BEGIN
            SELECT count(*), count(*) FILTER (WHERE scope IN ('global','request'))
              INTO consumed, catalog FROM removed;
            IF consumed > 0 THEN
                UPDATE public.maintenance_board_publication
                   SET catalog_generation = catalog_generation + catalog,
                       business_generation = business_generation + consumed;
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER maintenance_catalog_publish AFTER DELETE
        ON public.maintenance_board_event REFERENCING OLD TABLE AS removed
        FOR EACH STATEMENT EXECUTE FUNCTION public.maintenance_catalog_publish()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER maintenance_catalog_publish ON public.maintenance_board_event")
    op.execute("DROP FUNCTION public.maintenance_catalog_publish()")
    op.drop_column("maintenance_board_publication", "business_generation")
    op.drop_column("maintenance_board_publication", "catalog_generation")
    for col in ("description", "pn_std"):
        op.drop_index(f"ix_part_{col}_trgm", table_name="dim_part")
