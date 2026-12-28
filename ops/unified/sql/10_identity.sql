-- D-0085。两套应用迁移完毕后，以安装账号执行。
BEGIN;
SET LOCAL search_path TO pg_catalog;
GRANT SELECT (id, username, display_name, token_version, is_active, deleted_at, role),
      REFERENCES (id) ON public.sys_user TO unified_owner;
GRANT SELECT (id, username, display_name, role, active, can_view_purchase),
      REFERENCES (id),
      INSERT (id, username, password_hash, display_name, role, active, can_view_purchase, created_at),
      UPDATE (display_name, role, active, can_view_purchase) ON shop.users TO unified_owner;
GRANT SELECT (user_id), DELETE ON shop.auth_session TO unified_owner;
GRANT INSERT (id, actor_id, action, entity, entity_id, detail, created_at)
      ON shop.audit_log TO unified_owner;
GRANT SELECT (request_id, actor_id, status), UPDATE (status)
      ON shop.manual_research_request TO unified_owner;
GRANT SELECT (id, manual_request_id, status),
      UPDATE (status, error, finished_at, lease_token, locked_until, updated_at)
      ON shop.agent_job TO unified_owner;
GRANT SELECT (job_id, status), UPDATE (status, error, finished_at)
      ON shop.agent_run TO unified_owner;

SET LOCAL ROLE unified_owner;

