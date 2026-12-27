"""区分进程存活与数据库就绪，便于分别定位服务和依赖故障。"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.db import Database, get_database

logger = logging.getLogger(__name__)
router = APIRouter(tags=["健康检查"])


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class DatabaseCheck(BaseModel):
    database: Literal["ok", "error"]


class ReadinessResponse(BaseModel):
    status: Literal["ok", "error"]
    checks: DatabaseCheck


@router.get("/health", response_model=HealthResponse, summary="进程存活检查")
def health() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "数据库暂不可用"}},
    summary="数据库就绪检查",
)
def ready(
    response: Response,
    database: Annotated[Database, Depends(get_database)],
) -> ReadinessResponse:
    try:
        database.ping()
    except SQLAlchemyError:
        # 错误详情可能含连接信息；日志和匿名接口均不输出连接串或密码。
        logger.warning("数据库就绪检查失败")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="error", checks=DatabaseCheck(database="error"))
    return ReadinessResponse(status="ok", checks=DatabaseCheck(database="ok"))
