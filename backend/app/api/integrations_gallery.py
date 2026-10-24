"""itsp 按 part_id 维护 shop 图库；服务密钥之外不接受 shop 登录态。"""

import re
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Response,
)
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.auth import SessionDep
from app.image_schemas import (
    MAX_GALLERY_REVISION,
    ImageMutationResponse,
    ImageRegistrationResponse,
    ImageUpdate,
    RegisterImageInput,
    ResumableUploadInput,
    ResumableUploadResponse,
    UploadPartSignResponse,
    UploadSignInput,
    UploadSignResponse,
)
from app.integration_schemas import (
    IntegrationImageList,
    IntegrationImageUpdate,
    IntegrationRegisterInput,
    IntegrationResumableUploadInput,
    IntegrationUploadSignInput,
)
from app.models import PN
from app.services import resumable
from app.services.cloud_images import CloudImages, get_cloud_images
from app.services.gallery import (
    StorageDep,
    apply_image_update,
    check_revision,
    serialize_image,
    soft_delete_image,
)
from app.services.gallery_integration import (
    IntegrationDep,
    commit_or_replay,
    existing_integration_actor_id,
    external_audit_detail,
    integration_actor_id,
    lock_linked_image,
    lock_part_pn,
    record_request,
    replay_if_recorded,
    require_upload_part,
    resolve_part_pn,
)
from app.services.product_views import serialize_pn
from app.services.registration import owned_ticket, prepare_intent, publish_intent
from app.services.upload_sign import sign_upload as create_signed_upload

router = APIRouter(prefix="/integrations/gallery", tags=["图库集成"])
PartId = Annotated[int, Path(le=2**63 - 1)]
_IF_MATCH = re.compile(r'"(0|[1-9][0-9]{0,9})"')


