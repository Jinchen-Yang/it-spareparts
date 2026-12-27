"""itsp 单 PN 目录投递；只接受独立目录服务凭据。"""

import hashlib
import hmac
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from app.services.catalog_delivery import DeliveryCollision, receive_delivery
from app.services.itsp_catalog import CatalogUnavailable


class CatalogDeliveryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Annotated[int, Field(strict=True, ge=1, le=1)]
    deliveryId: UUID
    partId: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class CatalogDeliveryOutput(CatalogDeliveryInput):
    status: Literal["applied", "unchanged", "conflict"]


def require_catalog_sync(request: Request):
    settings = request.app.state.settings
    configured = settings.catalog_sync_token_sha256.get_secret_value().strip().lower()
    gallery_hash = settings.gallery_integration_token_sha256.get_secret_value().strip().lower()
    if (
        not settings.catalog_sync_enabled
        or not re.fullmatch(r"[0-9a-f]{64}", configured)
        or hmac.compare_digest(configured, gallery_hash)
    ):
        raise HTTPException(503, "目录通知接口未启用")
    scheme, separator, token = request.headers.get("Authorization", "").partition(" ")
    if (
        separator != " "
        or scheme.lower() != "bearer"
        or not 32 <= len(token) <= 256
        or any(not 0x21 <= ord(character) <= 0x7E for character in token)
        or not hmac.compare_digest(configured, hashlib.sha256(token.encode()).hexdigest())
    ):
        raise HTTPException(401, "目录服务密钥无效", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(
    prefix="/integrations/catalog", tags=["目录集成"], dependencies=[Depends(require_catalog_sync)]
)


@router.post("/parts/sync", response_model=CatalogDeliveryOutput)
def sync_part(payload: CatalogDeliveryInput, request: Request):
    try:
        status = receive_delivery(
            request.app.state.database.sessions,
            request.app.state.settings,
            payload.deliveryId,
            payload.partId,
        )
    except DeliveryCollision:
        raise HTTPException(409, "投递 ID 已用于其他身份") from None
    except (CatalogUnavailable, SQLAlchemyError):
        # 驱动异常可能含 SQL/参数，上游异常可能含响应原文；只返回固定安全消息。
        raise HTTPException(503, "目录同步暂不可用，请重试", headers={"Retry-After": "5"}) from None
    return CatalogDeliveryOutput(**payload.model_dump(), status=status)
