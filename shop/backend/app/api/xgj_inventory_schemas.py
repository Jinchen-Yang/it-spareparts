"""库存上架、下架和图文编辑的请求模型，单条与批量共用。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.xgj.listing_description import validate_listing_description, validate_listing_title

ListingDescription = Annotated[str, AfterValidator(validate_listing_description)]
ListingTitle = Annotated[str, AfterValidator(validate_listing_title)]


def _parse_image_uuid(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    raise ValueError("图片 ID 必须是有效 UUID")


ImageId = Annotated[UUID, BeforeValidator(_parse_image_uuid)]


class PublishInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quantity: int = Field(ge=1, le=399960)
    price: int = Field(gt=0, le=100_000_000)
    shop: str | None = Field(default=None, min_length=1, max_length=128)
    category_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[^\x00]+$"
    )
    mode: Literal["create", "update", "relist"]
    expected_revision: str | None = Field(min_length=1, max_length=64)
    title: ListingTitle | None = None
    description: ListingDescription | None = None
    image_ids: list[ImageId] | None = Field(default=None, min_length=1, max_length=9)
    content_revision: str | None = Field(default=None, min_length=64, max_length=64)

    @model_validator(mode="after")
    def description_only_at_creation(self):
        if (
            self.description is not None
            or self.title is not None
            or self.image_ids is not None
        ) and self.mode != "create":
            raise ValueError("请使用商品图文编辑入口修改已建挂牌的标题、简介或选图")
        if self.image_ids is not None and len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError("同一店铺的选图不能重复")
        return self


class DelistInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    shop: str | None = Field(default=None, min_length=1, max_length=128)
    expected_revision: str = Field(min_length=1, max_length=64)


class DescriptionInput(DelistInput):
    description: ListingDescription
    title: ListingTitle | None = None
    image_ids: list[ImageId] | None = Field(default=None, min_length=1, max_length=9)

    @model_validator(mode="after")
    def distinct_images(self):
        if self.image_ids is not None and len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError("同一店铺的选图不能重复")
        return self
