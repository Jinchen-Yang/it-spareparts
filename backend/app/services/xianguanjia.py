"""维修入库使用的挂牌快照。管理端上架单独入队。"""

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ListingRequest:
    part_id: int
    condition_bucket: str
    qty: int
    list_price_cents: int | None
    title: str
    pn_id: UUID | None = None
    description: str = ""
    image_keys: tuple[str, ...] = ()
    category_id: int | None = None
    channel_cat_id: str | None = None
    authorize_id: int | None = None
    publish_way: int = 3  # 3=草稿箱；发布（1）必须由上层显式确认后传入

    def as_json(self) -> dict:
        """快照用：JSONB 可直接落库的字典。"""
        return {
            "part_id": self.part_id,
            "condition_bucket": self.condition_bucket,
            "qty": self.qty,
            "list_price_cents": self.list_price_cents,
            "title": self.title,
            "pn_id": None if self.pn_id is None else str(self.pn_id),
            "description": self.description,
            "image_keys": list(self.image_keys),
            "category_id": self.category_id,
            "channel_cat_id": self.channel_cat_id,
            "authorize_id": self.authorize_id,
            "publish_way": self.publish_way,
        }


@dataclass(frozen=True)
class ListingResult:
    status: str
    external_listing_id: str | None = None


class ListingPublisher:
    def publish(
        self, request: ListingRequest, session: "Session | None" = None
    ) -> ListingResult:
        raise NotImplementedError


class HeldPublisher(ListingPublisher):
    """收下上架请求并记在内存里。不连接闲管家。"""

    def __init__(self) -> None:
        self.calls: list[ListingRequest] = []

    def publish(
        self, request: ListingRequest, session: "Session | None" = None
    ) -> ListingResult:
        self.calls.append(request)
        return ListingResult(status="held")
