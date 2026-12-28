"""闲管家订单库存同步。每次只推进一笔订单的一步，外部请求不占用账库锁。"""

import argparse
import logging
import time
from datetime import timedelta
from typing import Annotated
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.cycle_sell_models import CycleSellListing
from app.db import Database
from app.models import now_utc
from app.services.warehouse import WarehouseError, execute_command, read_balances
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.order_inbox import Notice, enabled, enqueue, receipt_id, reservation_id
from app.xgj.order_models import OrderCursor, StockOrder
from app.xgj.shops import available_shops

logger = logging.getLogger(__name__)
RETRIES = 6


# 闲管家 order/detail 当前契约为单 goods。只接受本系统独立挂牌的实物。
Amount = Annotated[int, Field(ge=0, le=2**53 - 1)]


class Goods(BaseModel):
    model_config = ConfigDict(strict=True)
    price: Amount | None = None
    product_id: int = Field(gt=0)
    item_id: int = Field(gt=0)
    outer_id: str = Field(max_length=64)
    quantity: int = Field(ge=1, le=399960)


class Detail(BaseModel):
    model_config = ConfigDict(strict=True)
    order_no: str
    seller_name: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f]+$")
    order_type: int
    order_status: int
    refund_status: int
    order_time: int = Field(gt=0)
    update_time: int = Field(gt=0, le=2**63 - 1)
    consign_time: int | None = Field(default=None, ge=0)
    goods: Goods
    pay_amount: Amount | None = None
    total_amount: Amount | None = None
    express_fee: Amount | None = None
    refund_amount: Amount | None = None
    pay_time: Amount | None = None


class Review(Exception):
    """仅使用本地安全文案。"""


