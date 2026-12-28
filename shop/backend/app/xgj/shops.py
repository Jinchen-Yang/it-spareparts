"""同一自研应用下显式启用的店铺。用户名用于平台发货和上架，身份摘要防止串店。"""

import time

from sqlalchemy import select

from app.xianguanjia_models import XianguanjiaAuthorization as Shop


def shop_rows(session):
    return session.scalars(
        select(Shop).where(Shop.shop_login.is_not(None)).order_by(Shop.authorize_id)
    ).all()


def available_shops(session, settings, *, for_orders=False):
    default = settings.xgj_open_api_shop.strip()
    result = {default: settings.xgj_open_api_shop_name.strip() or default} if default else {}
    for row in shop_rows(session):
        # 过期后不可上架。仍须处理已接管订单及不确定的库存回执。
        if row.status == "active" and (for_orders or (row.valid_until or 0) > time.time()):
            result[row.shop_login] = row.shop_name or row.shop_login
        else:
            result.pop(row.shop_login, None)
    return result


def shop_pro_map(session, settings) -> dict[str, bool | None]:
    default = settings.xgj_open_api_shop.strip()
    result: dict[str, bool | None] = {default: None} if default else {}
    for row in shop_rows(session):
        if row.status == "active" and (row.valid_until or 0) > time.time():
            result[row.shop_login] = row.is_pro
        else:
            result.pop(row.shop_login, None)
    return result


def scope(settings, shop, name):
    return settings.model_copy(update={"xgj_open_api_shop": shop, "xgj_open_api_shop_name": name})
