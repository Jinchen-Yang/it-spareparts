"""按稳定 SKU 清单对账，补偿已过账但本地丢失的响应，并收紧已有在售数量。"""

import argparse
import logging
import time
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.cycle_sell_models import CycleSellListing
from app.db import Database
from app.models import SKU, now_utc
from app.services.warehouse import WarehouseError, project_balances, read_balances, recover_binding
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.xgj.listing_offer import queue_sold_out

logger = logging.getLogger(__name__)


def restrict_sales(sessions, settings, rows):
    if (
        not rows
        or not settings.xgj_open_api_ready
        or not getattr(settings, "xgj_auto_stock_cap_enabled", False)
    ):
        return 0
    from app.xgj.order_inbox import shortage_ids
    from app.xgj.shops import available_shops

    with sessions.begin() as db:
        valid_shops = available_shops(db, settings)
        published_rows = db.execute(
            select(
                CycleSellListing.sku_id,
                CycleSellListing.shop_login,
                CycleSellListing.publish_detail,
            )
            .where(
                CycleSellListing.sku_id.in_(rows.keys()),
                CycleSellListing.part_id.is_(None),
                CycleSellListing.publish_status == "published",
            )
            .order_by(CycleSellListing.sku_id, CycleSellListing.shop_login)
        ).all()
        shortage = shortage_ids(db, list({row.sku_id for row in published_rows}))
        queued = 0
        for row in published_rows:
            shop = row.shop_login or (
                row.publish_detail.get("shop") if isinstance(row.publish_detail, dict) else None
            )
            if not isinstance(shop, str) or not shop.strip():
                logger.warning("已发布商品缺少店铺，暂缓降量 %s", row.sku_id)
                continue
            shop = shop.strip()
            if shop not in valid_shops:
                logger.warning("已发布商品所属店铺不可用，跳过降量 %s %s", row.sku_id, shop)
                continue
            limit = 0 if row.sku_id in shortage else rows[row.sku_id].available
            if queue_sold_out(db, row.sku_id, shop, limit):
                queued += 1
        return queued


def _pending(sessions):
    """按 PN 分页读取旧超时单，网络请求期间不持有事务。"""
    cutoff = now_utc() - timedelta(minutes=1)
    last = None
    while True:
        with sessions() as db:
            query = (
                select(WarehouseBinding.pn_id, WarehouseBinding.request_id)
                .where(WarehouseBinding.completed.is_(False), WarehouseBinding.created_at < cutoff)
                .order_by(WarehouseBinding.pn_id)
                .limit(100)
            )
            if last is not None:
                query = query.where(WarehouseBinding.pn_id > last)
            rows = db.execute(query).all()
        if not rows:
            return
        last = rows[-1].pn_id
        yield from rows


def reconcile(sessions, settings):
    last = None
    checked = queued = unknown = 0
    while True:
        with sessions() as db:
            query = (
                select(WarehouseSku.sku_id, WarehouseBinding.local_stock)
                .join(SKU, SKU.id == WarehouseSku.sku_id)
                .outerjoin(WarehouseBinding, WarehouseBinding.pn_id == SKU.pn_id)
                .order_by(WarehouseSku.sku_id)
                .limit(200)
            )
            if last is not None:
                query = query.where(WarehouseSku.sku_id > last)
            page = db.execute(query).all()
        if not page:
            break
        last = page[-1].sku_id
        ids = [r.sku_id for r in page if r.local_stock == (settings.inventree_backend == "shop")]
        if len(ids) != len(page):
            logger.error("仓库配置与绑定来源不符，已跳过 %s 条", len(page) - len(ids))
            unknown += len(page) - len(ids)
        source = sessions if settings.inventree_backend == "shop" else settings
        rows = read_balances(source, ids)
        if missing := set(ids) - rows.keys():
            logger.error(
                "已绑定 SKU 在仓库缺失，未修改缓存。首条 %s，共 %s 条", min(missing), len(missing)
            )
            unknown += len(missing)
        try:
            if settings.inventree_backend == "external":
                project_balances(sessions, list(rows.values()))
            checked += len(rows)
            queued += restrict_sales(sessions, settings, rows)
        except Exception:
            logger.exception("本页投影或挂牌核对失败，下一轮继续。页末 %s", last)
            unknown += len(rows)
    pending = _pending(sessions) if settings.inventree_backend == "external" else ()
    for pn_id, request_id in pending:
        try:
            if not recover_binding(sessions, settings, pn_id, request_id):
                unknown += 2
                logger.warning("仓库未查到期初，请按原单核对 %s", request_id)
        except WarehouseError as exc:
            unknown += 2
            logger.error("仓库无法确认期初 %s %s", request_id, exc.code)
            if exc.status_code >= 500:
                raise
    return {"checked": checked, "queued": queued, "unknown": unknown}


def main():
    parser = argparse.ArgumentParser(description="商城库存对账与自动降量")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if not settings.inventree_enabled:
        logger.error("尚未启用库房管理")
        return 2
    db = Database(settings)
    try:
        while True:
            try:
                report = reconcile(db.sessions, settings)
                logger.info("库存核对 %s", report)
                failed = bool(report["unknown"])
            except WarehouseError as exc:
                logger.error("库房管理核对失败 %s", exc.code)
                failed = True
            if args.once:
                return int(failed)
            time.sleep(settings.inventree_reconcile_seconds)
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
