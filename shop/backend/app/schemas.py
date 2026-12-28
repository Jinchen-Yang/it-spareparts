"""显式限定请求字段，库存和来源不接受前端覆盖。"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.image_schemas import ImageResponse
from app.schema_base import StrictInput
from app.services.pn import normalize_pn

Role = Literal["admin", "user"]
FillStatus = Literal["pending", "ai_filled", "confirmed", "needs_review"]
Grade = Literal["good", "bad"]
Username = Annotated[str, StringConstraints(min_length=3, max_length=64)]
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ShortText = Annotated[str, StringConstraints(max_length=100)]
Description = Annotated[str, StringConstraints(max_length=20000)]


class LoginInput(StrictInput):
    username: Username
    password: Password

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value):
        return value.strip().casefold() if isinstance(value, str) else value


class UserCreate(LoginInput):
    display_name: DisplayName
    role: Role = "user"
    can_view_purchase: bool = False


class UserUpdate(StrictInput):
    display_name: DisplayName | None = None
    role: Role | None = None
    active: bool | None = None
    can_view_purchase: bool | None = None

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("请提供至少一个非空的账号修改字段")
        return self


class PasswordReset(StrictInput):
    password: Password


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    username: str
    display_name: str
    role: Role
    active: bool
    can_view_purchase: bool
    created_at: datetime


class SessionUser(UserResponse):
    inventree_enabled: bool = False
    inventree_backend: Literal["shop", "external"] | None = None


class AuthResponse(BaseModel):
    user: SessionUser
    csrf_token: str


class UserPage(BaseModel):
    items: list[UserResponse]
    total: int
    page: int
    page_size: int


class PnCreate(StrictInput):
    pn_display: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)
    ]
    brand: ShortText = ""
    manufacturer: ShortText = ""
    category_major: ShortText = ""
    category_minor: ShortText = ""
    summary: Description = ""
    specs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("pn_display")
    @classmethod
    def validate_normalized_pn(cls, value: str) -> str:
        normalized = normalize_pn(value)
        if not normalized or len(normalized) > 256:
            raise ValueError("归一后的 PN 必须为 1 至 256 个字符")
        return value


class SkuUpdate(StrictInput):
    grade: Grade
    title: Annotated[str, StringConstraints(max_length=200)] | None = None
    description: Description | None = None

    @model_validator(mode="after")
    def require_content_changes(self):
        fields = self.model_fields_set - {"grade"}
        if not fields or any(getattr(self, key) is None for key in fields):
            raise ValueError("请提供至少一个非空的商品文案修改字段")
        return self


class PnUpdate(StrictInput):
    expected_catalog_revision: int | None = Field(default=None, ge=0)
    brand: ShortText | None = None
    manufacturer: ShortText | None = None
    category_major: ShortText | None = None
    category_minor: ShortText | None = None
    summary: Description | None = None
    specs: dict[str, Any] | None = None
    specs_patch: dict[str, Any] | None = None
    skus: Annotated[list[SkuUpdate], Field(min_length=1, max_length=2)] | None = None

    @model_validator(mode="after")
    def require_changes(self):
        changed = self.model_fields_set - {"expected_catalog_revision"}
        if not changed or any(getattr(self, key) is None for key in changed):
            raise ValueError("请提供至少一个非空的商品修改字段")
        if self.skus and len({sku.grade for sku in self.skus}) != len(self.skus):
            raise ValueError("好件和坏件描述不能重复提交")
        if "specs" in self.model_fields_set and "specs_patch" in self.model_fields_set:
            raise ValueError("参数全量和增量不能同时提交")
        return self


class SkuResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    pn_id: UUID
    grade: Grade
    title: str
    description: str
    qty_on_hand: int
    stock_revision: int
    desc_status: FillStatus
    desc_confidence: float | None


class PnResponse(BaseModel):
    catalog_revision: int = 0
    catalog_completeness: dict = Field(default_factory=dict)
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    pn_norm: str
    pn_display: str
    source: Literal["self", "itsp"]
    fill_status: FillStatus
    confidence: float | None
    brand: str
    manufacturer: str = ""
    catalog_active: bool = True
    ordered_pns: list[str] = Field(default_factory=list)
    matched_ordered_pns: list[str] = Field(default_factory=list)
    category_major: str
    category_minor: str
    summary: str
    display_summary: str = ""
    specs: dict[str, Any]
    has_image: bool
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    skus: list[SkuResponse]
    gallery_revision: int
    merged_into_id: UUID | None = None
    # 当前 active itsp link 的 part_id；无 link 时为空，前端据此决定是否请求主数据。
    master_part_id: int | None = None
    main_image: ImageResponse | None = None


class ListingText(BaseModel):
    title: str
    description: str


class PnDetail(PnResponse):
    listing_copy: ListingText | None = None
    warehouse_bound: bool | None = None
    images: list[ImageResponse]
    candidates: list[ImageResponse]
    # 写穿主数据时无法映射的本地参数键；非写穿请求为空。不暴露参数值。
    pn_master_unmapped_specs: list[str] = Field(default_factory=list)


class PnPage(BaseModel):
    items: list[PnResponse]
    total: int
    page: int
    page_size: int


class PnSuggestions(BaseModel):
    items: list[PnResponse]
    query: str
