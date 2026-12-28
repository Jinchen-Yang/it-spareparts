"""人工预览后启动可恢复合并；后台处理图片，接口不承载照片字节。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import func, select

from app.alias_schemas import MergeCreate, MergePage, MergePair, MergePreview, MergeResponse
from app.auth import AuthDep, SessionDep
from app.models import AliasMerge
from app.services.alias_merges import (
    change_merge_state,
    merge_response,
    prepare_merge,
    preview_merge,
)

router = APIRouter(prefix="/alias-merges", tags=["PN 别名合并"])


@router.get("", response_model=MergePage)
def list_merges(
    database: SessionDep,
    auth: AuthDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    rows = database.scalars(
        select(AliasMerge)
        .order_by(AliasMerge.created_at.desc(), AliasMerge.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return MergePage(
        items=[merge_response(row) for row in rows],
        total=database.scalar(select(func.count()).select_from(AliasMerge)),
        page=page,
        page_size=page_size,
    )


@router.post("/preview", response_model=MergePreview)
def preview(payload: MergePair, database: SessionDep, auth: AuthDep):
    return preview_merge(database, payload.source_pn_id, payload.target_pn_id, auth.user.id)


@router.post("", response_model=MergeResponse, status_code=202)
def create(payload: MergeCreate, database: SessionDep, auth: AuthDep, request: Request):
    return merge_response(
        prepare_merge(
            database,
            payload,
            auth.user.id,
            settings=request.app.state.settings,
            actor_user=auth.user.username,
        )
    )


@router.get("/{merge_id}", response_model=MergeResponse)
def get_merge(merge_id: UUID, database: SessionDep, auth: AuthDep):
    merge = database.get(AliasMerge, merge_id)
    if merge is None:
        raise HTTPException(404, "合并任务不存在")
    return merge_response(merge)


@router.post("/{merge_id}/retry", response_model=MergeResponse)
def retry(merge_id: UUID, database: SessionDep, auth: AuthDep):
    return merge_response(change_merge_state(database, merge_id, auth.user.id, cancel=False))


@router.post("/{merge_id}/cancel", response_model=MergeResponse)
def cancel(merge_id: UUID, database: SessionDep, auth: AuthDep):
    return merge_response(change_merge_state(database, merge_id, auth.user.id, cancel=True))
