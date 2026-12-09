"""员工从商城导出同一份机型目录并附本店库存和缩略图。"""

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from app.api.model_parts import catalog
from app.auth import AuthDep, SessionDep
from app.services import model_parts_images
from app.services.gallery import StorageDep
from app.services.model_parts_workbook import (
    DOWNLOAD_HEADERS,
    MIME,
    ExportRequest,
    ExportScopeChanged,
    ExportTooLarge,
    make_workbook,
)
from app.services.storage import StorageError

router = APIRouter(tags=["机型备件池"])


@router.post(
    "/model-parts/export",
    response_class=Response,
    responses={200: {"content": {MIME: {}}}},
)
def export_pool(
    body: ExportRequest,
    request: Request,
    auth: AuthDep,
    database: SessionDep,
    storage: StorageDep,
) -> Response:
    view = catalog(request, Response(), auth, database, v=3)
    database.close()

    def images(ids):
        try:
            return model_parts_images.read_model_part_thumbnails(database, ids, storage)
        except (SQLAlchemyError, StorageError):
            database.rollback()
            return {}

    try:
        data = make_workbook(view.catalog.model_dump(), body, view.stockAsOf, images)
    except ExportScopeChanged as exc:
        raise HTTPException(409, str(exc)) from exc
    except ExportTooLarge as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type=MIME, headers=DOWNLOAD_HEADERS)
