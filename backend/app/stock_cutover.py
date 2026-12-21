"""只读查验商城切仓风险。旧账、仓库和上游仍须按实物核对。"""

import argparse
import json
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import Database
from app.stock_guard import managed

# 每项只选业务主键。避免打印凭据、原始单元格、SN、订单号或上游响应。
BLOCKERS = {
    "open_merges": """
        SELECT id FROM pn_merge WHERE status IN ('queued','running','failed')
    """,
    "pending_repairs": """
        SELECT delivery_id FROM cycle_sell_delivery
         WHERE NOT stock_applied AND status='blocked'
    """,
    "repair_ledger_mismatch": """
        SELECT d.delivery_id FROM cycle_sell_delivery d
        LEFT JOIN stock_txn t ON t.external_reference=CAST(d.delivery_id AS text)
        LEFT JOIN sku s ON s.id=t.sku_id
        WHERE d.stock_applied IS DISTINCT FROM (d.status='applied')
           OR d.stock_applied IS DISTINCT FROM (t.id IS NOT NULL)
           OR (d.stock_applied AND (t.kind<>'in' OR t.qty<>d.qty OR s.grade<>d.condition_bucket))
    """,
    "incomplete_grades": """
        SELECT p.id FROM pn p LEFT JOIN sku s ON s.pn_id=p.id
        WHERE p.catalog_active AND p.merged_into_id IS NULL
        GROUP BY p.id HAVING count(s.id)<>2
    """,
    "legacy_balance_mismatch": """
        SELECT s.id FROM sku s
        LEFT JOIN stock_txn t ON t.sku_id=s.id
        WHERE NOT EXISTS(SELECT FROM warehouse_sku w WHERE w.sku_id=s.id)
        GROUP BY s.id HAVING s.qty_on_hand<>coalesce(sum(t.qty),0)
    """,
    "pending_bindings": """
        SELECT pn_id FROM warehouse_binding WHERE NOT completed
    """,
    "projection_mismatch": """
        SELECT s.id FROM sku s
        LEFT JOIN warehouse_binding b ON b.pn_id=s.pn_id
        LEFT JOIN warehouse_sku w ON w.sku_id=s.id
        WHERE (b.completed AND w.sku_id IS NULL)
           OR (w.sku_id IS NOT NULL AND (b.completed IS NOT TRUE OR w.tracked<>b.tracked
                                         OR w.on_hand<>s.qty_on_hand))
    """,
    "local_bin_mismatch": """
        SELECT w.sku_id FROM warehouse_sku w JOIN sku s ON s.id=w.sku_id
        JOIN warehouse_binding b ON b.pn_id=s.pn_id
        LEFT JOIN warehouse_position p ON p.sku_id=w.sku_id
        WHERE b.local_stock GROUP BY w.sku_id
        HAVING w.on_hand<>coalesce(sum(p.quantity),0)
           OR w.reserved<>coalesce(sum(p.reserved),0)
           OR w.available<>coalesce(sum(p.quantity-p.reserved) FILTER (WHERE p.location<>'HOLD'),0)
    """,
    "local_reservation_mismatch": """
        WITH held AS (
            SELECT r.sku_id, entry.key, sum(entry.value::bigint) AS quantity
            FROM warehouse_reservation r, jsonb_each_text(r.allocation) entry
            WHERE r.state='reserved' GROUP BY r.sku_id, entry.key
        )
        SELECT coalesce(p.sku_id,h.sku_id) FROM warehouse_position p
        FULL JOIN held h ON h.sku_id=p.sku_id AND h.key=p.id::text
        WHERE coalesce(p.reserved,0)<>coalesce(h.quantity,0)
    """,
    "unsettled_listings": """
        SELECT id FROM xgj_publish_job
        WHERE status IN ('queued','running') OR result->>'needs_review'='true'
    """,
    "unsettled_orders": """
        SELECT sku_id FROM xgj_stock_order
        WHERE sync_status IN ('pending','review') OR stock_status='reserved'
    """,
}

