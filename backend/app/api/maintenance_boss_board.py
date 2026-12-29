"""维保看板只读路由。保留静态路径优先顺序和统一发布开关。"""

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.maintenance_boss_board_access import (
    ReturnSheetScope,
    _allowed_scope,
    _project_card_scope as _project_card_scope,
    _return_sheet_project as _return_sheet_project,
    require_board_view,
)
from app.api.maintenance_boss_board_filters import (
    ProjectExportRequest,
    ProjectSearch,
    _validate_board_window,
    _validate_summary_window,
    contract_no_filter as contract_no_filter,
)
from app.api.maintenance_boss_board_reads import _list_projects, _orders, _project
from app.auth import current_role
from app.business_time import business_today
from app.db import get_db
from app.maintenance_boss import require_maintenance_boss
from app.security import UserContext, is_field_hidden, record_access_log, require_page
from app.services import maintenance_boss_board as board
from app.services import maintenance_project_export as project_export
from app.services import maintenance_return_sheet as return_sheet
from app.services.maintenance_read_api import Access, read_api
from app.services.maintenance_read_queue import MaintenanceReadRoute

router = APIRouter(
    prefix="/maintenance/boss-board",
    route_class=MaintenanceReadRoute,
    tags=["maintenance"],
    dependencies=[Depends(require_maintenance_boss)],
)


@router.get("/health")
def board_health(
    response: Response,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return board.health(db)


@router.get("/summary", dependencies=[Depends(_validate_summary_window)])
def board_summary(
    response: Response,
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return board.summary(db, user_ctx=ctx, date_from=date_from, date_to=date_to,
                         allowed_project_ids=_allowed_scope(db, ctx))


@router.get("/attention")
def board_attention(
    response: Response,
    limit: int = Query(10, ge=1, le=10),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return board.attention(db, user_ctx=ctx, limit=limit,
                           allowed_project_ids=_allowed_scope(db, ctx))


@router.get("/projects", dependencies=[Depends(_validate_board_window)])
async def board_projects(
    request: Request,
    response: Response,
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    lifecycle: str = Query("all", pattern=r"^(ongoing|ended|missing|payment_complete|all)$"),
    sort: str = Query("name", pattern=r"^(attention|orders|name|known_cost|cost_ratio)$"),
    has_activity: bool | None = Query(None),
    card_status: str | None = Query(None, pattern=r"^(normal|warning|alert)$"),
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    business_type: str = Query("all", pattern=board.BUSINESS_TYPE_FILTER_PATTERN),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    access = Access("boss_board_projects", "maintenance",
                    {"page": page, "page_size": page_size, "sort": sort})
    if q is not None:
        await access.record_attempt(ctx)  # 只记分页和排序，不记自由文本。
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "use_search_endpoint",
             "message": "项目搜索请使用 POST /maintenance/boss-board/projects/search"},
        )
    params = dict(page=page, page_size=page_size, lifecycle=lifecycle, sort=sort,
                  has_activity=has_activity, card_status_filter=card_status,
                  date_from=date_from, date_to=date_to, business_type=business_type)
    return await read_api(request, db, ctx, access, params, lambda tx: _list_projects(tx, ctx, params))


@router.post("/projects/search")
async def board_projects_search(
    request: Request,
    payload: ProjectSearch,
    response: Response,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    access = Access("boss_board_projects_search", "maintenance",
                    {"page": payload.page, "page_size": payload.page_size})
    params = dict(page=payload.page, page_size=payload.page_size, lifecycle=payload.lifecycle,
                  sort=payload.sort, q_text=payload.q, card_status_filter=payload.card_status,
                  business_type=payload.business_type)
    return await read_api(request, db, ctx, access, params, lambda tx: _list_projects(tx, ctx, params))


@router.get("/projects/export/options")
def board_project_export_options(
    response: Response,
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return project_export.export_options(ctx)


@router.post("/projects/export")
def board_project_export(
    payload: ProjectExportRequest,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> Response:
    record_access_log(
        ctx,
        "boss_board_projects_export",
        "maintenance",
        {
            "field_count": len(payload.fields),
            "searched": bool(payload.q and payload.q.strip()),
            "lifecycle": payload.lifecycle,
            "card_status": payload.card_status,
            "sort": payload.sort,
        },
    )
    try:
        content, row_count = project_export.build_project_export(
            db,
            user_ctx=ctx,
            field_keys=payload.fields,
            q_text=payload.q,
            lifecycle=payload.lifecycle,
            card_status=payload.card_status,
            sort=payload.sort,
            business_type=payload.business_type,
            allowed_project_ids=_allowed_scope(db, ctx),
        )
    except project_export.UnknownProjectExportField as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {
                "code": "invalid_export_fields",
                "message": "包含服务端白名单之外的导出字段",
                "fields": exc.fields,
            },
        ) from exc
    except project_export.ForbiddenProjectExportField as exc:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "export_field_permission_denied",
                "message": "所选字段超出当前账号的数据权限",
                "fields": exc.fields,
            },
        ) from exc
    except project_export.ProjectExportTooLarge as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "project_export_too_large", "message": str(exc)},
        ) from exc
    except board.BoardSortNotPermitted as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "sort_requires_cost_permission",
             "message": "按成本排序需要成本数据权限"},
        ) from exc
    except board.BoardCostContractNotPermitted as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "cost_contract_permission_required",
             "message": "成本及合同财务数据权限"},
        ) from exc

    return _xlsx_download(content, row_count, "maintenance-projects", "维保项目清单")


