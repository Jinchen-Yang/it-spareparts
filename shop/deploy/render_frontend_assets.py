"""把静态入口指向已验证的内部前端容器，保留现有 API 与 NocoDB 门禁。

用于前端独立发布：先启动静态副本并保留旧指纹资源，再测试配置，最后
对现有入口 nginx 优雅 reload。此模块只生成配置，不连接或修改生产。
"""

import re


def render_assets_proxy(source: str, alias: str, *, include_html: bool = True) -> str:
    if not re.fullmatch(r"shop-assets-[a-f0-9]{7,40}", alias):
        raise ValueError("静态副本别名无效")
    marker = "    set $nocodb_upstream http://nocodb:8080;"
    fallback = "try_files $uri $uri/ /index.html;"
    asset_start = "location /assets/ {"
    if (
        source.count(marker) != 1
        or source.count(fallback) != 2
        or source.count(asset_start) != 1
        or "$shop_assets_upstream" in source
    ):
        raise ValueError("前端配置结构发生变化，必须重新审核")
    result = source.replace(marker, marker + f"\n    set $shop_assets_upstream http://{alias}:80;")
    proxy = (
        "proxy_pass $shop_assets_upstream$request_uri; "
        "proxy_hide_header Cache-Control; proxy_connect_timeout 1s; "
        "proxy_read_timeout 15s;"
    )
    result = result.replace(asset_start, asset_start + " " + proxy)
    if include_html:
        result = result.replace(fallback, proxy)
    return result
