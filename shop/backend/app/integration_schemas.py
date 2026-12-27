"""itsp 图库集成接口的请求契约；响应复用现有图片序列化模型。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.image_schemas import (
    MAX_GALLERY_REVISION,
    MAX_UPLOAD_BYTES,
    ImageMime,
    ImageResponse,
)
from app.schema_base import StrictInput


class IntegrationUploadSignInput(StrictInput):
    """单次直传申请；商品由 URL 中的 part_id 确定，不接受客户端另填 PN。"""

    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    bytes: Annotated[int, Field(gt=0, le=MAX_UPLOAD_BYTES, strict=True)]
    content_type: ImageMime


class IntegrationResumableUploadInput(IntegrationUploadSignInput):
    client_request_id: UUID


class IntegrationRegisterInput(StrictInput):
    upload_id: UUID
    source: Literal["phone", "upload"] = "upload"
    is_defect: bool = False


class IntegrationImageUpdate(StrictInput):
    baseline_gallery_revision: Annotated[int, Field(ge=0, le=MAX_GALLERY_REVISION, strict=True)]
    sort_order: Annotated[int, Field(ge=0, strict=True)] | None = None
    is_defect: bool | None = None
    status: Literal["gallery"] | None = None

    @model_validator(mode="after")
    def require_changes(self):
        changes = self.model_fields_set - {"baseline_gallery_revision"}
        if not changes or any(getattr(self, field) is None for field in changes):
            raise ValueError("请提供排序、瑕疵标记或移入图库操作")
        return self


class IntegrationImageList(BaseModel):
    part_id: int
    pn_id: UUID
    pn_display: str
    gallery_revision: int
    has_image: bool
    main_image: ImageResponse | None
    images: list[ImageResponse]
    candidates: list[ImageResponse]
