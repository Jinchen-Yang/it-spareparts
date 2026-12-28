-- D-0085。以安装账号在专用空库执行。允许同一集群、同一组角色重复安装。
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path TO pg_catalog;

DO $bootstrap$
DECLARE
    role_name name;
    login_allowed boolean;
BEGIN
    IF current_database() IN ('template0', 'template1', 'postgres') THEN
        RAISE EXCEPTION '请连接一体化专用业务库';
    END IF;
    FOR role_name, login_allowed IN VALUES
        ('itsp_owner', false), ('shop_owner', false), ('unified_owner', false),
        ('itsp_app', true), ('shop_app', true)
    LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I %s NOINHERIT', role_name,
                           CASE WHEN login_allowed THEN 'LOGIN' ELSE 'NOLOGIN' END);
        END IF;
        -- 同名高权限账号不得复用，也不在此重置集群中已有账号的密码或属性。
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name
                   AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                        OR rolcanlogin <> login_allowed OR rolinherit))
           OR EXISTS (SELECT FROM pg_auth_members WHERE member = role_name::regrole)
           OR EXISTS (SELECT FROM pg_database WHERE datname = current_database()
                      AND datdba = role_name::regrole) THEN
            RAISE EXCEPTION '角色 % 权限或成员关系不符合要求', role_name;
        END IF;
    END LOOP;
    IF EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('public','shop','unified') AND c.relkind IN ('r','p','v','m','f','S')
          AND c.relowner <> CASE n.nspname WHEN 'public' THEN 'itsp_owner'::regrole
                              WHEN 'shop' THEN 'shop_owner'::regrole
                              ELSE 'unified_owner'::regrole END
    ) THEN
        RAISE EXCEPTION '存在其他属主的对象，请在空库安装或检查恢复时的属主映射';
    END IF;
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC, itsp_app, shop_app', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO itsp_app, shop_app', current_database());
    -- 主站费用归属等历史迁移使用临时表。业务账号不需要 TEMP。
    EXECUTE format('GRANT TEMP ON DATABASE %I TO itsp_owner', current_database());
    EXECUTE format('ALTER ROLE itsp_app IN DATABASE %I SET search_path TO public', current_database());
    EXECUTE format('ALTER ROLE shop_app IN DATABASE %I SET search_path TO shop', current_database());
END
$bootstrap$;

CREATE SCHEMA IF NOT EXISTS public AUTHORIZATION itsp_owner;
CREATE SCHEMA IF NOT EXISTS shop AUTHORIZATION shop_owner;
CREATE SCHEMA IF NOT EXISTS unified AUTHORIZATION unified_owner;
ALTER SCHEMA public OWNER TO itsp_owner;
ALTER SCHEMA shop OWNER TO shop_owner;
ALTER SCHEMA unified OWNER TO unified_owner;
REVOKE ALL ON SCHEMA public, shop, unified FROM PUBLIC, itsp_app, shop_app;
GRANT USAGE ON SCHEMA public TO itsp_app, shop_owner, shop_app, unified_owner;
GRANT USAGE ON SCHEMA shop TO shop_app, unified_owner;
GRANT USAGE ON SCHEMA unified TO itsp_app, shop_app;

-- PostgreSQL 默认为 PUBLIC 授予新函数的执行权限。需在创建任何业务函数前关闭。
ALTER DEFAULT PRIVILEGES FOR ROLE itsp_owner, shop_owner, unified_owner
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- 两条迁移链共用一个扩展，商城 0012 需要显式 public.gin_trgm_ops。
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
DO $extension$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_extension WHERE extname = 'pg_trgm'
                   AND extnamespace = 'public'::regnamespace) THEN
        RAISE EXCEPTION 'pg_trgm 必须安装在 public';
    END IF;
END
$extension$;
COMMIT;
