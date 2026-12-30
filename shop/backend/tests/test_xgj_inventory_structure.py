"""库存上架 API 拆分契约。离线核对路由、依赖注入和模块边界。"""

import ast
from pathlib import Path

API = Path(__file__).resolve().parents[1] / "app" / "api"
ENTRY = "xgj_inventory"


def _parse(module):
    source = (API / f"{module}.py").read_text(encoding="utf-8")
    return ast.parse(source, filename=module)


def test_inventory_module_boundaries():
    allowed = {
        "xgj_inventory_listing": set(),
        "xgj_inventory_schemas": set(),
        "xgj_inventory_commands": {"xgj_inventory_listing", "xgj_inventory_schemas"},
        "xgj_inventory_query": {"xgj_inventory_listing"},
    }
    for module, dependencies in allowed.items():
        for node in ast.walk(_parse(module)):
            if isinstance(node, ast.ImportFrom):
                name = (node.module or "").split(".")[-1]
                if name.startswith(ENTRY):
                    assert name in dependencies, (module, name)
                for item in node.names:
                    if item.name.startswith(ENTRY):
                        assert item.name in dependencies, (module, item.name)
            if isinstance(node, ast.Import):
                for item in node.names:
                    name = item.name.split(".")[-1]
                    if name.startswith(ENTRY):
                        assert name in dependencies, (module, name)
    for path in API.glob("xgj_inventory*.py"):
        assert len(path.read_text(encoding="utf-8").splitlines()) <= 450, path.name


def test_inventory_endpoint_contract():
    expected = {
        "store_listings": ("get", "/store-listings"),
        "inventory": ("get", "/inventory"),
        "inventory_image": ("get", "/inventory/images/{image_id}"),
        "listing_media": ("api_route", "/listing-media/{key:path}"),
        "categories": ("get", "/categories"),
        "sync_listing_categories": ("post", "/categories/sync"),
        "publish_inventory": ("post", "/inventory/{sku_id}/publish"),
        "edit_inventory_description": ("post", "/inventory/{sku_id}/description"),
        "delist_inventory": ("post", "/inventory/{sku_id}/delist"),
        "create_batch": ("post", "/inventory/batches"),
        "recent_batches": ("get", "/inventory/batches"),
        "batch_detail": ("get", "/inventory/batches/{request_id}"),
    }
    models = {
        "publish_inventory": "PublishInput",
        "edit_inventory_description": "DescriptionInput",
        "delist_inventory": "DelistInput",
        "create_batch": "BatchInput",
    }
    actual = {}
    includes = []
    for node in _parse(ENTRY).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if ast.unparse(node.value.func) == "router.include_router":
                includes.append(ast.unparse(node.value.args[0]))
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            if not ast.unparse(decorator.func).startswith("router."):
                continue
            actual[node.name] = decorator.func.attr, ast.literal_eval(decorator.args[0])
            annotations = {arg.arg: ast.unparse(arg.annotation) for arg in node.args.args}
            auth = [dep for dep in annotations.values() if dep in {"AdminDep", "AuthDep"}]
            options = {kw.arg: ast.literal_eval(kw.value) for kw in decorator.keywords}
            if node.name == "listing_media":
                assert options == {"methods": ["GET", "HEAD"], "include_in_schema": False}
                assert not auth
            else:
                assert auth == ["AuthDep"], node.name
            if node.name in models:
                assert annotations["payload"] == models[node.name]
                assert options["status_code"] == 202
    assert includes == ["xgj_shops.router", "xgj_review.router"]
    assert list(actual.items()) == list(expected.items())


def test_inventory_review_remains_admin_only():
    review = next(
        node
        for node in _parse("xgj_review").body
        if isinstance(node, ast.FunctionDef) and node.name == "review_listing"
    )
    assert any(
        ast.unparse(decorator.func) == "router.post"
        and ast.literal_eval(decorator.args[0]) == "/inventory/{sku_id}/review"
        for decorator in review.decorator_list
    )
    annotations = {arg.arg: ast.unparse(arg.annotation) for arg in review.args.args}
    assert annotations["admin"] == "AdminDep"
