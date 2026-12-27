"""只验证独立前端发布的路由边界，不操作线上 nginx。"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "frontend_assets", ROOT / "deploy/render_frontend_assets.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


@pytest.mark.parametrize("path", ["frontend/nginx.conf", "deploy/nginx.production.conf"])
def test_static_proxy_preserves_business_apis_native_auth_and_cache_rules(path):
    source = (ROOT / path).read_text()
    rendered = MODULE.render_assets_proxy(source, "shop-assets-123abcd")
    # 真正的 API、原生权限、WebSocket 和跳转保持逐字一致。
    start, end = source.index("location = /collaboration"), source.index("location /assets/")
    assert source[start:end] in rendered
    assert source[: source.index("    set $nocodb_upstream")] in rendered
    assert rendered.count("proxy_pass $shop_assets_upstream$request_uri;") == 3
    assert "if ($nocodb_onboarding) { rewrite ^ /nc last; }" in rendered
    assert "expires 30d;" in rendered
    assert rendered.count("'no-cache'") + rendered.count('"no-cache"') == 2
    assert "try_files $uri $uri/ /index.html;" not in rendered


@pytest.mark.parametrize("alias", ["backend", "shop-assets-123abcd;", "../secrets"])
def test_static_proxy_rejects_unreviewed_hosts_and_injection(alias):
    with pytest.raises(ValueError):
        MODULE.render_assets_proxy((ROOT / "deploy/nginx.production.conf").read_text(), alias)


def test_static_proxy_rejects_changed_or_already_rendered_config():
    source = (ROOT / "deploy/nginx.production.conf").read_text()
    with pytest.raises(ValueError):
        MODULE.render_assets_proxy(
            source.replace("try_files $uri $uri/ /index.html;", ""), "shop-assets-123abcd"
        )
    with pytest.raises(ValueError):
        MODULE.render_assets_proxy(
            MODULE.render_assets_proxy(source, "shop-assets-123abcd"), "shop-assets-765fedc"
        )


def test_rollback_html_keeps_both_old_and_new_immutable_chunks_available():
    source = (ROOT / "deploy/nginx.production.conf").read_text()
    rollback = MODULE.render_assets_proxy(source, "shop-assets-123abcd", include_html=False)
    assert rollback.count("try_files $uri $uri/ /index.html;") == 2
    assert rollback.count("proxy_pass $shop_assets_upstream$request_uri;") == 1
    assert "location /assets/ { proxy_pass $shop_assets_upstream$request_uri;" in rollback
