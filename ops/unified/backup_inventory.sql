\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path TO pg_catalog;
SET LOCAL lock_timeout TO '3s';
DO $block$
BEGIN
    IF current_user <> 'installer' OR current_setting('server_version_num')::int / 10000 <> 15
       OR EXISTS (SELECT FROM pg_stat_activity WHERE datname = current_database()
                  AND backend_type = 'client backend' AND pid <> pg_backend_pid())
       OR EXISTS (SELECT FROM pg_prepared_xacts WHERE database = current_database())
       OR pg_is_in_recovery() THEN
        RAISE EXCEPTION 'only a stopped development stack with a PG15 primary can be inspected';
    END IF;
END
$block$;

SELECT jsonb_build_array('head:public', string_agg(version_num, ','))
FROM public.alembic_version;
SELECT jsonb_build_array('head:shop', string_agg(version_num, ','))
FROM shop.alembic_version;

SELECT format('SELECT jsonb_build_array(%L, count(*)) FROM %I.%I',
              'table:' || n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified') AND c.relkind IN ('r','p')
ORDER BY n.nspname, c.relname
\gexec
SELECT format('SELECT jsonb_build_array(%L, jsonb_build_array(last_value, is_called)) FROM %I.%I',
              'sequence:' || n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified') AND c.relkind = 'S'
ORDER BY n.nspname, c.relname
\gexec

SELECT jsonb_build_array('trigger:' || n.nspname || '.' || c.relname || ':' || t.tgname,
                          t.tgenabled)
FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified') AND NOT t.tgisinternal;

SELECT jsonb_build_array('definition:' || n.nspname || '.' || c.relname || ':' || t.tgname,
                          md5(pg_get_triggerdef(t.oid)))
FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified') AND NOT t.tgisinternal;

-- Compare actual module privileges rather than internal role IDs or ACL order.
SELECT jsonb_build_array('relation:' || n.nspname || '.' || c.relname,
       jsonb_build_array(pg_get_userbyid(c.relowner), c.relkind, (
            SELECT jsonb_agg(jsonb_build_array(r, p,
                CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(r::name, c.oid, p)
                     ELSE has_table_privilege(r::name, c.oid, p) END) ORDER BY r, p)
            FROM unnest(ARRAY['itsp_app','shop_app']) r,
                 unnest(CASE WHEN c.relkind = 'S' THEN ARRAY['SELECT','UPDATE','USAGE']
                         ELSE ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']
                        END) p)))
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified') AND c.relkind IN ('r','p','v','m','f','S');

SELECT jsonb_build_array('routine:' || p.oid::regprocedure::text,
       jsonb_build_array(pg_get_userbyid(p.proowner), p.prosecdef,
                        has_function_privilege('itsp_app', p.oid, 'EXECUTE'),
                        has_function_privilege('shop_app', p.oid, 'EXECUTE')))
FROM pg_proc p JOIN pg_namespace n ON p.pronamespace = n.oid
WHERE n.nspname IN ('public','shop','unified');

SELECT jsonb_build_array('constraint:' || n.nspname || '.' || c.relname || ':' || x.conname,
                         jsonb_build_array(x.convalidated, x.condeferrable, x.condeferred))
FROM pg_constraint x JOIN pg_class c ON x.conrelid = c.oid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'shop', 'unified');
COMMIT;
