"""库存单写。接管中的 PN 也阻止旧进程写入，余额缓存随投影原子更新。"""

from alembic import op

revision = "0039_warehouse_guards"
down_revision = "0038_stock_orders"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    # 商城绑定和余额由独立仓的适配层显式写入。未完成的绑定仅在仓库明确拒绝时撤销。
    op.execute("""
    CREATE FUNCTION warehouse_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF current_setting('shop.inventree', true) IS DISTINCT FROM 'on' THEN
            RAISE EXCEPTION '独立仓未启用，禁止修改库存绑定或余额' USING ERRCODE='23514';
        END IF;
        IF TG_TABLE_NAME = 'warehouse_binding' THEN
            IF TG_OP = 'INSERT' THEN
                -- 与旧写入串行化。绑定服务在核对期初前也按同样顺序锁两档。
                PERFORM id FROM pn WHERE id=NEW.pn_id AND catalog_active
                    AND merged_into_id IS NULL FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION '不可绑定停用或合并的 PN' USING ERRCODE='23514';
                END IF;
                PERFORM id FROM sku WHERE pn_id=NEW.pn_id ORDER BY id FOR UPDATE;
            ELSIF TG_OP = 'DELETE' AND NOT OLD.completed AND NOT EXISTS(
                SELECT FROM warehouse_sku w JOIN sku s ON s.id=w.sku_id WHERE s.pn_id=OLD.pn_id
            ) THEN
                RETURN OLD;
            ELSIF TG_OP = 'DELETE' OR OLD.completed OR
                  (to_jsonb(OLD) - 'completed') <> (to_jsonb(NEW) - 'completed') THEN
                RAISE EXCEPTION '不能修改现有仓库绑定' USING ERRCODE='23514';
            END IF;
        ELSE
            IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND
                    (NEW.sku_id <> OLD.sku_id OR NEW.tracked <> OLD.tracked
                     OR NEW.version <= OLD.version)) THEN
                RAISE EXCEPTION '不能删除仓库余额或覆盖已生效版本' USING ERRCODE='23514';
            END IF;
            IF NOT EXISTS(SELECT FROM sku s JOIN warehouse_binding b ON s.pn_id=b.pn_id
                          WHERE s.id=NEW.sku_id AND b.tracked=NEW.tracked) THEN
                RAISE EXCEPTION '库存投影没有匹配的 PN 绑定' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NEW;
    END $$
    """)
    for table in ("warehouse_binding", "warehouse_sku"):
        op.execute(f"""
            CREATE TRIGGER warehouse_guard BEFORE INSERT OR UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION warehouse_guard()
        """)
    op.execute("""
    CREATE FUNCTION warehouse_guard_pn() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF (NOT NEW.catalog_active OR NEW.merged_into_id IS NOT NULL) AND
                EXISTS(SELECT FROM warehouse_binding WHERE pn_id=OLD.id) THEN
            RAISE EXCEPTION '已绑定独立仓的 PN 不能停用或合并' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END $$
    """)
    op.execute("""
        CREATE TRIGGER warehouse_guard_pn BEFORE UPDATE OF catalog_active, merged_into_id ON pn
        FOR EACH ROW EXECUTE FUNCTION warehouse_guard_pn()
    """)
    op.execute("""
    CREATE FUNCTION warehouse_cache_balance() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        UPDATE sku SET qty_on_hand=NEW.on_hand, stock_revision=stock_revision+1
         WHERE id=NEW.sku_id AND qty_on_hand<>NEW.on_hand;
        RETURN NEW;
    END $$
    """)
    op.execute("""
        CREATE TRIGGER warehouse_cache_balance AFTER INSERT OR UPDATE OF on_hand ON warehouse_sku
        FOR EACH ROW EXECUTE FUNCTION warehouse_cache_balance()
    """)
    op.execute("""
    CREATE FUNCTION warehouse_guard_sku() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        -- 普通 PN 新建时仍写入两个空 SKU。标题、好坏件文案等不走本触发器。
        IF TG_OP = 'INSERT' AND NEW.qty_on_hand = 0 AND NEW.stock_revision = 0 THEN
            RETURN NEW;
        END IF;
        IF TG_OP = 'UPDATE' AND (NEW.id,NEW.grade,NEW.pn_id)=(OLD.id,OLD.grade,OLD.pn_id) THEN
            IF (NEW.qty_on_hand,NEW.stock_revision)=(OLD.qty_on_hand,OLD.stock_revision)
               OR (pg_trigger_depth()>1 AND NEW.stock_revision=OLD.stock_revision+1
                   AND EXISTS(SELECT FROM warehouse_sku
                              WHERE sku_id=OLD.id AND on_hand=NEW.qty_on_hand)) THEN
                RETURN NEW;
            END IF;
        END IF;
        IF current_setting('shop.inventree', true)='on'
           OR EXISTS(SELECT FROM warehouse_binding WHERE pn_id IN (OLD.pn_id, NEW.pn_id))
           OR EXISTS(SELECT FROM warehouse_sku WHERE sku_id IN (OLD.id, NEW.id)) THEN
            RAISE EXCEPTION '独立仓已接管，禁止直接改写 SKU 库存' USING ERRCODE='23514';
        END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END $$
    """)
    op.execute("""
        CREATE TRIGGER warehouse_guard_sku
        BEFORE INSERT OR DELETE OR UPDATE OF qty_on_hand, stock_revision, id, pn_id, grade ON sku
        FOR EACH ROW EXECUTE FUNCTION warehouse_guard_sku()
    """)
    op.execute("""
    CREATE FUNCTION warehouse_guard_ledger() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        PERFORM id FROM sku WHERE id IN (OLD.sku_id, NEW.sku_id) ORDER BY id FOR UPDATE;
        IF current_setting('shop.inventree', true)='on'
           OR EXISTS(SELECT FROM sku s JOIN warehouse_binding b ON s.pn_id=b.pn_id
                     WHERE s.id IN (OLD.sku_id, NEW.sku_id))
           OR EXISTS(SELECT FROM warehouse_sku WHERE sku_id IN (OLD.sku_id, NEW.sku_id)) THEN
            RAISE EXCEPTION '独立仓已接管，禁止修改旧库存流水' USING ERRCODE='23514';
        END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END $$
    """)
    op.execute("""
        CREATE TRIGGER warehouse_guard_ledger BEFORE INSERT OR UPDATE OR DELETE ON stock_txn
        FOR EACH ROW EXECUTE FUNCTION warehouse_guard_ledger()
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute("DROP TRIGGER warehouse_guard_ledger ON stock_txn")
    op.execute("DROP TRIGGER warehouse_guard_sku ON sku")
    op.execute("DROP TRIGGER warehouse_guard_pn ON pn")
    op.execute("DROP TRIGGER warehouse_cache_balance ON warehouse_sku")
    op.execute("DROP TRIGGER warehouse_guard ON warehouse_sku")
    op.execute("DROP TRIGGER warehouse_guard ON warehouse_binding")
    op.execute("DROP FUNCTION warehouse_guard_ledger()")
    op.execute("DROP FUNCTION warehouse_guard_sku()")
    op.execute("DROP FUNCTION warehouse_guard_pn()")
    op.execute("DROP FUNCTION warehouse_cache_balance()")
    op.execute("DROP FUNCTION warehouse_guard()")
