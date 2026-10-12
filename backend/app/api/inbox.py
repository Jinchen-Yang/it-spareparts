"""登录员工共享图片收件箱；仅接收环节使用本人票据，归类使用独立收件箱授权。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select

from app.auth import AuthDep, SessionDep
from app.inbox_models import ImageInbox
from app.inbox_schemas import (
    InboxClaim,
    InboxConfirm,
    InboxItem,
    InboxPage,
    InboxReceive,
    InboxRevision,
)
from app.services import inbox
from app.services.gallery import StorageDep

router = APIRouter(prefix="/inbox", tags=["共享图片收件箱"])


@router.post("", response_model=InboxItem, status_code=202)
def receive(payload: InboxReceive, database: SessionDep, auth: AuthDep, storage: StorageDep):
    return inbox.serialize(database, inbox.receive(database, auth.user.id, payload), storage)


@router.get("", response_model=InboxPage)
def list_items(
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    status: Literal[
        "unassigned", "all", "receiving", "ready", "assigning", "assigned", "failed", "deleted"
    ] = "unassigned",
    mine: bool = False,
    group_id: UUID | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    filters = []
    if status == "unassigned":
        filters.append(ImageInbox.status.in_(["receiving", "ready", "assigning", "failed"]))
    elif status != "all":
        filters.append(ImageInbox.status == status)
    if mine:
        filters.append(ImageInbox.uploaded_by == auth.user.id)
    if group_id:
        filters.append(ImageInbox.group_id == group_id)
    total = database.scalar(select(func.count()).select_from(ImageInbox).where(*filters))
    ordering = (
        (ImageInbox.client_order, ImageInbox.created_at, ImageInbox.id)
        if group_id
        else (ImageInbox.created_at.desc(), ImageInbox.id)
    )
    rows = database.scalars(
        select(ImageInbox)
        .where(*filters)
        .order_by(*ordering)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return dict(
        items=[inbox.serialize(database, row, storage) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{identifier}", response_model=InboxItem)
def detail(identifier: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    row = database.get(ImageInbox, identifier)
    if row is None:
        raise HTTPException(404, "收件箱照片不存在")
    return inbox.serialize(database, row, storage)


@router.post("/{identifier}/claim", response_model=InboxItem)
def claim(
    identifier: UUID, payload: InboxClaim, database: SessionDep, auth: AuthDep, storage: StorageDep
):
    return inbox.serialize(
        database, inbox.claim(database, identifier, auth.user.id, payload), storage
    )


@router.delete("/{identifier}/claim", response_model=InboxItem)
def release_claim(
    identifier: UUID,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    expected_revision: int = Query(ge=0),
):
    return inbox.serialize(
        database,
        inbox.release_claim(database, identifier, auth.user.id, expected_revision),
        storage,
    )


@router.post("/{identifier}/confirm", response_model=InboxItem, status_code=202)
def confirm(
    identifier: UUID,
    payload: InboxConfirm,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    return inbox.serialize(
        database, inbox.confirm(database, identifier, auth.user.id, payload), storage
    )


@router.post("/{identifier}/recognize", response_model=InboxItem, status_code=202)
def recognize(
    identifier: UUID,
    payload: InboxRevision,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    return inbox.serialize(
        database,
        inbox.request_recognition(database, identifier, auth.user.id, payload.expected_revision),
        storage,
    )


@router.post("/{identifier}/retry", response_model=InboxItem, status_code=202)
def retry(
    identifier: UUID,
    payload: InboxRevision,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    return inbox.serialize(
        database,
        inbox.retry(database, identifier, auth.user.id, payload.expected_revision),
        storage,
    )


@router.delete("/{identifier}", response_model=InboxItem)
def delete(
    identifier: UUID,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    expected_revision: int = Query(ge=0),
):
    return inbox.serialize(
        database, inbox.soft_delete(database, identifier, auth.user.id, expected_revision), storage
    )
