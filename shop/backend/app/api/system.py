"""登录后的服务状态，不暴露部署地址、云账号或上游响应。"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth import AuthDep, SessionDep
from app.services.cloud_service import public_status

router = APIRouter(prefix="/system", tags=["服务状态"])


class CloudStatus(BaseModel):
    state: Literal["ready", "paused"]
    reason_code: Literal["debt", "unavailable", "authentication"] | None
    message: str
    paused_at: datetime | None
    next_probe_at: datetime | None
    last_probe_at: datetime | None
    recovered_at: datetime | None


@router.get("/cloud-images", response_model=CloudStatus)
def cloud_status(database: SessionDep, auth: AuthDep):
    return public_status(database)