-- 无行 = 仅主站。停用也保留绑定，防止把历史审计与新员工混在一起。
CREATE TABLE IF NOT EXISTS unified.memberships (
    user_id integer PRIMARY KEY REFERENCES public.sys_user(id),
    shop_user_id uuid UNIQUE NOT NULL REFERENCES shop.users(id),
    itsp boolean NOT NULL,
    shop boolean NOT NULL,
    CHECK (itsp OR shop)
);
-- 在职老员工首次关联仍停用的新主站身份时，只登记待激活映射。
ALTER TABLE unified.memberships ADD COLUMN IF NOT EXISTS pending boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS unified.sessions (
    token_digest text PRIMARY KEY CHECK (token_digest ~ '^[0-9a-f]{64}$'),
    cookie_digest text UNIQUE NOT NULL CHECK (cookie_digest ~ '^[0-9a-f]{64}$'),
    user_id integer NOT NULL REFERENCES public.sys_user(id) ON DELETE CASCADE,
    token_version integer NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user_id ON unified.sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_expires_at ON unified.sessions(expires_at);
REVOKE ALL ON unified.memberships, unified.sessions FROM PUBLIC;
GRANT SELECT ON unified.memberships TO itsp_app;
GRANT SELECT, INSERT, DELETE ON unified.sessions TO itsp_app;

-- 只向主站人员管理开放身份列。不得返回口令散列或商城业务字段。
CREATE OR REPLACE VIEW unified.shop_directory WITH (security_barrier = true) AS
SELECT id, username, display_name, role, active, can_view_purchase
FROM shop.users
WHERE lower(username) NOT IN (
    'itsp-catalog', 'itsp-follow-merge', 'itsp-gallery-integration', 'itsp-nocodb-bridge'
);
REVOKE ALL ON unified.shop_directory FROM PUBLIC;
GRANT SELECT ON unified.shop_directory TO itsp_app;

-- 商城经办人和人工任务校验只需可用的商城 UUID，不公开主站人员信息。
CREATE OR REPLACE VIEW unified.active_shop_users WITH (security_barrier = true) AS
SELECT d.id
FROM unified.memberships m
JOIN public.sys_user u ON u.id = m.user_id
JOIN unified.shop_directory d ON d.id = m.shop_user_id
WHERE m.shop AND NOT m.pending AND u.is_active AND u.deleted_at IS NULL AND d.active
  AND lower(btrim(u.username)) NOT IN (
      'boss', 'itsp-catalog', 'itsp-follow-merge', 'itsp-gallery-integration', 'itsp-nocodb-bridge'
  );
REVOKE ALL ON unified.active_shop_users FROM PUBLIC;
GRANT SELECT ON unified.active_shop_users TO shop_app;

CREATE OR REPLACE FUNCTION unified.shop_principal(digest text) RETURNS uuid
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT m.shop_user_id
    FROM unified.sessions s
    JOIN public.sys_user u ON u.id = s.user_id AND u.token_version = s.token_version
    JOIN unified.memberships m ON m.user_id = s.user_id
    JOIN unified.active_shop_users d ON d.id = m.shop_user_id
    WHERE s.cookie_digest = digest AND s.expires_at > statement_timestamp()
$$;
REVOKE ALL ON FUNCTION unified.shop_principal(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unified.shop_principal(text) TO shop_app;

-- 两条入口都先持有目标 sys_user 行锁。此函数只供下方属主函数内部调用。
-- 全局停用保留模块配置，明确撤销采购价及人工请求。重新启用只恢复模块。
CREATE OR REPLACE FUNCTION unified.apply_shop_status(
    member_id uuid, enabled boolean, new_role text, purchase boolean,
    new_display text, operator_name text, created boolean
) RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    prior record;
    actor uuid;
    details jsonb;
    locked_ids uuid[];
    job record;
    stamp timestamptz;
    cancellation constant text := '发起账号已停用，人工研究请求已取消';
BEGIN
    SELECT username, display_name, role, can_view_purchase
    INTO STRICT prior FROM shop.users WHERE id = member_id FOR UPDATE;

    UPDATE shop.users
       SET display_name = coalesce(new_display, prior.display_name),
           active = enabled, role = new_role, can_view_purchase = purchase
     WHERE id = member_id;

    IF prior.can_view_purchase IS DISTINCT FROM purchase THEN
        SELECT m.shop_user_id INTO actor
          FROM public.sys_user u JOIN unified.memberships m ON u.id = m.user_id
         WHERE u.username = operator_name;
        details := jsonb_build_object(
            'username', prior.username, 'display_name', coalesce(new_display, prior.display_name),
            'itsp_operator', operator_name
        );
        IF NOT enabled THEN
            details := details || jsonb_build_object('reason', 'deactivated');
        ELSIF created THEN
            details := details || jsonb_build_object('on_create', true);
        ELSIF new_role = 'admin' THEN
            details := details || jsonb_build_object('reason', 'promoted_to_admin');
        END IF;
        INSERT INTO shop.audit_log (id, actor_id, action, entity, entity_id, detail, created_at)
        VALUES (gen_random_uuid(), actor,
                CASE WHEN purchase THEN 'user.purchase_grant' ELSE 'user.purchase_revoke' END,
                'user', member_id, details, clock_timestamp());
    END IF;

    IF NOT enabled OR (prior.role = 'admin' AND new_role <> 'admin') THEN
        DELETE FROM shop.auth_session WHERE user_id = member_id;
    END IF;
    IF enabled THEN
        RETURN;
    END IF;

    -- 对齐商城 cancel_actor_requests。先按 id 顺序取齐 job 行锁，再逐个锁请求、
    -- 终止有效租约及运行中的 run。不反向拿 PN 锁，不改变历史完成或失败的任务。
    SELECT array_agg(locked.id) INTO locked_ids FROM (
        SELECT j.id FROM shop.agent_job j
        JOIN shop.manual_research_request r ON r.request_id = j.manual_request_id
        WHERE r.actor_id = member_id AND r.status IN ('queued', 'running')
        ORDER BY j.id FOR UPDATE OF j
    ) AS locked;
    FOR job IN
        SELECT id, manual_request_id FROM shop.agent_job WHERE id = ANY(locked_ids) ORDER BY id
    LOOP
        PERFORM 1 FROM shop.manual_research_request
         WHERE request_id = job.manual_request_id FOR UPDATE;
        UPDATE shop.manual_research_request SET status = 'cancelled'
         WHERE request_id = job.manual_request_id AND status IN ('queued', 'running');
        stamp := clock_timestamp();
        UPDATE shop.agent_job SET status = 'cancelled', error = cancellation, finished_at = stamp,
                                  lease_token = NULL, locked_until = NULL, updated_at = stamp
         WHERE id = job.id AND status IN ('queued', 'running');
        IF FOUND THEN
            UPDATE shop.agent_run SET status = 'expired', error = cancellation, finished_at = stamp
             WHERE job_id = job.id AND status IN ('running', 'waiting_cloud');
        END IF;
    END LOOP;
END
$$;
REVOKE ALL ON FUNCTION unified.apply_shop_status(uuid,boolean,text,boolean,text,text,boolean) FROM PUBLIC;

CREATE OR REPLACE FUNCTION unified.sync_account_status() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    bound record;
    enabled boolean;
    new_display text;
BEGIN
    SELECT m.shop_user_id, m.shop, m.pending, d.role, d.can_view_purchase INTO bound
      FROM unified.memberships m JOIN unified.shop_directory d ON d.id = m.shop_user_id
     WHERE m.user_id = NEW.id FOR UPDATE OF d;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    IF NEW.display_name IS DISTINCT FROM OLD.display_name THEN
        new_display := coalesce(nullif(btrim(NEW.display_name), ''), NEW.username);
    END IF;
    IF NEW.is_active IS DISTINCT FROM OLD.is_active OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
        enabled := NEW.is_active AND NEW.deleted_at IS NULL AND bound.shop;
        IF bound.pending THEN
            UPDATE unified.memberships SET pending = false WHERE user_id = NEW.id;
            IF enabled THEN
                -- 原员工状态、角色、采购价与研究授权均保持原样。
                IF new_display IS NOT NULL THEN
                    UPDATE shop.users SET display_name = new_display WHERE id = bound.shop_user_id;
                END IF;
                RETURN NEW;
            END IF;
        END IF;
        PERFORM unified.apply_shop_status(
            bound.shop_user_id, enabled, bound.role, enabled AND bound.role <> 'admin'
            AND bound.can_view_purchase, new_display,
            nullif(current_setting('unified.itsp_operator', true), ''), false
        );
    ELSIF new_display IS NOT NULL THEN
        UPDATE shop.users SET display_name = new_display WHERE id = bound.shop_user_id;
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION unified.sync_account_status() FROM PUBLIC;

-- 旧签名不能绕过停用确认和桥接账号保护。
DROP FUNCTION IF EXISTS unified.set_membership(text,integer,uuid,boolean,boolean,text,boolean);

-- 主站已锁定操作者、目标账号及商城管理员名单，再次核对当前实名管理员会话。
-- 仅允许新建、首次显式绑定、原地调整。没有换绑、解绑定或修改既有密码的入口。
CREATE OR REPLACE FUNCTION unified.set_membership(
    actor_digest text, target_id integer, selected_id uuid, enable_itsp boolean,
    enable_shop boolean, shop_role text, purchase boolean, confirm_inactive boolean, bridge_id uuid
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    bound_id uuid;
    target_name text;
    target_display text;
    target_active boolean;
    operator_name text;
    created boolean := false;
    staged boolean := false;
BEGIN
    SELECT u.username INTO operator_name FROM unified.sessions s
    JOIN public.sys_user u ON u.id = s.user_id AND u.token_version = s.token_version
    LEFT JOIN unified.memberships m ON m.user_id = u.id
    WHERE s.token_digest = actor_digest AND s.expires_at > statement_timestamp()
      AND u.is_active AND u.deleted_at IS NULL AND u.role = 'admin' AND coalesce(m.itsp, true)
      AND lower(btrim(u.username)) NOT IN (
          'boss', 'itsp-catalog', 'itsp-follow-merge', 'itsp-gallery-integration', 'itsp-nocodb-bridge'
      );
    IF NOT FOUND OR (selected_id IS NOT NULL AND selected_id = bridge_id) THEN
        RETURN false;
    END IF;
    SELECT lower(btrim(username)), coalesce(nullif(btrim(display_name), ''), username), is_active
    INTO target_name, target_display, target_active FROM public.sys_user
    WHERE id = target_id AND deleted_at IS NULL AND (enable_itsp OR role <> 'admin');
    IF NOT FOUND OR NOT (enable_itsp OR enable_shop)
       OR target_name IN (
           'boss', 'itsp-catalog', 'itsp-follow-merge', 'itsp-gallery-integration', 'itsp-nocodb-bridge'
       )
       OR shop_role NOT IN ('admin', 'user')
       OR (purchase AND (NOT enable_shop OR shop_role = 'admin'))
    THEN
        RETURN false;
    END IF;
    SELECT shop_user_id INTO bound_id FROM unified.memberships WHERE user_id = target_id;
    IF FOUND THEN
        IF bound_id IS DISTINCT FROM selected_id OR confirm_inactive
           OR EXISTS (SELECT FROM unified.memberships WHERE user_id = target_id AND pending) THEN
            RETURN false;
        END IF;
    ELSIF selected_id IS NULL THEN
        IF NOT enable_shop OR confirm_inactive OR (purchase AND NOT target_active)
           OR EXISTS (SELECT 1 FROM shop.users WHERE lower(username) = target_name) THEN
            RETURN false;
        END IF;
        bound_id := gen_random_uuid();
        created := true;
        INSERT INTO shop.users
            (id, username, password_hash, display_name, role, active, can_view_purchase, created_at)
        VALUES (bound_id, target_name, '!', target_display, shop_role, false, false, now());
    ELSE
        staged := NOT target_active AND enable_shop;
        SELECT id INTO bound_id FROM unified.shop_directory
        WHERE id = selected_id AND (
            (active AND enable_shop AND NOT confirm_inactive
             AND (NOT staged OR (role = shop_role AND can_view_purchase = purchase)))
            OR (NOT active AND NOT enable_shop AND confirm_inactive AND role = shop_role)
        ) FOR UPDATE;
        IF NOT FOUND OR EXISTS (
            SELECT 1 FROM unified.memberships WHERE shop_user_id = bound_id
        ) THEN
            RETURN false;
        END IF;
    END IF;
    IF NOT target_active AND purchase AND NOT staged THEN
        RETURN false;
    END IF;
    INSERT INTO unified.memberships (user_id, shop_user_id, itsp, shop, pending)
    VALUES (target_id, bound_id, enable_itsp, enable_shop, staged)
    ON CONFLICT (user_id) DO UPDATE SET itsp = excluded.itsp, shop = excluded.shop
        WHERE unified.memberships.shop_user_id = excluded.shop_user_id;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF staged THEN
        RETURN true;
    END IF;
    PERFORM unified.apply_shop_status(
        bound_id, target_active AND enable_shop, shop_role, purchase, NULL, operator_name, created
    );
    RETURN true;
END
$$;
REVOKE ALL ON FUNCTION unified.set_membership(text,integer,uuid,boolean,boolean,text,boolean,boolean,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unified.set_membership(text,integer,uuid,boolean,boolean,text,boolean,boolean,uuid) TO itsp_app;

-- D-0085 补充：未配置成员关系的在用主站人员默认开通商城访问。
-- 仅读 public.sys_user，使用事务咨询锁串行同一 user_id（unified_owner 无 sys_user UPDATE 权限）。
-- 若 unified.memberships 已有行（含管理员显式关闭 shop=false），绝不覆盖。
CREATE OR REPLACE FUNCTION unified.ensure_default_shop_membership(
    target_id integer, bridge_id uuid DEFAULT NULL, allow_privileged_bind boolean DEFAULT true
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target_name text;
    target_display text;
    target_role text;
    bound_id uuid;
    candidate_name text;
BEGIN
    IF target_id IS NULL THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(86704281, target_id);
    IF EXISTS (SELECT 1 FROM unified.memberships WHERE user_id = target_id) THEN
        RETURN;
    END IF;
    SELECT lower(btrim(username)), coalesce(nullif(btrim(display_name), ''), btrim(username)), role
      INTO target_name, target_display, target_role
      FROM public.sys_user
     WHERE id = target_id AND is_active AND deleted_at IS NULL;
    IF NOT FOUND OR target_name = '' OR target_name IN (
        'boss', 'itsp-catalog', 'itsp-follow-merge', 'itsp-gallery-integration', 'itsp-nocodb-bridge'
    ) THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(86704282, hashtext(target_name));
    IF EXISTS (SELECT 1 FROM unified.memberships WHERE user_id = target_id) THEN
        RETURN;
    END IF;
    SELECT d.id INTO bound_id
      FROM unified.shop_directory d
     WHERE lower(btrim(d.username)) = target_name
       AND d.active
       AND (bridge_id IS NULL OR d.id <> bridge_id)
       AND (allow_privileged_bind OR target_role = 'admin' OR (d.role = 'user' AND NOT d.can_view_purchase))
       AND NOT EXISTS (SELECT 1 FROM unified.memberships m WHERE m.shop_user_id = d.id)
     ORDER BY d.id
     LIMIT 1
     FOR UPDATE;
    IF bound_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM unified.memberships WHERE shop_user_id = bound_id
    ) THEN
        bound_id := NULL;
    END IF;
    IF bound_id IS NULL THEN
        candidate_name := target_name;
        IF EXISTS (SELECT 1 FROM shop.users WHERE lower(btrim(username)) = candidate_name) THEN
            candidate_name := left(target_name, 50) || '_' || target_id::text;
            IF EXISTS (SELECT 1 FROM shop.users WHERE lower(btrim(username)) = candidate_name) THEN
                candidate_name := left(target_name, 43) || '_' || target_id::text || '_'
                    || substr(replace(gen_random_uuid()::text, '-', ''), 1, 6);
            END IF;
        END IF;
        bound_id := gen_random_uuid();
        INSERT INTO shop.users
            (id, username, password_hash, display_name, role, active, can_view_purchase, created_at)
        VALUES (
            bound_id, candidate_name, '!', target_display,
            CASE WHEN target_name = 'admin' AND target_role = 'admin' THEN 'admin' ELSE 'user' END,
            true, false, clock_timestamp()
        );
    END IF;
    INSERT INTO unified.memberships (user_id, shop_user_id, itsp, shop, pending)
    VALUES (target_id, bound_id, true, true, false)
    ON CONFLICT DO NOTHING;
END
$$;
REVOKE ALL ON FUNCTION unified.ensure_default_shop_membership(integer, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unified.ensure_default_shop_membership(integer, uuid, boolean) TO itsp_app;

-- 由安装账号在主站表安装触发器，不向 unified_owner 授予主站表写权限。
RESET ROLE;
CREATE OR REPLACE TRIGGER unified_account_status
AFTER UPDATE OF display_name, is_active, deleted_at ON public.sys_user
FOR EACH ROW EXECUTE FUNCTION unified.sync_account_status();
COMMIT;
