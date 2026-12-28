"""Allow one SKU to maintain independent listings across multiple Xianyu accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0042_xgj_multi_shop_listings"
down_revision = "0041_xgj_shops_sales"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout='3s'")
    op.add_column("xianguanjia_authorization", sa.Column("is_pro", sa.Boolean(), nullable=True))
    op.add_column("cycle_sell_listing", sa.Column("shop_login", sa.String(128), nullable=True))
    op.execute(
        """
        UPDATE cycle_sell_listing
           SET shop_login = NULLIF(btrim(publish_detail->>'shop'), '')
         WHERE part_id IS NULL
           AND shop_login IS NULL
           AND jsonb_typeof(publish_detail->'shop') = 'string'
        """
    )
    op.execute(
        """
        UPDATE cycle_sell_listing l
           SET shop_login = sub.shop
          FROM (
                SELECT DISTINCT ON (j.listing_id)
                       j.listing_id,
                       NULLIF(btrim(j.request->>'shop'), '') AS shop
                  FROM xgj_publish_job j
                 WHERE jsonb_typeof(j.request->'shop') = 'string'
                   AND NULLIF(btrim(j.request->>'shop'), '') IS NOT NULL
                 ORDER BY j.listing_id, j.created_at DESC, j.id DESC
               ) sub
         WHERE l.id = sub.listing_id
           AND l.part_id IS NULL
           AND l.shop_login IS NULL
        """
    )
    op.execute(
        """
        DO $$
        DECLARE
          missing_count bigint;
        BEGIN
          SELECT count(*) INTO missing_count
            FROM cycle_sell_listing
           WHERE part_id IS NULL
             AND (shop_login IS NULL OR btrim(shop_login) = '');
          IF missing_count > 0 THEN
            RAISE EXCEPTION '仍有 % 条 open 挂牌无法回填 shop_login，请先核对 publish_detail 或 xgj_publish_job', missing_count;
          END IF;
        END $$;
        """
    )
    op.create_check_constraint(
        "ck_cycle_sell_open_shop_required",
        "cycle_sell_listing",
        "part_id IS NOT NULL OR (shop_login IS NOT NULL AND btrim(shop_login) <> '' AND shop_login = btrim(shop_login))",
    )
    op.drop_index("uq_cycle_sell_open_sku", table_name="cycle_sell_listing")
    op.create_index(
        "uq_cycle_sell_open_sku_shop",
        "cycle_sell_listing",
        ["sku_id", "shop_login"],
        unique=True,
        postgresql_where=sa.text("part_id IS NULL"),
    )
    op.create_index(
        "uq_cycle_sell_open_external_id",
        "cycle_sell_listing",
        ["external_listing_id"],
        unique=True,
        postgresql_where=sa.text("part_id IS NULL AND external_listing_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (
            SELECT 1
              FROM cycle_sell_listing
             WHERE part_id IS NULL
             GROUP BY sku_id
            HAVING count(*) > 1
          ) THEN
            RAISE EXCEPTION '存在同一 SKU 多店铺挂牌，暂停降级';
          END IF;
        END $$;
        """
    )
    op.drop_index("uq_cycle_sell_open_external_id", table_name="cycle_sell_listing")
    op.drop_index("uq_cycle_sell_open_sku_shop", table_name="cycle_sell_listing")
    op.create_index(
        "uq_cycle_sell_open_sku",
        "cycle_sell_listing",
        ["sku_id"],
        unique=True,
        postgresql_where=sa.text("part_id IS NULL"),
    )
    op.drop_constraint(
        "ck_cycle_sell_open_shop_required", "cycle_sell_listing", type_="check"
    )
    op.drop_column("cycle_sell_listing", "shop_login")
    op.drop_column("xianguanjia_authorization", "is_pro")
