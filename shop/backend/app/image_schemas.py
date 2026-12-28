"""图片上传与图库管理契约；不接收客户端指定的对象 key 或哈希。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.schema_base import StrictInput

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_GALLERY_REVISION = 2_147_483_647
ImageMime = Literal["image/jpeg", "image/png", "image/webp"]


class UploadMatchInput(StrictInput):
    filenames: Annotated[
        list[Annotated[str, StringConstraints(min_length=1, max_length=255, strict=True)]],
        Field(min_length=1, max_length=200),
    ]

    @field_validator("filenames")
    @classmethod
    def validate_basenames(cls, filenames: list[str]) -> list[str]:
        for filename in filenames:
            if not filename.strip() or any(char in filename for char in ("/", "\\", "\x00")):
                raise ValueError("请提交不含目录和空字符的文件名")
            try:
                filename.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("文件名包含无效字符") from None
        return filenames


class MatchedPn(BaseModel):
    id: UUID
    pn_display: str
    pn_norm: str
    brand: str
    category_major: str


class FilenameMatch(BaseModel):
    filename: str
    raw_pn: str
    pn_norm: str
    pn: MatchedPn | None


class UploadMatchResponse(BaseModel):
    items: list[FilenameMatch]


class UploadSignInput(StrictInput):
    pn_id: UUID | None = None
    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    bytes: Annotated[int, Field(gt=0, le=MAX_UPLOAD_BYTES, strict=True)]
    content_type: ImageMime


class UploadSignResponse(BaseModel):
    upload_id: UUID
    method: Literal["POST"]
    url: str
    fields: dict[str, str]
    headers: dict[str, str]
    expires_at: datetime
    max_bytes: int = MAX_UPLOAD_BYTES


class ResumableUploadInput(UploadSignInput):
    client_request_id: UUID


class UploadedPart(BaseModel):
    part_number: int
    etag: str
    size_bytes: int


class ResumableUploadResponse(BaseModel):
    upload_id: UUID
    status: Literal["uploading", "completing", "completed", "cancelled", "expired"]
    part_size: int
    parts: list[UploadedPart]
    expires_at: datetime
    bytes: int
    filename: str
    content_type: ImageMime
    pn_id: UUID | None


class UploadPartSignResponse(BaseModel):
    url: str
    headers: dict[str, str]
    expires_at: datetime


class RegisterImageInput(StrictInput):
    upload_id: UUID
    pn_id: UUID
    source: Literal["phone", "upload"]
    is_defect: bool = False


class ImageUpdate(StrictInput):
    expected_revision: Annotated[int, Field(ge=0, le=MAX_GALLERY_REVISION, strict=True)]
    sort_order: Annotated[int, Field(ge=0, strict=True)] | None = None
    is_defect: bool | None = None
    status: Literal["gallery"] | None = None

    @model_validator(mode="after")
    def require_changes(self):
        changes = self.model_fields_set - {"expected_revision"}
        if not changes or any(getattr(self, field) is None for field in changes):
            raise ValueError("请提供排序、瑕疵标记或移入图库操作")
        return self


class ImageResponse(BaseModel):
    file_no: int
    filename: str
    id: UUID
    pn_id: UUID
    url: str
    thumb_url: str | None
    width: int
    height: int
    bytes: int
    content_type: str
    source: Literal["phone", "upload", "crawl", "legacy"]
    status: Literal["gallery", "candidate", "deleted"]
    sort_order: int
    is_defect: bool
    has_foreign_watermark: bool = False
    thumbnail_status: Literal["pending", "ready", "failed"]
    created_at: datetime


class ImageMutationResponse(BaseModel):
    image: ImageResponse
    gallery_revision: int


class ImageRegistrationResponse(ImageMutationResponse):
    duplicate: bool
    restored: bool
