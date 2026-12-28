"""整机池图片批量读取。员工站使用会话，itsp 使用已有的图库集成凭据。"""

from base64 import b64encode
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.model_parts import NO_STORE
from app.auth import AuthDep, SessionDep
from app.services.gallery import StorageDep
from app.services.gallery_integration import IntegrationDep
from app.services.model_parts_images import (
    ImageQuery,
    ImageReply,
    read_model_part_images,
    read_model_part_thumbnails,
)
from app.services.storage import StorageError

router = APIRouter(tags=["机型备件池"])


def _images(query: ImageQuery, database: SessionDep, storage: StorageDep, response: Response):
    response.headers.update(NO_STORE)
    try:
        return read_model_part_images(database, query.partIds, storage)
    except (SQLAlchemyError, StorageError):
        raise HTTPException(503, "备件图库暂不可用", headers=NO_STORE) from None


@router.post("/model-parts/images")
def staff_images(
    query: ImageQuery, _: AuthDep, database: SessionDep, storage: StorageDep, response: Response
) -> ImageReply:
    return _images(query, database, storage, response)


@router.get("/integrations/gallery/model-parts/images")
def integrated_images(
    partIds: Annotated[str, Query(max_length=1999)],
    _: IntegrationDep,
    database: SessionDep,
    storage: StorageDep,
    response: Response,
) -> ImageReply:
    try:
        query = ImageQuery(partIds=partIds.split(",") if partIds else [])
    except ValidationError:
        raise HTTPException(422, "备件编号清单无效", headers=NO_STORE) from None
    return _images(query, database, storage, response)


@router.get("/integrations/gallery/model-parts/thumbnails")
def integrated_thumbnails(
    partIds: Annotated[str, Query(max_length=499)],
    _: IntegrationDep,
    database: SessionDep,
    storage: StorageDep,
    response: Response,
):
    try:
        query = ImageQuery(partIds=partIds.split(","))
        if len(query.partIds) > 25:
            raise ValueError
    except (ValueError, ValidationError):
        raise HTTPException(422, "每批最多读取 25 个备件的缩略图", headers=NO_STORE) from None
    response.headers.update(NO_STORE)
    try:
        images = read_model_part_thumbnails(database, query.partIds, storage)
    except SQLAlchemyError:
        raise HTTPException(503, "备件图库暂不可用", headers=NO_STORE) from None
    return {
        "items": [
            {
                "partId": pid,
                "jpeg": b64encode(images[pid]).decode("ascii") if pid in images else None,
            }
            for pid in query.partIds
        ]
    }
