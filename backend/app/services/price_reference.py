"""只读价格参考适配器，只发 GET，不提供任何 it-spareparts 写操作。"""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

import httpx
from fastapi import Request
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, model_validator

from app.config import validate_price_reference_endpoint

_RESPONSE_LIMIT = 256 * 1024
_REQUEST_TIMEOUT = 5.0
_AVERAGE_METADATA_FIELDS = (
    "tax_basis",
    "sample_count",
    "order_count",
    "window",
    "latest_sale_date",
    "oldest_sale_date",
    "nominal_sample_count",
)

TaxBasis = Literal["inc_tax", "ex_tax"]


class PriceReferenceUnavailable(Exception):
    pass


class PriceReferenceAmbiguous(Exception):
    pass


class ReferenceWindow(BaseModel):
    """参考均价统计窗口，闭区间。"""

    model_config = ConfigDict(extra="forbid")
    start: date
    end: date

    @model_validator(mode="after")
    def ordered(self) -> "ReferenceWindow":
        if self.start > self.end:
            raise ValueError("参考价统计窗口起始日期不能晚于结束日期")
        return self


class ReferencePrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["purchase", "sale"]
    amount: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    occurred_at: datetime
    source: str = Field(max_length=256)
    # 均价扩展均为可选：旧生产者不返回时按原逐笔价格展示，不推断税基或样本。
    # purchase 复用 latest/oldest_sale_date 字段，语义为最新/最旧采购日期。
    tax_basis: TaxBasis | None = None
    sample_count: int | None = Field(default=None, ge=0, strict=True)
    order_count: int | None = Field(default=None, ge=0, strict=True)
    window: ReferenceWindow | None = None
    latest_sale_date: date | None = None
    oldest_sale_date: date | None = None
    nominal_sample_count: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def consistent_sample_metadata(self) -> "ReferencePrice":
        if (
            self.sample_count is not None
            and self.order_count is not None
            and self.order_count > self.sample_count
        ):
            raise ValueError("订单数不能大于样本行数")
        if (
            self.sample_count is not None
            and self.nominal_sample_count is not None
            and self.nominal_sample_count > self.sample_count
        ):
            raise ValueError("名义样本数不能大于样本行数")
        if self.window is not None:
            for day in (self.latest_sale_date, self.oldest_sale_date):
                if day is not None and not self.window.start <= day <= self.window.end:
                    raise ValueError("交易日期必须位于统计窗口内")
        if (
            self.oldest_sale_date is not None
            and self.latest_sale_date is not None
            and self.oldest_sale_date > self.latest_sale_date
        ):
            raise ValueError("最旧交易日不能晚于最近交易日")
        return self


class SalesAverageCalculation(BaseModel):
    """金臣 2026-10-19 09:33Z 口径：30 天窗口 + 指数时间衰减。

    顶层 calculation 可选，仅用于兼容旧逐笔价格响应；新 it-spareparts 必须完整填写。
    """

    model_config = ConfigDict(extra="forbid")
    method: Literal["time_decay_qty_weighted", "time_decay_line_weighted"]
    decay: Literal["exponential_half_life"]
    window_days: int = Field(ge=1, le=366, strict=True)
    half_life_days: Decimal = Field(gt=0, le=3650)
    date_basis: Literal["order_date"]
    timezone: Literal["Asia/Shanghai"]
    window: ReferenceWindow
    order_statuses: list[str] = Field(min_length=1, max_length=20)
    counts_revenue_only: bool
    positive_qty_only: bool
    include_zero_prices: bool
    exclude_confirmed_source_error: bool
    sales_unit_price_basis: Literal["inc_tax"]
    tax_policy: Literal["order_rate_or_13pct"]
    fallback_tax_rate: Decimal = Field(ge=0, lt=1)
    currency: Literal["CNY"]
    sample_count: int = Field(ge=0, strict=True)
    order_count: int = Field(ge=0, strict=True)
    latest_sale_date: date | None = None
    oldest_sale_date: date | None = None

    @model_validator(mode="after")
    def consistent_counts_and_dates(self) -> "SalesAverageCalculation":
        if self.order_count > self.sample_count:
            raise ValueError("订单数不能大于样本行数")
        for day in (self.latest_sale_date, self.oldest_sale_date):
            if day is not None and not self.window.start <= day <= self.window.end:
                raise ValueError("销售日期必须位于统计窗口内")
        if (
            self.oldest_sale_date is not None
            and self.latest_sale_date is not None
            and self.oldest_sale_date > self.latest_sale_date
        ):
            raise ValueError("最旧销售日不能晚于最近销售日")
        if self.sample_count == 0:
            if (
                self.order_count != 0
                or self.latest_sale_date is not None
                or self.oldest_sale_date is not None
            ):
                raise ValueError("无销售样本时计数必须为 0 且不能返回销售日期")
        elif self.latest_sale_date is None or self.oldest_sale_date is None:
            raise ValueError("有销售样本时必须提供最近和最旧销售日")
        return self


class PriceReferenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pn: str
    prices: list[ReferencePrice] = Field(max_length=100)
    reference_only: Literal[True] = True
    calculation: SalesAverageCalculation | None = None

    @model_validator(mode="after")
    def consistent_purchase_average(self) -> "PriceReferenceResult":
        purchase_prices = [price for price in self.prices if price.kind == "purchase"]
        if not any(
            getattr(price, name) is not None
            for price in purchase_prices
            for name in _AVERAGE_METADATA_FIELDS
        ):
            # 全部为旧逐笔采购价时保持原契约，不借用销售 calculation 推断口径。
            return self
        if len(purchase_prices) != 2:
            raise ValueError("采购均价必须同时包含含税与不含税两条")
        for price in purchase_prices:
            if any(getattr(price, name) is None for name in _AVERAGE_METADATA_FIELDS):
                raise ValueError("采购均价条目必须包含完整口径字段")
            if price.sample_count == 0 or price.order_count == 0:
                raise ValueError("无合格采购样本时不能返回采购均价条目")
        if {price.tax_basis for price in purchase_prices} != {"inc_tax", "ex_tax"}:
            raise ValueError("同一响应的采购均价税基必须不同")
        first, second = purchase_prices
        if any(
            getattr(first, name) != getattr(second, name)
            for name in (
                "sample_count",
                "order_count",
                "window",
                "latest_sale_date",
                "oldest_sale_date",
                "currency",
            )
        ):
            raise ValueError("采购均价条目之间的样本口径不一致")
        # 顶层 calculation 仅描述销售样本，不与采购条目交叉校验。
        return self

    @model_validator(mode="after")
    def consistent_sales_average(self) -> "PriceReferenceResult":
        calculation = self.calculation
        if calculation is None:
            # 旧生产者没有销售均价口径，保持原逐笔价格契约，不追加推断。
            return self
        sale_prices = [price for price in self.prices if price.kind == "sale"]
        if not sale_prices:
            if calculation.sample_count != 0 or calculation.order_count != 0:
                raise ValueError("无销售价格时样本数与订单数必须为 0")
            if calculation.latest_sale_date is not None or calculation.oldest_sale_date is not None:
                raise ValueError("无销售价格时不能返回销售日期")
            return self
        seen_tax_bases: set[str] = set()
        for price in sale_prices:
            if any(getattr(price, name) is None for name in _AVERAGE_METADATA_FIELDS):
                raise ValueError("销售均价条目必须包含完整口径字段")
            if price.tax_basis in seen_tax_bases:
                raise ValueError("同一响应的销售均价税基必须不同")
            seen_tax_bases.add(price.tax_basis)
            if (
                price.sample_count != calculation.sample_count
                or price.order_count != calculation.order_count
                or price.window != calculation.window
                or price.latest_sale_date != calculation.latest_sale_date
                or price.oldest_sale_date != calculation.oldest_sale_date
            ):
                raise ValueError("销售均价条目与 calculation 口径不一致")
        if seen_tax_bases != {"inc_tax", "ex_tax"}:
            raise ValueError("销售均价必须同时包含含税与不含税两条")
        return self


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
                    if response.status_code == 409:
                        raise PriceReferenceAmbiguous("该 PN 在主数据库中对应多个型号")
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
