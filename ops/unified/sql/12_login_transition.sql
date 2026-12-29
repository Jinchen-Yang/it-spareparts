-- D-0088。仅在统一生产停写且完成备份后由安装账号执行，接在 10_identity.sql 后。
-- 所有登记、旧凭据停用和通知同事务提交。重放仅刷新函数和触发器，不重开名单。
BEGIN;
SET LOCAL search_path TO pg_catalog;
GRANT SELECT (locked_until) ON public.sys_user TO unified_owner;
SET LOCAL ROLE unified_owner;

-- 即使一个候选都没有也封存。登记表、匿名排除计数及下方视图均不授权给应用。
CREATE TABLE IF NOT EXISTS unified.login_transition_batch (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS unified.login_transition_exclusions (
    reason text PRIMARY KEY,
    total bigint NOT NULL CHECK (total > 0)
);
CREATE TABLE IF NOT EXISTS unified.login_transition (
    user_id integer PRIMARY KEY,
    shop_user_id uuid UNIQUE NOT NULL,
    username text NOT NULL,
    display_name text NOT NULL,
    token_version integer NOT NULL,
    verifier text,
    source text CHECK (source IN ('main', 'shop')),
    resolved_at timestamptz,
    acknowledged_at timestamptz,
    revoked_at timestamptz,
    CHECK ((source IS NOT NULL) = (resolved_at IS NOT NULL)),
    CHECK (acknowledged_at IS NULL OR resolved_at IS NOT NULL),
    CHECK (num_nonnulls(verifier, resolved_at, revoked_at) = 1)
);
REVOKE ALL ON unified.login_transition_batch, unified.login_transition_exclusions,
    unified.login_transition FROM PUBLIC;

-- 登记和首次选择复用同一身份条件。保留名、系统与内测账号均不参与。
-- 两侧在用人员按显示名和规范化登录名分别排重，不依赖绑定顺序。
CREATE OR REPLACE VIEW unified.login_pairs WITH (security_barrier = true) AS
SELECT u.id AS user_id, s.id AS shop_user_id, u.username, btrim(u.display_name) AS display_name,
       u.token_version, u.locked_until
FROM public.sys_user u
JOIN unified.memberships m ON m.user_id = u.id
JOIN shop.users s ON s.id = m.shop_user_id
WHERE u.is_active AND u.deleted_at IS NULL AND s.active
  AND m.itsp AND m.shop AND NOT m.pending
  AND u.username = s.username AND btrim(u.username) <> ''
  AND lower(btrim(u.username)) !~ '^(admin$|boss$|admin_t[0-9]+$|itsp-|nocodb)'
  AND btrim(u.display_name) <> '' AND NOT starts_with(btrim(u.display_name), '内测')
  AND btrim(u.display_name) = btrim(s.display_name)
  AND NOT EXISTS (
      SELECT FROM public.sys_user x
      WHERE x.is_active AND x.deleted_at IS NULL AND x.id <> u.id
        AND (btrim(x.display_name) = btrim(u.display_name)
             OR lower(btrim(x.username)) = lower(btrim(u.username)))
  )
  AND NOT EXISTS (
      SELECT FROM shop.users x
      WHERE x.active AND x.id <> s.id
        AND (btrim(x.display_name) = btrim(s.display_name)
             OR lower(btrim(x.username)) = lower(btrim(s.username)))
  );
REVOKE ALL ON unified.login_pairs FROM PUBLIC;

-- 仅安装角色在封存时读取原表。统一角色不获得商城密码列、访问日志或审计表的读取权。
RESET ROLE;
DO $enroll$
DECLARE
    cutover constant timestamptz := '2026-12-29 00:55:00+08';
BEGIN
    INSERT INTO unified.login_transition_batch DEFAULT VALUES ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    LOCK TABLE public.sys_user, unified.memberships, shop.users, shop.auth_session
        IN SHARE ROW EXCLUSIVE MODE;
    WITH eligible AS (
        SELECT p.*, s.password_hash,
               (coalesce(u.last_login_at >= cutover, false)
                OR EXISTS (
                    SELECT FROM public.sys_access_log l
                    WHERE l.username = p.username AND l.action = 'login_success'
                      AND l.created_at >= cutover
                )
                -- 审计快照不记录版本增量，单人、批量、模板同步均保守保留主站。
                OR EXISTS (
                    SELECT FROM public.sys_audit_log a
                    WHERE a.entity_type = 'sys_user' AND a.entity_id = p.user_id
                      AND a.operated_at >= cutover
                      AND a.action IN ('account_reset_password', 'account_change_password',
                                       'account_update', 'account_bulk_update', 'account_template_sync',
                                       'account_set_active', 'account_delete', 'account_restore',
                                       'unified_membership')
                )) AS keep_main
          FROM unified.login_pairs p
          JOIN public.sys_user u ON u.id = p.user_id
          JOIN shop.users s ON s.id = p.shop_user_id
         WHERE u.created_at < cutover AND s.created_at < cutover
           AND starts_with(s.password_hash, '$argon2id$')
    )
    INSERT INTO unified.login_transition
        (user_id, shop_user_id, username, display_name, token_version, verifier, source, resolved_at)
    SELECT user_id, shop_user_id, username, display_name, token_version,
           CASE WHEN NOT keep_main THEN password_hash END,
           CASE WHEN keep_main THEN 'main' END,
           CASE WHEN keep_main THEN clock_timestamp() END
      FROM eligible;

    -- 以商城账号为单位，排除原因互斥，重放不随此后的账号变动重新统计。
    -- 统一后新建商城账号单列，不能计入待选或历史例外。这里只保存分类和人数。
    INSERT INTO unified.login_transition_exclusions (reason, total)
    SELECT CASE
             WHEN s.created_at >= cutover THEN 'new_shop'
             WHEN u.created_at >= cutover THEN 'new_main'
             WHEN NOT s.active OR NOT u.is_active OR u.deleted_at IS NOT NULL THEN 'inactive'
             WHEN m.user_id IS NULL THEN 'unbound'
             WHEN NOT m.shop OR NOT m.itsp OR m.pending THEN 'module_restricted'
             WHEN lower(btrim(u.username)) ~ '^(admin$|boss$|admin_t[0-9]+$|itsp-|nocodb)'
                  OR starts_with(btrim(u.display_name), '内测') THEN 'nonpersonal'
             WHEN u.username <> s.username OR btrim(u.username) = '' THEN 'login_mismatch'
             WHEN nullif(btrim(u.display_name), '') IS NULL
                  OR btrim(u.display_name) IS DISTINCT FROM btrim(s.display_name) THEN 'name_mismatch'
             WHEN NOT starts_with(s.password_hash, '$argon2id$') THEN 'no_legacy_password'
             ELSE 'ambiguous'
           END, count(*)
      FROM shop.users s
      LEFT JOIN unified.memberships m ON m.shop_user_id = s.id
      LEFT JOIN public.sys_user u ON u.id = m.user_id
      LEFT JOIN unified.login_transition t ON t.shop_user_id = s.id
     WHERE t.user_id IS NULL
     GROUP BY 1;

    UPDATE shop.users s SET password_hash = '!'
      FROM unified.login_transition t WHERE s.id = t.shop_user_id;
    DELETE FROM shop.auth_session a USING unified.login_transition t
      WHERE a.user_id = t.shop_user_id;
END
$enroll$;

SET LOCAL ROLE unified_owner;

-- 主站登录先持有目标 sys_user 行锁，沿用原锁定与失败计数。
-- 只允许同一事务的当前候选参与两次校验，不向目录暴露任何验证值。
CREATE OR REPLACE FUNCTION unified.login_candidate(target_id integer) RETURNS text
LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    candidate text;
    until_time timestamptz;
BEGIN
    IF NOT EXISTS (
        SELECT FROM unified.login_transition WHERE user_id = target_id AND verifier IS NOT NULL
    ) THEN
        RETURN NULL;
    END IF;
    SELECT t.verifier, p.locked_until INTO candidate, until_time
      FROM unified.login_transition t
      JOIN unified.memberships m ON m.user_id = t.user_id AND m.shop_user_id = t.shop_user_id
      JOIN shop.users s ON s.id = t.shop_user_id
      JOIN unified.login_pairs p ON p.user_id = t.user_id AND p.shop_user_id = t.shop_user_id
        AND p.username = t.username AND p.display_name = t.display_name
        AND p.token_version = t.token_version
     WHERE t.user_id = target_id AND t.verifier IS NOT NULL
     FOR UPDATE OF m, s, t;
    IF NOT FOUND THEN
        UPDATE unified.login_transition SET verifier = NULL, revoked_at = clock_timestamp()
         WHERE user_id = target_id AND verifier IS NOT NULL;
        RETURN NULL;
    END IF;
    IF until_time > statement_timestamp() THEN
        RETURN NULL;
    END IF;
    RETURN candidate;
END
$$;

-- 调用方先核验选中的密码。只有本函数返回 true 才能签发该裁定的会话。
CREATE OR REPLACE FUNCTION unified.resolve_login(target_id integer, chosen text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF chosen IS NULL OR chosen NOT IN ('main', 'shop')
       OR unified.login_candidate(target_id) IS NULL THEN
        RETURN false;
    END IF;
    UPDATE unified.login_transition SET verifier = NULL, source = chosen, resolved_at = clock_timestamp()
     WHERE user_id = target_id AND verifier IS NOT NULL;
    RETURN FOUND;
END
$$;

CREATE OR REPLACE FUNCTION unified.login_notice(target_id integer) RETURNS boolean
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM unified.login_transition t
         WHERE t.user_id = target_id AND t.resolved_at IS NOT NULL AND t.acknowledged_at IS NULL
    )
$$;

CREATE OR REPLACE FUNCTION unified.ack_login_notice(target_id integer) RETURNS void
LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    UPDATE unified.login_transition SET acknowledged_at = clock_timestamp()
     WHERE user_id = target_id AND resolved_at IS NOT NULL AND acknowledged_at IS NULL
$$;

REVOKE ALL ON FUNCTION unified.login_candidate(integer), unified.resolve_login(integer,text),
    unified.login_notice(integer), unified.ack_login_notice(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unified.login_candidate(integer), unified.resolve_login(integer,text),
    unified.login_notice(integer), unified.ack_login_notice(integer) TO itsp_app;

-- 触发器只抹除待选值。已裁定账号的会话版本变化和通知读回执相互独立。
CREATE OR REPLACE FUNCTION unified.revoke_login_choice() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_SCHEMA = 'public' THEN
        UPDATE unified.login_transition SET verifier = NULL, revoked_at = clock_timestamp()
         WHERE user_id = OLD.id AND verifier IS NOT NULL;
    ELSIF TG_TABLE_SCHEMA = 'shop' THEN
        UPDATE unified.login_transition SET verifier = NULL, revoked_at = clock_timestamp()
         WHERE shop_user_id = OLD.id AND verifier IS NOT NULL;
    ELSE
        UPDATE unified.login_transition SET verifier = NULL, revoked_at = clock_timestamp()
         WHERE user_id = OLD.user_id AND verifier IS NOT NULL;
    END IF;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION unified.revoke_login_choice() FROM PUBLIC;

-- 其他在用人员造成的重名也终止待选。后续移走重名人不恢复旧凭据。
CREATE OR REPLACE FUNCTION unified.revoke_conflicting_login() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE unified.login_transition t SET verifier = NULL, revoked_at = clock_timestamp()
     WHERE t.verifier IS NOT NULL
       AND (t.display_name = btrim(NEW.display_name)
            OR lower(btrim(t.username)) = lower(btrim(NEW.username)))
       AND CASE WHEN TG_TABLE_SCHEMA = 'public'
                THEN t.user_id::text ELSE t.shop_user_id::text END <> NEW.id::text;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION unified.revoke_conflicting_login() FROM PUBLIC;

RESET ROLE;
CREATE OR REPLACE TRIGGER revoke_pending_login
AFTER UPDATE OF token_version, password_hash, username, display_name, is_active, deleted_at,
                role, last_login_at OR DELETE ON public.sys_user
FOR EACH ROW EXECUTE FUNCTION unified.revoke_login_choice();
CREATE OR REPLACE TRIGGER revoke_pending_login
AFTER UPDATE OF password_hash, username, display_name, role, active, can_view_purchase
   OR DELETE ON shop.users
FOR EACH ROW EXECUTE FUNCTION unified.revoke_login_choice();
CREATE OR REPLACE TRIGGER revoke_pending_login
AFTER UPDATE OR DELETE ON unified.memberships
FOR EACH ROW EXECUTE FUNCTION unified.revoke_login_choice();
CREATE OR REPLACE TRIGGER revoke_conflicting_login
AFTER INSERT OR UPDATE OF username, display_name, is_active, deleted_at ON public.sys_user
FOR EACH ROW WHEN (NEW.is_active AND NEW.deleted_at IS NULL)
EXECUTE FUNCTION unified.revoke_conflicting_login();
CREATE OR REPLACE TRIGGER revoke_conflicting_login
AFTER INSERT OR UPDATE OF username, display_name, active ON shop.users
FOR EACH ROW WHEN (NEW.active) EXECUTE FUNCTION unified.revoke_conflicting_login();
COMMIT;