REVIEW = {
    "repair_conflicts": """
        SELECT delivery_id FROM cycle_sell_delivery WHERE status='conflict'
    """,
    "import_previews": """
        SELECT id FROM import_batch WHERE status='previewed' AND rows>0
    """,
    "pending_workbook_moves": """
        SELECT id FROM workbook_edit WHERE status='previewed' AND expires_at>now()
        AND jsonb_array_length(plan->'stock_changes')>0
    """,
    "projection_backlog": "SELECT id FROM nocodb_projection_dirty",
    "projection_dead_letters": "SELECT event_id FROM nocodb_projection_dead_letter",
    "existing_listings": """
        SELECT id FROM cycle_sell_listing WHERE external_listing_id IS NOT NULL OR reserved_qty>0
    """,
    "inactive_with_stock": """
        SELECT s.id FROM sku s JOIN pn p ON p.id=s.pn_id
        WHERE s.qty_on_hand>0 AND (NOT p.catalog_active OR p.merged_into_id IS NOT NULL)
    """,
    "unbound_with_stock": """
        SELECT s.id FROM sku s WHERE s.qty_on_hand>0 AND
        NOT EXISTS(SELECT FROM warehouse_binding b WHERE b.pn_id=s.pn_id)
    """,
}


def report(sessions, limit: int = 10, *, backend: str | None = None) -> dict:
    """在新的只读快照中计数和采样，limit 不影响总数。"""
    if not 0 <= limit <= 1000:
        raise ValueError("每类最多展示 1000 个编号")
    with sessions() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        result = {
            "inventree_enabled": managed(session),
            "snapshot": session.scalar(text("SELECT now()")).isoformat(),
            "stock": [
                dict(row)
                for row in session.execute(
                    text("""
                    SELECT s.grade, coalesce(b.completed, false) AS bound, count(*) AS skus,
                           sum(s.qty_on_hand) AS units
                    FROM sku s LEFT JOIN warehouse_binding b ON b.pn_id=s.pn_id
                    GROUP BY s.grade, coalesce(b.completed, false)
                    ORDER BY s.grade, bound
                """)
                ).mappings()
            ],
            "blockers": {},
            "review": {},
        }
        blockers = BLOCKERS.copy()
        if backend is not None:
            blockers["wrong_backend"] = (
                "SELECT pn_id FROM warehouse_binding WHERE local_stock<>:local_stock"
            )
            result["backend"] = backend
        for group, checks in (("blockers", blockers), ("review", REVIEW)):
            for name, sql in checks.items():
                # SQL 全部来自上面的常量。窗口计数避免重复扫描库存流水。
                rows = session.execute(
                    text(f"SELECT id, count(*) OVER() FROM ({sql}) x(id) ORDER BY id LIMIT :size"),
                    {"size": max(1, limit), "local_stock": backend == "shop"},
                ).all()
                result[group][name] = {
                    "count": rows[0][1] if rows else 0,
                    "ids": [str(row[0]) for row in rows[:limit] if row[0] is not None],
                }
        result["blocked"] = any(item["count"] for item in result["blockers"].values())
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10, help="每类展示的业务主键数，0 至 1000")
    args = parser.parse_args()
    if not 0 <= args.limit <= 1000:
        parser.error("--limit 必须介于 0 与 1000 之间")
    try:
        settings = get_settings()
        database = Database(settings)
    except (SQLAlchemyError, ValueError):
        print("切仓核查失败。请检查后端数据库连接配置。", file=sys.stderr)
        return 2
    try:
        result = report(database.sessions, args.limit, backend=settings.inventree_backend)
    except SQLAlchemyError:
        print("切仓核查失败。请核对数据库、访问权限、迁移版本和查询超时。", file=sys.stderr)
        return 2
    finally:
        database.dispose()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["blocked"])


if __name__ == "__main__":
    raise SystemExit(main())
