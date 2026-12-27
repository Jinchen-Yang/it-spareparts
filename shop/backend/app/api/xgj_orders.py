"""闲管家自研应用订单推送。只接收变更提示，过账前另查官方详情。"""

import hmac
import logging
import re
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import func, select, text

from app.auth import AdminDep, SessionDep
from app.models import PN, SKU, AuditLog, now_utc
from app.xgj.open_api import md5
from app.xgj.order_inbox import Notice, enabled, enqueue, receipt_id
from app.xgj.order_models import OrderCursor, StockOrder
from app.xgj.shops import available_shops

router = APIRouter(tags=["闲管家订单库存"])


def exclude_order_callback(record: logging.LogRecord) -> bool:
    # uvicorn.access 默认格式含完整查询串，签名无论成功或失败均不能写入日志。
    return "/api/integrations/xgj/orders" not in record.getMessage()


async def verified_notice(request: Request) -> Notice:
    settings = request.app.state.settings
    if not enabled(settings):
        raise HTTPException(404, "not_enabled")
    appid = settings.xgj_open_api_app_key.get_secret_value().strip()
    secret = settings.xgj_open_api_app_secret.get_secret_value().strip()
    query = request.query_params
    timestamp = query.get("timestamp", "")
    sign = query.get("sign", "")
    if (
        any(len(query.getlist(k)) != 1 for k in ("appid", "timestamp", "sign"))
        or not hmac.compare_digest(query.get("appid", "").encode(), appid.encode())
        or not re.fullmatch(r"[0-9]{10}", timestamp)
        or abs(int(time.time()) - int(timestamp)) > 300
        or not re.fullmatch(r"[a-fA-F0-9]{32}", sign)
    ):
        raise HTTPException(401, "签名无效或已过期")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            raise HTTPException(413, "通知过大")
        raw.extend(chunk)
    # 自研应用的签名覆盖原始字节。不得重新序列化或解码后再签。
    expected = md5(f"{appid},{md5(bytes(raw))},{timestamp},{secret}".encode())
    if not hmac.compare_digest(expected, sign.lower()):
        raise HTTPException(401, "签名无效或已过期")
    try:
        return Notice.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "订单通知格式无效") from None


@router.post("/integrations/xgj/orders")
def receive(
    request: Request, response: Response, notice: Annotated[Notice, Depends(verified_notice)]
):
    response.headers["Cache-Control"] = "no-store"
    shop = request.app.state.settings.xgj_open_api_shop.strip()
    with request.app.state.database.sessions.begin() as session:
        session.execute(text("SET LOCAL lock_timeout='1s'"))
        enqueue(session, shop, notice)
    return {"result": "success", "msg": "接收成功"}


@router.get("/xgj/orders")
def list_orders(
    request: Request,
    response: Response,
    admin: AdminDep,
    session: SessionDep,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
    review_only: bool = False,
    sold_only: bool = False,
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    if not enabled(settings):
        return dict(enabled=False, page=page, page_size=page_size, total=0, cursor=None, items=[])
    shop = settings.xgj_open_api_shop.strip()
    where = [
        StockOrder.shop.in_(available_shops(session, settings, for_orders=True)),
        StockOrder.reason.is_distinct_from("已转交所属店铺"),
    ]
    if sold_only:
        where.extend(
            [
                StockOrder.order_status.in_((12, 21, 22)),
                StockOrder.notice_status.in_((12, 21, 22)),
                StockOrder.refund_status != 5,
                StockOrder.notice_refund != 5,
            ]
        )
    if review_only:
        where.append(StockOrder.sync_status == "review")
    total = session.scalar(select(func.count()).select_from(StockOrder).where(*where))
    cursor = session.get(OrderCursor, shop)
    rows = session.execute(
        select(
            StockOrder.shop,
            PN.pn_display.label("pn"),
            SKU.grade,
            StockOrder.unit_price_cents,
            StockOrder.paid_cents,
            StockOrder.total_cents,
            StockOrder.express_cents,
            StockOrder.refund_cents,
            StockOrder.paid_at,
            StockOrder.order_no,
            StockOrder.sku_id,
            StockOrder.quantity,
            StockOrder.stock_status,
            StockOrder.order_status,
            StockOrder.refund_status,
            StockOrder.sync_status,
            StockOrder.reason,
            StockOrder.updated_at,
        )
        .outerjoin(SKU, SKU.id == StockOrder.sku_id)
        .outerjoin(PN, PN.id == SKU.pn_id)
        .where(*where)
        .order_by(StockOrder.updated_at.desc(), StockOrder.order_no)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).mappings()
    return dict(
        enabled=True,
        page=page,
        page_size=page_size,
        total=total,
        cursor=cursor.through if cursor else None,
        items=[dict(row) for row in rows],
    )


@router.post("/xgj/orders/{order_no}/retry", status_code=202)
def retry(
    order_no: str, request: Request, response: Response, admin: AdminDep, shop: str | None = None
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    if not enabled(settings):
        raise HTTPException(404, "not_enabled")
    with request.app.state.database.sessions.begin() as session:
        target = shop or settings.xgj_open_api_shop.strip()
        if target not in available_shops(session, settings, for_orders=True):
            raise HTTPException(409, "未接管该店铺")
        key = (target, order_no)
        row = session.get(StockOrder, key, with_for_update=True)
        if not row:
            raise HTTPException(404, "未找到订单")
        if row.sync_status != "review":
            raise HTTPException(409, "仅需核对的订单可重新查询")
        session.add(
            AuditLog(
                actor_id=admin.user.id,
                action="xgj_order_retry",
                entity="xgj_order",
                entity_id=receipt_id(row, "retry"),
                detail={"shop": row.shop, "order_no": row.order_no, "reason": row.reason},
            )
        )
        row.attempts = 0
        row.sync_status = "pending"
        row.wake_at = row.updated_at = now_utc()
    return {"order_no": order_no, "status": "pending"}
