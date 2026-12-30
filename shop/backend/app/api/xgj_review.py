"""管理员对原店、原任务的未知上架结果进行一次实名核实。"""

import logging
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AdminDep, require_admin, require_auth
from app.models import AuthSession
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.publish_queue import JobError
from app.xgj.publish_review import ReviewInput, review

router = APIRouter()


@router.post("/inventory/{sku_id}/review")
def review_listing(
    sku_id: UUID, payload: ReviewInput, admin: AdminDep, request: Request, response: Response
):
    """verify 按原商品号只读核对；not_created 仅限人工确认创建请求未生效。"""
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    if not (
        settings.xgj_open_api_read_enabled
        and settings.xgj_open_api_app_key.get_secret_value().strip()
        and settings.xgj_open_api_app_secret.get_secret_value().strip()
    ):
        raise HTTPException(503, "请先配置并启用闲管家读取")
    actor = admin.user.id
    session_id = admin.session.id if admin.session is not None else None

    def recheck_session(database: Session) -> None:
        # 原请求携带同一 Cookie 与 CSRF。统一登录只通过主站函数复核，不回退独立登录。
        # 独立登录先锁原会话，和退出、改密对该行的删除串行化。
        if session_id is not None:
            original = database.get(AuthSession, session_id, with_for_update=True)
            if original is None or original.user_id != actor:
                raise HTTPException(401, "管理员登录已失效，请重新登录")
        current = require_admin(require_auth(request, database))
        current_id = current.session.id if current.session is not None else None
        if current.user.id != actor or current_id != session_id:
            raise HTTPException(401, "核对账号或会话已变化，请重新登录")

    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            return review(
                request.app.state.database.sessions,
                OpenApi(client, settings),
                settings,
                sku_id,
                payload,
                actor,
                recheck_session=recheck_session,
            )
    except JobError as exc:
        raise HTTPException(409, str(exc)) from None
    except OpenApiError:
        raise HTTPException(502, "平台回执暂不可核实，保留待核对状态") from None
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "远端商品已关联其他挂牌，请核对") from None
