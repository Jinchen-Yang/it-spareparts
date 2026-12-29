-- D-0088。安装账号按需执行。只报告状态和数量，不读取校验值或个人字段。
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path TO pg_catalog;

-- 已登记状态随登录与本人确认变化。例外与新增计数固定为首次封存时的值。
SELECT b.sealed_at,
       count(t.user_id) AS enrolled,
       count(t.user_id) FILTER (WHERE t.resolved_at IS NULL AND t.revoked_at IS NULL)
           AS awaiting_first_login,
       count(t.user_id) FILTER (WHERE t.resolved_at IS NOT NULL AND t.acknowledged_at IS NULL)
           AS awaiting_acknowledgement,
       count(t.acknowledged_at) AS acknowledged,
       count(t.revoked_at) AS revoked,
       (SELECT coalesce(sum(total), 0) FROM unified.login_transition_exclusions
         WHERE reason <> 'new_shop') AS legacy_exceptions,
       (SELECT coalesce(sum(total), 0) FROM unified.login_transition_exclusions
         WHERE reason = 'new_shop') AS new_shop
  FROM unified.login_transition_batch b
  LEFT JOIN unified.login_transition t ON true
 GROUP BY b.sealed_at;

-- 原有商城账号排除明细。未绑定、单端新建等仅供复核，不代表可以自动开通权限。
SELECT reason, total FROM unified.login_transition_exclusions
 WHERE reason <> 'new_shop' ORDER BY reason;
ROLLBACK;