@router.get("/projects/{project_id}")
async def board_project(
    request: Request,
    response: Response,
    project_id: str = Path(..., min_length=1, max_length=36),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    """按稳定项目 ID 读取一张聚合卡；详情页不得靠名称搜索第 1 页猜项目。"""
    response.headers["Cache-Control"] = "no-store"
    access = Access("boss_board_project", project_id, {}, project_id=project_id)
    return await read_api(request, db, ctx, access, {}, lambda tx: _project(tx, ctx, project_id))


@router.get("/projects/{project_id}/orders")
async def board_project_orders(
    request: Request,
    response: Response,
    project_id: str = Path(..., min_length=1, max_length=36),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    contract_no: str | None = Depends(contract_no_filter),
    selected_source_order_id: str | None = Query(None, min_length=1, max_length=64),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    access = Access("boss_board_project_orders", project_id, {"page": page, "page_size": page_size},
                    project_id=None if project_id == board.UNASSIGNED_BUCKET else project_id)
    params = dict(page=page, page_size=page_size, contract_no=contract_no,
                  selected_source_order_id=selected_source_order_id)
    return await read_api(request, db, ctx, access, params,
                          lambda tx: _orders(tx, ctx, project_id, params), fast=True)


@router.get("/orders/{source_order_id}/lines")
def board_order_lines(
    response: Response,
    source_order_id: str = Path(..., min_length=1, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if not board.order_exists(db, source_order_id=source_order_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "单据不存在")
    allowed = _allowed_scope(db, ctx)
    if allowed is not None:
        # 本人范围账号：单据必须归属于其可见项目，否则 404（不暴露存在性）。
        # 未归属单没有「本人范围」可言，同样 404——与 /projects/{id}/orders 口径一致。
        owner_project = board.order_project_id(db, source_order_id=source_order_id)
        if owner_project is None or owner_project not in allowed:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "单据不存在")
    return board.order_lines(db, user_ctx=ctx, source_order_id=source_order_id,
                             page=page, page_size=page_size)


@router.get("/projects/{project_id}/quantity-review")
def board_quantity_review(
    response: Response,
    project_id: str = Path(..., min_length=1, max_length=36),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    _page: None = Depends(require_page("page_maintenance")),
    ctx: UserContext = Depends(require_board_view),
) -> dict:
    from app.api.maintenance_project_scope import resolve_visible_project_ids
    from app.services.maintenance_quantity_review import (
        project_quantity_review,
        quantity_review_scope,
    )

    response.headers["Cache-Control"] = "no-store"
    allowed = quantity_review_scope(db, ctx)
    if (allowed is not None and project_id not in allowed) or not board.project_exists(db, project_id=project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在或无权查看")
    demands = resolve_visible_project_ids(db, ctx)
    result = project_quantity_review(
        db, project_id, allowed=allowed, can_view_issues=not is_field_hidden(ctx, "unit_cost"),
    )
    result["can_view_demands"] = demands is None or project_id in demands
    return result


@router.get("/projects/{project_id}/return-sheet")
def board_return_sheet(
    response: Response,
    scope: ReturnSheetScope,
    q: str = Query("", max_length=128),
    status: return_sheet.SheetStatus = "all",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
) -> dict:
    db, ctx, project_id = scope
    response.headers["Cache-Control"] = "no-store"
    return return_sheet.return_sheet(
        db, project_id, q=q, status=status, page=page, page_size=page_size,
        can_view_issues=not is_field_hidden(ctx, "unit_cost"),
    )


@router.get("/projects/{project_id}/return-sheet.xlsx")
def board_return_sheet_export(
    scope: ReturnSheetScope,
    q: str = Query("", max_length=128),
    status: return_sheet.SheetStatus = "all",
) -> Response:
    db, ctx, project_id = scope
    result = return_sheet.return_sheet(db, project_id, q=q, status=status)
    try:
        content = return_sheet.export_return_sheet(result["rows"])
    except project_export.ProjectExportTooLarge as exc:
        raise HTTPException(422, str(exc)) from exc
    record_access_log(ctx, "maintenance_return_sheet_export", "maintenance", {
        "project_id": project_id, "status": status, "searched": bool(q.strip()), "rows": result["total"],
    })
    return _xlsx_download(content, result["total"], "return-sheet", "领用退回表")


def _xlsx_download(content: bytes, rows: int, stem: str, title: str) -> Response:
    stamp = business_today().strftime("%Y%m%d")
    filename = quote(f"{title}-{stamp}.xlsx")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": (
                f'attachment; filename="{stem}-{stamp}.xlsx"; '
                f"filename*=UTF-8''{filename}"
            ),
            "X-Export-Row-Count": str(rows),
        },
    )