def _claim(sessions: sessionmaker, settings: Settings) -> StockOrder | None:
    with sessions.begin() as session:
        now = now_utc()
        row = session.scalar(
            select(StockOrder)
            .where(
                StockOrder.shop.in_(available_shops(session, settings, for_orders=True)),
                StockOrder.sync_status == "pending",
                StockOrder.wake_at <= now,
            )
            .order_by(StockOrder.wake_at, StockOrder.order_no)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row:
            row.lease = uuid4()
            row.wake_at = now + timedelta(seconds=180)
            session.flush()
            session.expunge(row)
        return row


def _locked(session: Session, job: StockOrder) -> StockOrder | None:
    return session.scalar(
        select(StockOrder)
        .where(
            StockOrder.shop == job.shop,
            StockOrder.order_no == job.order_no,
            StockOrder.lease == job.lease,
        )
        .with_for_update()
    )


def _notice(row: StockOrder) -> tuple[int, int, int]:
    return row.notice_time, row.notice_status, row.notice_refund


def _finish(row: StockOrder, status: str, reason: str | None = None):
    row.lease = None
    row.sync_status = status
    row.reason = reason
    row.wake_at = row.updated_at = now_utc()
    row.attempts = 0


def _failure(sessions, job, reason, *, retry=False, clear=False, shortage=False):
    with sessions.begin() as session:
        row = _locked(session, job)
        if not row:
            return
        if shortage:
            row.shortage = True
        if clear:
            row.pending_action = row.expected_version = None
        if _notice(row) != _notice(job):
            _finish(row, "pending")
            return
        attempts = row.attempts + 1
        again = retry and attempts < RETRIES
        _finish(row, "pending" if again else "review", reason)
        row.attempts = attempts
        if again:
            row.wake_at += timedelta(seconds=min(300, 2**attempts))


def _check_identity(session: Session, row: StockOrder, detail: Detail) -> UUID:
    goods = detail.goods
    try:
        sku_id = UUID(goods.outer_id)
    except ValueError:
        raise Review("商家编码无法对应库存 SKU") from None
    identity = sku_id, str(goods.product_id), str(goods.item_id), goods.quantity
    if row.sku_id is not None:
        if identity != (row.sku_id, row.product_id, row.item_id, row.quantity):
            raise Review("订单商品、挂牌或件数发生变化，请核对原单")
        # 商品后续可能已经下架重发。已关联的订单始终绑定原商品身份。
        return sku_id
    listing = session.scalar(
        select(CycleSellListing).where(
            CycleSellListing.sku_id == sku_id,
            CycleSellListing.part_id.is_(None),
            CycleSellListing.shop_login == row.shop,
            CycleSellListing.external_listing_id == str(goods.product_id),
        )
    )
    saved = listing.publish_detail if listing else {}
    saved_shop = saved.get("shop")
    try:
        outer_matches = UUID(str((saved.get("request") or {}).get("outer_id"))) == sku_id
    except ValueError:
        outer_matches = False
    if (
        saved.get("route") != "xgj_open_api"
        or listing.shop_login != row.shop
        or (saved_shop is not None and saved_shop != row.shop)
        or not outer_matches
        or str((saved.get("result") or {}).get("item_id")) != str(goods.item_id)
    ):
        raise Review("未匹配原店铺、管家商品和闲鱼挂牌，请核对后重试")
    return sku_id


def _plan(row: StockOrder, d: Detail) -> str | None:
    # 11 待付款、12 待发货、21 已发货、22 已完成、23 已退款、24 已关闭。
    # 退款申请不等于取消。退回实物由仓管核收，订单同步永不调用入库。
    state = row.stock_status
    closed = d.order_status in (23, 24)
    shipped = d.order_status in (21, 22) or bool(d.consign_time)
    if state == "cancelled":
        if closed and not shipped:
            return None
        raise Review("已取消的订单再次出现履约状态，请核对")
    if state == "shipped":
        if closed or d.refund_status == 5:
            raise Review("已出库订单关闭或退款，实物退回后请核收，未自动回补")
        if not shipped:
            raise Review("订单状态回退，未修改已出库记录")
        return None
    if d.order_status in (11, 12) and shipped:
        raise Review("订单状态和发货时间不一致，请核对")
    if shipped:
        return "ship" if state == "reserved" else "reserve"
    if closed:
        if d.consign_time is None:
            raise Review("已关闭订单缺少发货时间字段，需核实是否发货")
        if state == "reserved":
            return "release"
        row.stock_status = "cancelled"
        return None
    if d.refund_status == 5:
        raise Review("退款成功但订单尚未关闭，暂不释放占用")
    if d.order_status == 12:
        return "reserve" if state == "none" else None
    if state == "reserved":
        raise Review("待付款订单已有库存占用，请核对")
    return None


def _prepare(sessions, settings, api, job) -> bool:
    raw = api.post("order/detail", {"order_no": job.order_no})
    try:
        d = Detail.model_validate(raw)
    except ValidationError:
        raise Review("订单详情缺少必要字段或商品结构不支持") from None
    if d.order_no != job.order_no:
        raise Review("返回的订单号不一致")
    if d.update_time == job.notice_time and (
        d.order_status != job.notice_status or d.refund_status != job.notice_refund
    ):
        raise OpenApiError("详情与同秒通知状态不一致")
    if d.update_time < max(job.notice_time, job.remote_time or 0):
        raise OpenApiError("详情更新落后于通知")
    with sessions.begin() as session:
        row = _locked(session, job)
        if not row:
            return False
        if _notice(row) != _notice(job):
            _finish(row, "pending")
            return False
        if d.seller_name != job.shop or d.order_time < settings.xgj_order_sync_since:
            if row.sku_id is not None:
                raise Review("已关联订单的店铺或接管时间不一致")
            if (
                job.shop == settings.xgj_open_api_shop.strip()
                and d.order_time >= settings.xgj_order_sync_since
            ):
                # 未添加的店只保留通知，_claim 的店铺白名单会等到管理员添加后再查详情。
                # 同一应用跨店共用补查游标，不能让旧通知去重吞掉新店在途订单。
                enqueue(
                    session,
                    d.seller_name,
                    Notice(
                        order_no=job.order_no,
                        order_status=d.order_status,
                        refund_status=d.refund_status,
                        modify_time=d.update_time,
                    ),
                )
                _finish(row, "ignored", "已转交所属店铺")
                return False
            _finish(row, "ignored", "非当前店铺或接管前订单，未自动扣量")
            return False
        if d.order_type != 1:
            raise Review("当前仅支持普通实物订单")
        if d.order_status not in (11, 12, 21, 22, 23, 24) or d.refund_status not in (
            0,
            1,
            2,
            3,
            4,
            5,
            6,
            8,
        ):
            raise Review("未知订单或退款状态")
        if d.update_time > row.notice_time:
            # 补查可能直接返回更新的已付款或已完成状态，升级收件水位，挡住迟到通知。
            row.notice_time = job.notice_time = d.update_time
            row.notice_status = job.notice_status = d.order_status
            row.notice_refund = job.notice_refund = d.refund_status
        row.unit_price_cents = d.goods.price
        row.paid_cents = d.pay_amount
        row.total_cents = d.total_amount
        row.express_cents = d.express_fee
        row.refund_cents = d.refund_amount
        row.paid_at = d.pay_time
        row.remote_time = d.update_time
        row.order_status = d.order_status
        row.refund_status = d.refund_status
        try:
            sku_id = _check_identity(session, row, d)
        except Review as exc:
            # 本店平台订单可以展示实付；未匹配实物时禁止记库存和推荐价格。
            if row.sku_id is None:
                row.quantity = d.goods.quantity
            else:
                # 保留原实物身份用于追溯，不能把变更后的金额展示在原 SKU 下。
                row.unit_price_cents = row.paid_cents = row.total_cents = None
                row.express_cents = row.refund_cents = row.paid_at = None
            _finish(row, "review", str(exc))
            return False
        row.sku_id = sku_id
        row.product_id = str(d.goods.product_id)
        row.item_id = str(d.goods.item_id)
        row.quantity = d.goods.quantity
        try:
            action = _plan(row, d)
        except Review as exc:
            _finish(row, "review", str(exc))
            return False
        if not action:
            if row.stock_status == "cancelled":
                row.shortage = False
            _finish(row, "done")
            return False
    source = sessions if settings.inventree_backend == "shop" else settings
    balance = read_balances(source, [sku_id]).get(sku_id)
    if balance is None:
        raise Review("订单 SKU 尚未映射仓库")
    with sessions.begin() as session:
        row = _locked(session, job)
        if not row:
            return False
        if _notice(row) != _notice(job):
            _finish(row, "pending")
            return False
        row.pending_action = job.pending_action = action
        row.expected_version = job.expected_version = balance.version
        job.sku_id = sku_id
        job.quantity = d.goods.quantity
    return True


def _dispatch(sessions, settings, job):
    action = job.pending_action
    request_id = receipt_id(job, action)
    execute_command(
        sessions,
        settings,
        request_id=request_id,
        actor="xgj-order",
        sku_id=job.sku_id,
        action=action,
        location="",
        quantity=job.quantity,
        expected_version=job.expected_version,
        notes=(
            f"闲管家订单 {job.order_no}"
            if job.legacy_receipt_key
            else f"闲管家订单 {job.order_no} · 店铺 {job.shop}"
        ),
        reservation_id=reservation_id(job),
    )
    with sessions.begin() as session:
        row = _locked(session, job)
        if not row:
            return
        row.pending_action = row.expected_version = None
        row.shortage = False
        if action == "reserve":
            row.reservation_receipt = request_id
            row.stock_status = "reserved"
        else:
            row.settlement_receipt = request_id
            row.stock_status = "shipped" if action == "ship" else "cancelled"
        # 确认一次仓库回执后重读最新平台状态，覆盖首次即已发货及处理途中收到的取消通知。
        _finish(row, "pending")


def process_one(sessions: sessionmaker, api: OpenApi, settings: Settings) -> bool:
    if not enabled(settings):
        return False
    job = _claim(sessions, settings)
    if not job:
        return False
    try:
        if job.pending_action or _prepare(sessions, settings, api, job):
            _dispatch(sessions, settings, job)
    except Review as exc:
        _failure(sessions, job, str(exc))
    except OpenApiError:
        _failure(sessions, job, "平台详情不可用或落后于通知", retry=True)
    except WarehouseError as exc:
        # 仅确定未扣量时重做决策。不明结果保留原始命令和版本，避免新单号重复扣量。
        if exc.code == "stale_version":
            _failure(sessions, job, "库存版本已变，重新核对", retry=True, clear=True)
        elif exc.code == "insufficient_stock":
            _failure(
                sessions, job, "库存不足，未足额履约，请核对剩余库存", clear=True, shortage=True
            )
        else:
            _failure(sessions, job, "库存回执待核实，请按原单重试", retry=exc.status_code >= 500)
    return True


def _window(api: OpenApi, start: int, end: int) -> tuple[int, dict[str, Notice]]:
    """上限 1 万条。满额不能证明完整，缩短时间窗后重新取第一页。"""
    limit = 100
    while True:
        notices = {}
        total = None
        for page in range(1, 101):
            result = api.post(
                "order/list", {"page_no": page, "page_size": limit, "update_time": [start, end]}
            )
            items = result.get("list") if isinstance(result, dict) else None
            if not isinstance(items, list) or len(items) > limit:
                raise OpenApiError("订单列表缺失")
            if result.get("page_no", page) != page or result.get("page_size", limit) != limit:
                raise OpenApiError("订单列表分页条件不匹配")
            count = result.get("count")
            if count is not None:
                if type(count) is not int or count < 0 or total is not None and total != count:
                    raise OpenApiError("订单分页期间总数发生变化")
                total = count
                if count >= 10000:
                    break
            for item in items:
                try:
                    notice = Notice.model_validate(
                        {
                            "order_no": item["order_no"],
                            "order_status": item["order_status"],
                            "refund_status": item["refund_status"],
                            "modify_time": item["update_time"],
                        }
                    )
                except (TypeError, KeyError, ValidationError):
                    raise OpenApiError("订单列表的变更信息不完整") from None
                if notice.order_no in notices or not start <= notice.modify_time <= end:
                    raise OpenApiError("订单分页重复或时间范围不匹配")
                notices[notice.order_no] = notice
            if len(items) < limit or total == len(notices):
                if total is not None and len(notices) != total:
                    raise OpenApiError("订单列表不完整")
                return end, notices
        if end <= start:
            raise OpenApiError("单秒订单达到平台上限，需人工核对")
        end = start + (end - start) // 2


def backfill(sessions: sessionmaker, api: OpenApi, settings: Settings) -> bool:
    """每次补一个时间窗。成功落库的上界才能用于下次补查。"""
    if not enabled(settings):
        return False
    shop = settings.xgj_open_api_shop.strip()
    with sessions() as session:
        cursor = session.get(OrderCursor, shop)
        through = cursor.through if cursor else settings.xgj_order_sync_since - 1
    end = min(int(time.time()) - 2, through + 86400)
    if end <= through:
        return False
    start = max(settings.xgj_order_sync_since, through - 300)
    if end < start:
        return False
    through_new, notices = _window(api, start, end)
    if through_new <= through:
        # 高峰期重叠区本身就可能超量。已经提交的时间段由原游标保证。
        through_new, notices = _window(api, max(through + 1, settings.xgj_order_sync_since), end)
    with sessions.begin() as session:
        for key in sorted(notices):
            enqueue(session, shop, notices[key])
        session.execute(
            insert(OrderCursor)
            .values(shop=shop, through=through_new)
            .on_conflict_do_update(
                index_elements=[OrderCursor.shop],
                set_={"through": through_new},
                where=OrderCursor.through < through_new,
            )
        )
    return through_new < int(time.time()) - 60


class _OrderApi(OpenApi):
    """单实例每秒最多两次，给现有商品 worker 保留调用额度。"""

    def post(self, endpoint, payload):
        try:
            return super().post(endpoint, payload)
        finally:
            self.next_request_at = max(self.next_request_at, time.monotonic() + 0.5)


def main() -> int:
    parser = argparse.ArgumentParser(description="闲管家订单库存同步")
    parser.add_argument("--once", action="store_true", help="执行一次补查并至多推进一个库存动作")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if not enabled(settings):
        logger.error("未启用订单同步或缺少读权限、仓库、店铺、接管时间及凭据")
        return 2
    database = Database(settings)
    next_check = 0
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            api = _OrderApi(client, settings)
            while True:
                failed = False
                if time.monotonic() >= next_check:
                    try:
                        behind = backfill(database.sessions, api, settings)
                    except OpenApiError as exc:
                        logger.error("订单补查失败，保留原水位。%s", exc)
                        behind = False
                        failed = True
                    next_check = time.monotonic() + (1 if behind else 60)
                processed = process_one(database.sessions, api, settings)
                if args.once:
                    return 1 if failed else 0
                if not processed:
                    time.sleep(min(5, settings.xgj_worker_poll_seconds))
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
