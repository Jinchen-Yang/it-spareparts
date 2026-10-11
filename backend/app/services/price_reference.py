"""只读价格参考适配器，只发 GET，不提供任何 it-spareparts 写操作。"""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

import httpx
from fastapi import Request
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from app.config import validate_price_reference_endpoint

_RESPONSE_LIMIT = 256 * 1024
_REQUEST_TIMEOUT = 5.0


class PriceReferenceUnavailable(Exception):
    pass


class ReferencePrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["purchase", "sale"]
    amount: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    occurred_at: datetime
    source: str = Field(max_length=256)


class PriceReferenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pn: str
    prices: list[ReferencePrice] = Field(max_length=100)
    reference_only: Literal[True] = True


class PriceReferenceProvider(Protocol):
    def get_prices(self, pn: str) -> PriceReferenceResult: ...


class UnconfiguredPriceReferenceProvider:
    def get_prices(self, pn: str) -> PriceReferenceResult:
        raise PriceReferenceUnavailable("参考价只读数据源尚未配置")


class HttpPriceReferenceProvider:
    """适用于已确认的只读接口契约；真实地址与凭据只从环境配置传入。"""

    def __init__(self, endpoint: str, token: str, transport=None):
        try:
            self.endpoint = str(validate_price_reference_endpoint(AnyHttpUrl(endpoint)))
        except ValueError:
            raise PriceReferenceUnavailable("参考价接口配置无效") from None
        self.token, self.transport = token, transport

    async def _read_response(self, pn: str) -> bytes:
        # asyncio 的截止时间覆盖建连、完整流式接收和关闭，阻止持续小块慢流。
        async with asyncio.timeout(_REQUEST_TIMEOUT):
            async with httpx.AsyncClient(
                timeout=_REQUEST_TIMEOUT, follow_redirects=False, transport=self.transport
            ) as client:
                headers = {"Accept-Encoding": "identity"}
                if self.token:
                    headers["Authorization"] = f"Bearer {self.token}"
                async with client.stream(
                    "GET", self.endpoint, params={"pn": pn}, headers=headers
                ) as response:
                    if response.status_code != 200:
                        raise ValueError("参考价响应无效")
                    if (
                        response.headers.get("content-encoding", "identity").strip().lower()
                        != "identity"
                    ):
                        raise ValueError("参考价响应必须未压缩")
                    content_length = response.headers.get("content-length")
                    if (
                        content_length is not None
                        and not 0 <= int(content_length) <= _RESPONSE_LIMIT
                    ):
                        raise ValueError("参考价响应过大")
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > _RESPONSE_LIMIT:
                            raise ValueError("参考价响应过大")
                        body.extend(chunk)
                    return bytes(body)

    def get_prices(self, pn: str) -> PriceReferenceResult:
        try:
            body = asyncio.run(self._read_response(pn))
            result = PriceReferenceResult.model_validate_json(body)
            if result.pn != pn:
                raise ValueError("PN 不匹配")
            return result
        except (TimeoutError, httpx.HTTPError, ValueError):
            raise PriceReferenceUnavailable("参考价暂不可用，请稍后重试") from None


def get_price_provider(request: Request) -> PriceReferenceProvider:
    if hasattr(request.app.state, "price_provider"):
        return request.app.state.price_provider
    settings = request.app.state.settings
    if settings.price_reference_url:
        return HttpPriceReferenceProvider(
            str(settings.price_reference_url), settings.price_reference_token.get_secret_value()
        )
    return UnconfiguredPriceReferenceProvider()
