"""管理员填写经办人、标价，并查看哪些货已经可买。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import AdminDep
from app.models import User
from app.services.cycle_sell import get_operator, list_rows, set_operator, set_price


class SettingOutput(BaseModel):
    operator_user_id: UUID | None


class SettingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator_user_id: UUID


class PriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: int = Field(gt=0, le=2**31 - 1)
    condition_bucket: Literal["good", "bad"]
    list_price_cents: int | None = Field(default=None, ge=0, le=100_000_000)


router = APIRouter(prefix="/cycle-sell", tags=["维修可买"])


@router.get("/settings", response_model=SettingOutput)
def read_settings(_admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return SettingOutput(operator_user_id=get_operator(request.app.state.database.sessions))


@router.put("/settings", response_model=SettingOutput)
def write_settings(payload: SettingInput, admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions() as session:
        user = session.get(User, payload.operator_user_id)
        if user is None or not user.active:
            raise HTTPException(422, "请选择一个仍在使用的账号")
    operator = set_operator(
        request.app.state.database.sessions,
        payload.operator_user_id,
        request.app.state.listing_publisher,
    )
    return SettingOutput(operator_user_id=operator)


@router.get("/deliveries")
def read_deliveries(
    _admin: AdminDep,
    request: Request,
    response: Response,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=50, ge=1, le=100),
):
    response.headers["Cache-Control"] = "no-store"
    return list_rows(request.app.state.database.sessions, page=page, page_size=page_size)


@router.put("/price")
def write_price(payload: PriceInput, _admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    saved = set_price(
        request.app.state.database.sessions,
        payload.part_id,
        payload.condition_bucket,
        payload.list_price_cents,
    )
    if not saved:
        raise HTTPException(404, "这件货还没有入库")
    return {"ok": True}
