"""机型池 Excel 文件出入入口。预览仅解析，写入仍通过原有确认命令。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile

from app.api.model_parts import Db, Reader, begin_read, maintainer
from app.services import model_parts_catalog, model_parts_images
from app.services.import_safety import (
    UploadSafetyError,
    parse_in_threadpool,
    read_limited,
)
from app.services.model_parts_import_preview import MAX_BYTES, workbook_preview
from app.services.model_parts_workbook import (
    DOWNLOAD_HEADERS,
    MIME,
    ExportRequest,
    ExportScopeChanged,
    ExportTooLarge,
    make_workbook,
)
from app.services.shop_gallery_client import (
    ShopGalleryNotConfigured,
    ShopGalleryUnavailable,
    get_shop_gallery_client,
)

router = APIRouter(prefix="/model-parts", tags=["model-parts"])


@router.post(
    "/export", response_class=Response, responses={200: {"content": {MIME: {}}}}
)
def export_pool(body: ExportRequest, user: Reader, db: Db) -> Response:
    begin_read(db)
    snapshot = model_parts_catalog.catalog(db, 3, stock_fields=False, groups=True)
    db.rollback()

    def images(ids):
        try:
            client = get_shop_gallery_client()
            return model_parts_images.fetch_model_part_thumbnails(
                client, ids, user["sub"]
            )
        except (ShopGalleryNotConfigured, ShopGalleryUnavailable):
            return {}

    try:
        data = make_workbook(snapshot, body, images)
    except ExportScopeChanged as exc:
        raise HTTPException(409, str(exc)) from exc
    except ExportTooLarge as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type=MIME, headers=DOWNLOAD_HEADERS)


@router.post("/import-preview")
async def import_pool(
    file: UploadFile, response: Response, _: Annotated[str, Depends(maintainer)]
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        data = await read_limited(file, MAX_BYTES)
    except UploadSafetyError as exc:
        raise HTTPException(413, str(exc)) from exc
    finally:
        await file.close()
    try:
        text = await parse_in_threadpool(workbook_preview, data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"text": text}
