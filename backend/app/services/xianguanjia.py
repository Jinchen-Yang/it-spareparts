"""闲管家上架模块的接口。默认实现不发 HTTP。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ListingRequest:
    part_id: int
    condition_bucket: str
    qty: int
    list_price_cents: int | None
    title: str


@dataclass(frozen=True)
class ListingResult:
    status: str
    external_listing_id: str | None = None


class ListingPublisher:
    def publish(self, request: ListingRequest) -> ListingResult:
        raise NotImplementedError


class HeldPublisher(ListingPublisher):
    """收下上架请求并记在内存里。不连接闲管家。"""

    def __init__(self) -> None:
        self.calls: list[ListingRequest] = []

    def publish(self, request: ListingRequest) -> ListingResult:
        self.calls.append(request)
        return ListingResult(status="held")
