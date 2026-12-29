"""维保看板路由顺序、授权依赖与下载响应契约。"""

from datetime import date
from urllib.parse import quote

import pytest
from fastapi import HTTPException

from app.api import maintenance_boss_board as api
from app.api import maintenance_boss_board_access as access
from app.api import maintenance_boss_board_filters as filters
from app.auth import current_role
from app.maintenance_boss import require_maintenance_boss
from app.security import UserContext
from app.services.maintenance_read_queue import MaintenanceReadRoute


def test_registered_board_endpoints_keep_order_and_authentication():
    routes = api.router.routes
    prefix = "/maintenance/boss-board"
    expected = [
        ("GET", "/health", api.board_health),
        ("GET", "/summary", api.board_summary),
        ("GET", "/attention", api.board_attention),
        ("GET", "/projects", api.board_projects),
        ("POST", "/projects/search", api.board_projects_search),
        ("GET", "/projects/export/options", api.board_project_export_options),
        ("POST", "/projects/export", api.board_project_export),
        ("GET", "/projects/{project_id}", api.board_project),
        ("GET", "/projects/{project_id}/orders", api.board_project_orders),
        ("GET", "/orders/{source_order_id}/lines", api.board_order_lines),
        ("GET", "/projects/{project_id}/quantity-review", api.board_quantity_review),
        ("GET", "/projects/{project_id}/return-sheet", api.board_return_sheet),
        ("GET", "/projects/{project_id}/return-sheet.xlsx", api.board_return_sheet_export),
    ]
    assert [(route.methods, route.path, route.endpoint) for route in routes] == [
        ({method}, prefix + path, endpoint) for method, path, endpoint in expected
    ]
    assert api.require_board_view is access.require_board_view
    assert api.contract_no_filter is filters.contract_no_filter
    for route in routes:
        assert isinstance(route, MaintenanceReadRoute)
        deps = {dep.call: dep for dep in route.dependant.dependencies}
        assert require_maintenance_boss in deps, route.path
        if route.endpoint in (api.board_return_sheet, api.board_return_sheet_export):
            deps = {dep.call: dep for dep in deps[access._return_sheet_project].dependencies}
        assert current_role in deps and access.require_board_view in deps, route.path
        if route.endpoint is api.board_project_orders:
            assert filters.contract_no_filter in deps


def test_card_wall_exception_does_not_expand_project_or_export_scope(monkeypatch):
    from app.services import maintenance_project_assignments as assignments

    ctx = UserContext(user_id="manager", role="maintenance_manager", permissions={"page_maintenance": True})
    monkeypatch.setattr(assignments, "maintenance_scope_project_ids", lambda db, user: {"mine"})
    assert api.require_board_view(ctx) is ctx
    assert api._project_card_scope(None, ctx) is None
    assert api._allowed_scope(None, ctx) == {"mine"}
    with pytest.raises(HTTPException) as denied:
        api._project(None, ctx, "other")
    assert denied.value.status_code == 404


@pytest.mark.parametrize(("stem", "title"), [
    ("maintenance-projects", "维保项目清单"),
    ("return-sheet", "领用退回表"),
])
def test_spreadsheet_download_metadata(monkeypatch, stem, title):
    monkeypatch.setattr(api, "business_today", lambda: date(2026, 1, 2))
    response = api._xlsx_download(b"spreadsheet", 42, stem, title)
    assert response.body == b"spreadsheet"
    assert response.media_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Export-Row-Count"] == "42"
    assert response.headers["Content-Disposition"] == (
        f'attachment; filename="{stem}-20260102.xlsx"; '
        f"filename*=UTF-8''{quote(title)}-20260102.xlsx"
    )
