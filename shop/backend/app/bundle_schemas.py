"""导出限制只约束单次操作，不限制 PN 图库容量。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictBool, field_validator

from app.image_schemas import MAX_GALLERY_REVISION
from app.schema_base import StrictInput

MAX_BUNDLE_IMAGES = 1000
MAX_BUNDLE_BYTES = 1024**3
MAX_PART_IMAGES = 100
MAX_PART_BYTES = 128 * 1024**2
Grade = Literal["good", "bad"]
BUNDLE_ERRORS = {
    "bundle_source_unavailable": "部分原图暂不可用，请稍后重试",
    "bundle_source_mismatch": "原图校验不通过，请检查图片后重试",
    "bundle_watermark_unavailable": "水印配置不可用，请关闭水印或联系管理员",
    "bundle_limit": "处理后的图片超出单次导出上限，请减少所选图片",
    "bundle_timeout": "打包超过处理时限，请减少所选图片",
    "bundle_expired": "导出请求已过期，请重新创建",
    "bundle_failed": "打包失败，请稍后重试或联系管理员",
}


class BundleLimits(BaseModel):
    max_images: int = MAX_BUNDLE_IMAGES
    max_bytes: int = MAX_BUNDLE_BYTES
    part_max_images: int = MAX_PART_IMAGES
    part_max_bytes: int = MAX_PART_BYTES


class BundleOptions(BaseModel):
    pn_id: UUID
    grade: Grade
    gallery_revision: int
    image_count: int
    total_bytes: int
    watermark_available: bool
    limits: BundleLimits = Field(default_factory=BundleLimits)


class BundleCreate(StrictInput):
    grade: Grade
    expected_revision: Annotated[int, Field(ge=0, le=MAX_GALLERY_REVISION, strict=True)]
    watermark: StrictBool = False
    image_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_BUNDLE_IMAGES)] | None = (
        None
    )

    @field_validator("image_ids")
    @classmethod
    def unique_images(cls, value: list[UUID] | None):
        if value is not None and len(set(value)) != len(value):
            raise ValueError("图片 ID 不能重复")
        return value


class BundleArchive(BaseModel):
    part: int
    filename: str
    image_count: int
    bytes: int
    url: str
    expires_at: datetime


class BundleResponse(BaseModel):
    id: UUID
    pn_id: UUID
    grade: Grade
    gallery_revision: int
    watermark: bool
    status: Literal["queued", "running", "done", "failed"]
    image_count: int
    total_bytes: int
    archives: list[BundleArchive]
    error: str | None
    expires_at: datetime | None
