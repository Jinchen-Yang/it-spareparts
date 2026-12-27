"""商城管理员按实物验收维保返件或拒收余量。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.auth import AdminDep, SessionDep
from app.services import return_handoffs, warehouse


def _require_unified(request: Request, response: Response):
    settings = request.app.state.settings
    if not settings.unified_mode or not settings.unified_return_handoffs_enabled:
        raise HTTPException(404, "未启用统一返件交接")
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/return-handoffs", tags=["维保返件交接"], dependencies=[Depends(_require_unified)]
)


@router.get("")
def inbox(
    admin: AdminDep,
    db: SessionDep,
    scope: Literal["open", "all"] = "open",
    page: Annotated[int, Query(ge=1, le=10_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return return_handoffs.inbox(db, scope, page, page_size)


@router.get("/{handoff_id}")
def detail(handoff_id: UUID, admin: AdminDep, db: SessionDep):
    return return_handoffs.detail(db, handoff_id)


@router.post("/{handoff_id}/receive")
def receive(
    handoff_id: UUID,
    payload: return_handoffs.Receive,
    admin: AdminDep,
    db: SessionDep,
    request: Request,
):
    settings = request.app.state.settings
    warehouse.require_enabled(settings)
    if settings.inventree_backend != "shop":
        raise HTTPException(409, "维保返件验收仅支持商城库房")
    return return_handoffs.apply(db, admin.user.id, handoff_id, payload)


@router.post("/{handoff_id}/reject")
def reject(handoff_id: UUID, payload: return_handoffs.Reject, admin: AdminDep, db: SessionDep):
    return return_handoffs.apply(db, admin.user.id, handoff_id, payload)
