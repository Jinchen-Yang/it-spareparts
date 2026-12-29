-- D-0088。仅在启用 12 且 90_grants 完成后执行，使用实际数据库授权，失败即阻止发布。
BEGIN TRANSACTION READ ONLY;
SET LOCAL search_path TO pg_catalog;
DO $check$
DECLARE
    relation regclass;
    routine regprocedure;
    app name;
BEGIN
    IF (SELECT count(*) FROM unified.login_transition_batch) <> 1 THEN
        RAISE EXCEPTION '登录登记未封存';
    END IF;
    FOREACH relation IN ARRAY ARRAY[
        'unified.login_transition_batch'::regclass,
        'unified.login_transition_exclusions'::regclass,
        'unified.login_transition'::regclass,
        'unified.login_pairs'::regclass
    ] LOOP
        IF (SELECT relowner FROM pg_class WHERE oid = relation) <> 'unified_owner'::regrole THEN
            RAISE EXCEPTION '登录登记属主错误 %', relation;
        END IF;
        FOREACH app IN ARRAY ARRAY['itsp_app', 'shop_app']::name[] LOOP
            IF has_table_privilege(app, relation, 'DELETE, TRUNCATE, TRIGGER')
               OR has_any_column_privilege(app, relation, 'SELECT, INSERT, UPDATE, REFERENCES') THEN
                RAISE EXCEPTION '% 越权访问 %', app, relation;
            END IF;
        END LOOP;
    END LOOP;
    FOREACH routine IN ARRAY ARRAY[
        'unified.login_candidate(integer)'::regprocedure,
        'unified.resolve_login(integer,text)'::regprocedure,
        'unified.login_notice(integer)'::regprocedure,
        'unified.ack_login_notice(integer)'::regprocedure
    ] LOOP
        IF NOT has_function_privilege('itsp_app', routine, 'EXECUTE')
           OR has_function_privilege('shop_app', routine, 'EXECUTE')
           OR NOT EXISTS (
               SELECT FROM pg_proc p WHERE p.oid = routine
                 AND p.proowner = 'unified_owner'::regrole AND p.prosecdef
                 AND 'search_path=pg_catalog, pg_temp' = ANY(p.proconfig)
           ) THEN
            RAISE EXCEPTION '登录函数权限或执行上下文不符合约定 %', routine;
        END IF;
    END LOOP;
    IF has_column_privilege('unified_owner', 'shop.users', 'password_hash', 'SELECT, UPDATE')
       OR has_column_privilege('itsp_app', 'shop.users', 'password_hash', 'SELECT, UPDATE') THEN
        RAISE EXCEPTION '统一身份或主站应用越权读取或改写商城密码列';
    END IF;
END
$check$;
ROLLBACK;
