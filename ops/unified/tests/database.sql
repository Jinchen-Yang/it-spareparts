-- D-0085。90_grants.sql 后以安装账号执行。即使空库也实际检查跨域 SELECT 被拒绝。
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path TO pg_catalog;
SELECT to_regclass('unified.return_handoffs') IS NOT NULL AS has_returns \gset
DO $test$
DECLARE
    app name;
    other name;
    home name;
BEGIN
    IF (SELECT count(*) FROM public.alembic_version) <> 1
       OR (SELECT count(*) FROM shop.alembic_version) <> 1
       OR (SELECT version_num FROM public.alembic_version)
          = (SELECT version_num FROM shop.alembic_version)
       OR (SELECT relowner FROM pg_class WHERE oid = 'public.alembic_version'::regclass)
          <> 'itsp_owner'::regrole
       OR (SELECT relowner FROM pg_class WHERE oid = 'shop.alembic_version'::regclass)
          <> 'shop_owner'::regrole THEN
        RAISE EXCEPTION '迁移版本表或属主错误';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_index
                   WHERE indexrelid = 'shop.ix_pn_search_trgm'::regclass AND indisvalid)
       OR has_function_privilege('shop_app', 'public.part_search_normalize(text)', 'EXECUTE')
       OR has_function_privilege('itsp_app', 'shop.catalog_trim(text)', 'EXECUTE')
       OR has_table_privilege('itsp_app', 'public.presales_offer_revision', 'UPDATE, DELETE')
       OR has_table_privilege('shop_app', 'shop.warehouse_movement', 'UPDATE, DELETE') THEN
        RAISE EXCEPTION '搜索索引、跨域函数或只追加表权限错误';
    END IF;
    IF has_table_privilege('shop_app', 'unified.sessions', 'SELECT, INSERT, UPDATE, DELETE')
       OR has_function_privilege('itsp_app', 'unified.shop_principal(text)', 'EXECUTE')
       OR has_function_privilege('shop_app', 'unified.ensure_default_shop_membership(integer,uuid,boolean)', 'EXECUTE')
       OR NOT has_function_privilege('itsp_app', 'unified.ensure_default_shop_membership(integer,uuid,boolean)', 'EXECUTE') THEN
        RAISE EXCEPTION '身份权限越界';
    END IF;
    IF to_regclass('unified.return_handoffs') IS NOT NULL THEN
        IF has_function_privilege('shop_app',
               'unified.send_return(text,integer,bigint,text,text)', 'EXECUTE')
           OR has_function_privilege('itsp_app',
               'unified.receive_return(uuid,integer,bigint,uuid,text)', 'EXECUTE') THEN
            RAISE EXCEPTION '交接权限越界';
        END IF;
    END IF;
    FOR app, other, home IN VALUES ('itsp_app', 'shop', 'public'), ('shop_app', 'public', 'shop') LOOP
        IF has_database_privilege(app, current_database(), 'CREATE, TEMP')
           OR NOT has_schema_privilege(app, 'unified', 'USAGE')
           OR NOT EXISTS (SELECT FROM pg_db_role_setting
                          WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = current_database())
                            AND setrole = app::regrole AND ('search_path=' || home) = ANY(setconfig))
           OR EXISTS (SELECT FROM pg_namespace WHERE nspname IN ('public', 'shop', 'unified')
                      AND has_schema_privilege(app, oid, 'CREATE'))
           OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
                      WHERE n.nspname IN ('public', 'shop') AND c.relkind IN ('r','p','v','m','f')
                        AND (has_table_privilege(app, c.oid, 'TRUNCATE, TRIGGER')
                             OR ((n.nspname = other OR c.relname = 'alembic_version')
                                 AND (has_table_privilege(app, c.oid, 'DELETE')
                                      OR has_any_column_privilege(
                                          app, c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')))))
           OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
                      WHERE n.nspname = other AND c.relkind = 'S'
                        -- Planner can evaluate privilege functions before relkind predicates.
                        AND CASE WHEN c.relkind = 'S' THEN
                            has_sequence_privilege(app, c.oid, 'USAGE, SELECT, UPDATE')
                        ELSE false END) THEN
            RAISE EXCEPTION '% 有越权或缺少契约权限', app;
        END IF;
    END LOOP;
END
$test$;

SET LOCAL ROLE itsp_app;
SET LOCAL search_path TO public;
SELECT id FROM sys_user LIMIT 0;
SELECT similarity('PN', 'PN'), part_search_normalize('PN');
SELECT id FROM unified.shop_directory LIMIT 0;
\if :has_returns
SELECT receipt_id FROM unified.return_capacity LIMIT 0;
\endif
DO $test$
BEGIN
    PERFORM 1 FROM shop.users LIMIT 0;
    RAISE EXCEPTION '主站能读商城用户';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END
$test$;

SET LOCAL ROLE shop_app;
SET LOCAL search_path TO shop;
SELECT id FROM users LIMIT 0;
SELECT public.word_similarity('PN', 'PN'), catalog_trim(' PN ');
SELECT unified.shop_principal('invalid');
\if :has_returns
SELECT handoff_id FROM unified.shop_return_handoffs LIMIT 0;
\endif
DO $test$
BEGIN
    IF to_regclass('sys_user') IS NOT NULL THEN
        RAISE EXCEPTION '商城可解析主站表';
    END IF;
    PERFORM 1 FROM public.sys_user LIMIT 0;
    RAISE EXCEPTION '商城能读主站用户';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END
$test$;
ROLLBACK;
