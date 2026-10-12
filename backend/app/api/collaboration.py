"""管理员可查看原 Excel 全字段；每次覆盖先预览后确认。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.auth import AdminDep, SessionDep
from app.collaboration_models import WorkbookEdit
from app.collaboration_schemas import (
    CollaborationRowPage,
    EditHistoryPage,
    EditPreviewInput,
    EditPreviewResponse,
    WorkbookPage,
)
from app.inventory_models import WorkbookArchive
from app.services import collaboration

router = APIRouter(prefix="/collaboration", tags=["Excel 协作表"])
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/workbooks", response_model=WorkbookPage)
def workbooks(database: SessionDep, auth: AdminDep, page: Page = 1, page_size: PageSize = 50):
    rows = database.scalars(
        select(WorkbookArchive)
        .order_by(WorkbookArchive.created_at.desc(), WorkbookArchive.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return dict(
        items=[collaboration.workbook_view(database, row) for row in rows],
        total=database.scalar(select(func.count()).select_from(WorkbookArchive)),
        page=page,
        page_size=page_size,
    )


@router.get("/workbooks/{archive_id}/rows", response_model=CollaborationRowPage)
def rows(
    archive_id: UUID,
    request: Request,
    database: SessionDep,
    auth: AdminDep,
    sheet_name: str | None = None,
    page: Page = 1,
    page_size: PageSize = 50,
):
    return collaboration.read_rows(
        database,
        collaboration.archive_or_404(database, archive_id),
        request.app.state.storage,
        sheet_name,
        page,
        page_size,
    )


@router.post("/workbooks/{archive_id}/previews", response_model=EditPreviewResponse)
def preview(archive_id: UUID, payload: EditPreviewInput, database: SessionDep, auth: AdminDep):
    return collaboration.preview_edit(
        database, collaboration.archive_or_404(database, archive_id), payload, auth.user.id
    )


@router.post("/previews/{preview_id}/confirm", response_model=EditPreviewResponse)
def confirm(preview_id: UUID, database: SessionDep, auth: AdminDep):
    return collaboration.confirm_edit(database, preview_id, auth.user.id)


@router.get("/workbooks/{archive_id}/history", response_model=EditHistoryPage)
def history(
    archive_id: UUID, database: SessionDep, auth: AdminDep, page: Page = 1, page_size: PageSize = 50
):
    collaboration.archive_or_404(database, archive_id)
    statement = select(WorkbookEdit).where(
        WorkbookEdit.archive_id == archive_id, WorkbookEdit.status == "applied"
    )
    rows = database.scalars(
        statement.order_by(WorkbookEdit.applied_revision.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return dict(
        items=[collaboration.edit_view(row, history=True) for row in rows],
        total=database.scalar(select(func.count()).select_from(statement.subquery())),
        page=page,
        page_size=page_size,
    )
