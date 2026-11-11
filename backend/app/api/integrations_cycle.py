"""itsp 循环投递。凭据为空时 404，不解析正文。"""

import hashlib
import hmac
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.cycle_sell import receive


class SellIntentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Annotated[int, Field(strict=True, ge=1, le=2)]
    deliveryId: UUID
    unitId: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    partId: Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
    conditionBucket: Literal["good", "bad"]
    qty: Annotated[int, Field(strict=True, ge=1, le=1000)]

    @model_validator(mode="after")
    def v1_quantity_stays_one(self) -> "SellIntentInput":
        # v2 的 bad 仍要通过校验，由入库返回 conflict。422 对 itsp 是终态，不能表示废品。
        if self.schemaVersion == 1 and self.qty != 1:
            raise ValueError("schemaVersion 1 的 qty 只能是 1")
        return self


class SellIntentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal[1, 2]
    deliveryId: str
    unitId: int
    partId: int
    status: Literal["applied", "unchanged", "blocked", "conflict"]
    blockCode: str | None = None


def require_cycle_sell(request: Request):
    configured = (
        request.app.state.settings.cycle_sell_token_sha256.get_secret_value().strip().lower()
    )
    if not re.fullmatch(r"[0-9a-f]{64}", configured):
        raise HTTPException(404, "not_enabled")
    scheme, separator, token = request.headers.get("Authorization", "").partition(" ")
    digest = hashlib.sha256(token.encode()).hexdigest() if token else ""
    if (
        separator != " "
        or scheme.lower() != "bearer"
        or not 32 <= len(token) <= 256
        or any(not 0x21 <= ord(character) <= 0x7E for character in token)
        or not hmac.compare_digest(configured, digest)
    ):
        raise HTTPException(401, "credential_invalid", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(
    prefix="/integrations/cycle",
    tags=["维修可买"],
    dependencies=[Depends(require_cycle_sell)],
)


@router.post("/sell-intents", response_model=SellIntentOutput)
def sell_intent(payload: SellIntentInput, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    receipt = receive(
        request.app.state.database.sessions,
        request.app.state.listing_publisher,
        delivery_id=payload.deliveryId,
        unit_id=payload.unitId,
        part_id=payload.partId,
        condition_bucket=payload.conditionBucket,
        qty=payload.qty,
        schema_version=payload.schemaVersion,
    )
    return SellIntentOutput(
        schemaVersion=payload.schemaVersion,
        deliveryId=str(payload.deliveryId),
        unitId=payload.unitId,
        partId=payload.partId,
        status=receipt.status,
        blockCode=receipt.block_code,
    )