@router.get("/parts/{part_id}/images", response_model=IntegrationImageList)
def list_part_images(
    part_id: PartId,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    pn = resolve_part_pn(database, part_id)
    pn = database.scalar(
        select(PN)
        .where(PN.id == pn.id)
        .options(selectinload(PN.images), selectinload(PN.skus))
    )
    if pn is None:
        raise HTTPException(404, "商品不存在")
    detail = serialize_pn(pn, storage)
    return IntegrationImageList(
        part_id=part_id,
        pn_id=pn.id,
        pn_display=pn.pn_display,
        gallery_revision=pn.gallery_revision,
        has_image=pn.has_image,
        main_image=detail.main_image,
        images=detail.images,
        candidates=detail.candidates,
    )


@router.post("/parts/{part_id}/uploads/sign", response_model=UploadSignResponse)
def sign_direct_upload(
    part_id: PartId,
    payload: IntegrationUploadSignInput,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = lock_part_pn(database, part_id)
    actor_id = integration_actor_id(database)
    service_payload = UploadSignInput(
        pn_id=pn.id,
        filename=payload.filename,
        bytes=payload.bytes,
        content_type=payload.content_type,
    )
    body = create_signed_upload(
        database, actor_id, service_payload, storage
    ).model_dump(mode="json")
    record_request(database, integration, 200, body)
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return JSONResponse(status_code=200, content=body)


@router.post(
    "/parts/{part_id}/uploads/resumable", response_model=ResumableUploadResponse
)
def initialize_resumable_upload(
    part_id: PartId,
    payload: IntegrationResumableUploadInput,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = lock_part_pn(database, part_id)
    actor_id = integration_actor_id(database)
    service_payload = ResumableUploadInput(pn_id=pn.id, **payload.model_dump())
    result = resumable.initialize(database, actor_id, service_payload, storage)
    body = result.model_dump(mode="json")
    record_request(database, integration, 200, body)
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return JSONResponse(status_code=200, content=body)


@router.get(
    "/parts/{part_id}/uploads/{upload_id}/resumable",
    response_model=ResumableUploadResponse,
)
def resumable_upload_status(
    part_id: PartId,
    upload_id: UUID,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    pn = resolve_part_pn(database, part_id)
    actor_id = existing_integration_actor_id(database)
    require_upload_part(database, upload_id, pn, actor_id)
    return resumable.status(database, upload_id, actor_id, storage)


@router.post(
    "/parts/{part_id}/uploads/{upload_id}/parts/{number}/sign",
    response_model=UploadPartSignResponse,
)
def sign_resumable_part(
    part_id: PartId,
    upload_id: UUID,
    number: int,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = resolve_part_pn(database, part_id)
    actor_id = existing_integration_actor_id(database)
    require_upload_part(database, upload_id, pn, actor_id)
    signature = resumable.sign_part(database, upload_id, actor_id, number, storage)
    body = UploadPartSignResponse(
        url=signature.url, headers=signature.headers, expires_at=signature.expires_at
    ).model_dump(mode="json")
    record_request(database, integration, 200, body)
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return JSONResponse(status_code=200, content=body)


@router.post(
    "/parts/{part_id}/uploads/{upload_id}/complete",
    response_model=ResumableUploadResponse,
)
def complete_resumable_upload(
    part_id: PartId,
    upload_id: UUID,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = resolve_part_pn(database, part_id)
    actor_id = existing_integration_actor_id(database)
    require_upload_part(database, upload_id, pn, actor_id)
    result = resumable.complete(database, upload_id, actor_id, storage)
    body = result.model_dump(mode="json")
    record_request(database, integration, 200, body)
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return JSONResponse(status_code=200, content=body)


@router.delete("/parts/{part_id}/uploads/{upload_id}/resumable", status_code=204)
def cancel_resumable_upload(
    part_id: PartId,
    upload_id: UUID,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = resolve_part_pn(database, part_id)
    actor_id = existing_integration_actor_id(database)
    require_upload_part(database, upload_id, pn, actor_id)
    resumable.cancel(database, upload_id, actor_id, storage)
    record_request(database, integration, 204, {})
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return Response(status_code=204)


@router.post(
    "/parts/{part_id}/images",
    response_model=ImageRegistrationResponse,
    status_code=201,
)
def register_part_image(
    part_id: PartId,
    payload: IntegrationRegisterInput,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
    cloud: Annotated[CloudImages, Depends(get_cloud_images)],
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn = resolve_part_pn(database, part_id)
    actor_id = integration_actor_id(database)
    service_payload = RegisterImageInput(
        upload_id=payload.upload_id,
        pn_id=pn.id,
        source=payload.source,
        is_defect=payload.is_defect,
    )
    prepare_intent(database, actor_id, service_payload, cloud, uploaded_by=None)
    ticket = owned_ticket(database, payload.upload_id, actor_id)
    if ticket.target_pn_id is not None and ticket.target_pn_id != pn.id:
        raise HTTPException(409, "上传已登记到其他商品，请重新选择文件上传")
    recorded: dict = {}

    def before_commit(db, image, locked_pn, duplicate, restored):
        status_code = 200 if duplicate or restored else 201
        body = ImageRegistrationResponse(
            image=serialize_image(image, storage),
            duplicate=duplicate,
            restored=restored,
            gallery_revision=locked_pn.gallery_revision,
        ).model_dump(mode="json")
        recorded.update(body=body, status_code=status_code)
        record_request(db, integration, status_code, body)

    try:
        image, locked_pn, duplicate, restored = publish_intent(
            database,
            payload.upload_id,
            cloud,
            storage,
            actor_id=None,
            audit_detail=external_audit_detail(integration),
            before_commit=before_commit,
        )
    except IntegrityError:
        database.rollback()
        replayed = replay_if_recorded(database, integration)
        if replayed is None:
            raise
        return replayed
    if "body" not in recorded:
        raise HTTPException(409, "上传登记状态已变化，请重试")
    return JSONResponse(
        status_code=recorded["status_code"],
        content=recorded["body"],
        headers={"ETag": f'"{locked_pn.gallery_revision}"'},
    )


@router.patch("/images/{image_id}", response_model=ImageMutationResponse)
def update_part_image(
    image_id: UUID,
    payload: IntegrationImageUpdate,
    database: SessionDep,
    integration: IntegrationDep,
    storage: StorageDep,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    pn, image = lock_linked_image(database, image_id)
    changes = payload.model_dump(
        exclude_unset=True, exclude={"baseline_gallery_revision"}
    )
    service_payload = ImageUpdate(
        expected_revision=payload.baseline_gallery_revision, **changes
    )
    result = apply_image_update(
        database,
        pn,
        image,
        service_payload,
        storage,
        actor_id=None,
        audit_detail=external_audit_detail(integration),
    )
    body = result.model_dump(mode="json")
    record_request(database, integration, 200, body)
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return JSONResponse(
        status_code=200,
        content=body,
        headers={"ETag": f'"{pn.gallery_revision}"'},
    )


def _delete_revision(baseline: int | None, if_match: str | None) -> int:
    if baseline is None and if_match is None:
        raise HTTPException(428, "删除图片需要提供图库版本 baseline_gallery_revision 或 If-Match")
    if if_match is not None:
        if not _IF_MATCH.fullmatch(if_match):
            raise HTTPException(422, "If-Match 必须为带双引号的图库版本号")
        header_revision = int(if_match[1:-1])
        if header_revision > MAX_GALLERY_REVISION:
            raise HTTPException(422, "图库版本号超出范围")
        if baseline is not None and baseline != header_revision:
            raise HTTPException(422, "baseline_gallery_revision 与 If-Match 不一致")
        return header_revision
    return baseline


@router.delete("/images/{image_id}", status_code=204)
def delete_part_image(
    image_id: UUID,
    database: SessionDep,
    integration: IntegrationDep,
    baseline_gallery_revision: Annotated[
        int | None, Query(ge=0, le=MAX_GALLERY_REVISION)
    ] = None,
    if_match: Annotated[str | None, Header()] = None,
):
    replayed = replay_if_recorded(database, integration)
    if replayed is not None:
        return replayed
    revision = _delete_revision(baseline_gallery_revision, if_match)
    pn, image = lock_linked_image(database, image_id)
    check_revision(pn, revision)
    soft_delete_image(
        database,
        pn,
        image,
        actor_id=None,
        audit_detail=external_audit_detail(integration),
    )
    revision_after = pn.gallery_revision
    record_request(database, integration, 204, {"gallery_revision": revision_after})
    replayed = commit_or_replay(database, integration)
    if replayed is not None:
        return replayed
    return Response(status_code=204, headers={"ETag": f'"{revision_after}"'})
