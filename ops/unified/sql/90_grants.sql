-- 每次升级或恢复后执行。统一契约仅由 10 / 20 按签名和列显式授权。
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path TO pg_catalog;

-- 在重新授权前发现还原时丢失的属主。禁止把管理员或其他工具的表批量授权给应用。
DO $check$
BEGIN
    IF EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('public', 'shop') AND c.relkind IN ('r','p','v','m','f','S')
          AND c.relowner <> CASE n.nspname WHEN 'public' THEN 'itsp_owner'::regrole
                              ELSE 'shop_owner'::regrole END
    ) THEN
        RAISE EXCEPTION '业务表或序列属主错误，请检查迁移角色和恢复参数';
    END IF;
END
$check$;

REVOKE ALL ON ALL TABLES IN SCHEMA public, shop FROM PUBLIC, itsp_app, shop_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public, shop FROM PUBLIC, itsp_app, shop_app;
REVOKE ALL ON ALL ROUTINES IN SCHEMA public, shop FROM PUBLIC, itsp_app, shop_app;
REVOKE ALL ON ALL TABLES IN SCHEMA unified FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA unified FROM PUBLIC;
REVOKE ALL ON ALL ROUTINES IN SCHEMA unified FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO itsp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA shop TO shop_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO itsp_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA shop TO shop_app;
REVOKE ALL ON public.alembic_version FROM itsp_app;
REVOKE ALL ON shop.alembic_version FROM shop_app;
REVOKE UPDATE, DELETE ON public.presales_offer_revision FROM itsp_app;
REVOKE UPDATE, DELETE ON shop.warehouse_receipt, shop.warehouse_movement FROM shop_app;

-- 只授本域普通函数。契约的 SECURITY DEFINER 函数必须单独审议及授权。
DO $functions$
DECLARE
    fn record;
BEGIN
    FOR fn IN
        SELECT p.oid::regprocedure AS signature, n.nspname
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prokind = 'f' AND NOT p.prosecdef AND p.prorettype <> 'trigger'::regtype
          AND ((n.nspname = 'public' AND p.proowner = 'itsp_owner'::regrole)
            OR (n.nspname = 'shop' AND p.proowner = 'shop_owner'::regrole))
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', fn.signature,
                       CASE fn.nspname WHEN 'public' THEN 'itsp_app' ELSE 'shop_app' END);
    END LOOP;
    -- pg_trgm 由安装账号拥有。主站还使用相似度运算符，商城只显式调用 word_similarity。
    FOR fn IN
        SELECT p.oid::regprocedure AS signature
        FROM pg_proc p JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid
        JOIN pg_extension e ON d.refclassid = 'pg_extension'::regclass AND e.oid = d.refobjid
        WHERE e.extname = 'pg_trgm' AND d.deptype = 'e'
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO itsp_app, itsp_owner', fn.signature);
    END LOOP;
END
$functions$;
GRANT EXECUTE ON FUNCTION public.word_similarity(text, text) TO shop_app;
COMMIT;
