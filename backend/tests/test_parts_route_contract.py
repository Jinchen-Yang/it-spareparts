"""型号路由顺序、实名编辑与页面授权边界。"""

import pytest
from fastapi import HTTPException

from app import config
from app.api import parts
from app.auth import current_identity, current_role
from app.db import get_db
from app.security import UserContext, get_current_user_context
from app.services.maintenance_read_queue import MaintenanceReadRoute

# 保留注册顺序，避免动态路径遮住更具体的查询。
ROUTES = (
    ("GET", "/suggest", "suggest"),
    ("GET", "/search", "search"),
    ("GET", "/categories", "part_categories"),
    ("GET", "/overview", "overview"),
    ("POST", "/price-refs", "price_refs"),
    ("GET", "/purchases", "purchases"),
    ("GET", "/sales", "sales"),
    ("GET", "/{part_id}/pool-reference", "pool_reference"),
    ("POST", "/pool-references", "pool_references"),
    ("GET", "/master/check", "master_check_duplicates"),
    ("POST", "/master", "master_create"),
    ("PATCH", "/master", "master_edit_part"),
    ("GET", "/master/{part_id}/edit-state", "master_edit_state"),
    ("GET", "/master/{part_id}/catalog-sync", "master_catalog_sync_status"),
    ("GET", "/master/{part_id}/edit-history", "master_edit_history"),
    ("GET", "/master/categories", "master_categories"),
    ("GET", "/master/suggest", "master_suggest"),
    ("GET", "/master/batch-preview", "master_batch_preview"),
    ("POST", "/master/batch-apply", "master_batch_apply"),
)


def test_parts_routes_keep_login_and_independent_page_grants(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_RBAC", True)
    for route, (method, path, name) in zip(parts.router.routes, ROUTES, strict=True):
        assert route.path == f"/parts{path}"
        assert route.methods == {method}
        assert route.endpoint is getattr(parts, name)
        assert isinstance(route, MaintenanceReadRoute)
        dependencies = {dep.call for dep in route.dependant.dependencies}
        assert current_role in dependencies
        assert (current_identity in dependencies) == (name in {"master_create", "master_edit_part"})
        gates = dependencies - {current_role, current_identity, get_db, get_current_user_context}
        if name.startswith("master_"):
            allowed, denied = "page_master_data", "page_pool_analysis"
        elif name.startswith("pool_"):
            allowed, denied = "page_pool_analysis", "page_master_data"
        else:
            assert not gates, name
            continue
        gate, = gates
        gate(ctx=UserContext("u", "readonly", permissions={allowed: True, denied: False}))
        with pytest.raises(HTTPException) as error:
            gate(ctx=UserContext("u", "readonly", permissions={allowed: False, denied: True}))
        assert error.value.status_code == 403


@pytest.mark.parametrize("identity", [
    {"sub": "legacy"},
    {"sub": "fallback", "authn": "sys_user", "fb": True},
    {"sub": " ", "authn": "sys_user"},
])
def test_manual_create_rejects_missing_or_shared_identity_before_query(identity):
    with pytest.raises(HTTPException) as error:
        parts.master_create(parts.PartCreate(pn_std="TEST"), db=None, ident=identity)
    assert error.value.status_code == 403


def test_batch_freeze_is_still_controlled_by_parts_entry(monkeypatch):
    monkeypatch.setattr(parts, "BATCH_APPLY_FROZEN", True)
    with pytest.raises(HTTPException) as error:
        parts.master_batch_apply(parts.BatchApply(part_ids=[1]), db=None)
    assert error.value.status_code == 503
