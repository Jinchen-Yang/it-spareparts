"""生产配置静态预检：不启动容器、不访问 OSS、不触碰生产服务。"""

import argparse
import math
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from dotenv import dotenv_values


def validate(values: dict) -> list[str]:
    values = {name: value or "" for name, value in values.items()}
    errors = []
    required = (
        "SHOP_RELEASE",
        "SHOP_RUNTIME_ENV_FILE",
        "SHOP_PUBLIC_ORIGIN",
        "SHOP_FRONTEND_PORT",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "CONTAINER_DATABASE_URL",
        "OSS_REGION",
        "OSS_ENDPOINT",
        "OSS_BUCKET",
        "OSS_ACCESS_KEY_ID",
        "OSS_ACCESS_KEY_SECRET",
        "CLOUD_IMAGES_URL",
        "CLOUD_IMAGES_SECRET",
    )
    for name in required:
        if not values.get(name):
            errors.append(f"缺少 {name}")
    ranges = {
        "SESSION_TTL_SECONDS": (28800, 300, 2592000, True),
        "CLOUD_IMAGES_TIMEOUT_SECONDS": (60, 1, 90, False),
        "CLOUD_BUNDLE_TIMEOUT_SECONDS": (300, 30, 900, False),
        "BUNDLE_JOB_TIMEOUT_SECONDS": (900, 60, 1800, True),
        "VISION_MODEL_TIMEOUT_SECONDS": (45, 1, 45, False),
        "RESEARCH_TIMEOUT_SECONDS": (60, 1, 120, False),
        "RESEARCH_BUDGET_TOKENS": (24000, 1, 2147483647, True),
        "RESEARCH_UNKNOWN_IMAGE_TOKENS": (16386, 16386, 2147483647, True),
        "AI_CONFIDENCE_THRESHOLD": (0.7, 0.7, 1, False),
        "AI_WORKER_CONCURRENCY": (10, 1, 10, True),
    }
    for name, (default, minimum, maximum, integer) in ranges.items():
        try:
            raw = values.get(name, default)
            number = int(raw) if integer else float(raw)
            if not math.isfinite(number) or not minimum <= number <= maximum:
                raise ValueError
        except (ValueError, TypeError):
            errors.append(
                f"{name} 必须在 {minimum}–{maximum} 范围内" + ("且为整数" if integer else "")
            )
    if len(values.get("WATERMARK_TEXT", "")) > 100:
        errors.append("WATERMARK_TEXT 不能超过100字符")
    if values.get("CLOUD_BUNDLE_FONT_PATH"):
        errors.append("CLOUD_BUNDLE_FONT_PATH 只应配置在同地域云运行端")
    for role in ("VISION", "TEXT", "SEARCH"):
        names = [f"{role}_MODEL_{part}" for part in ("PROVIDER", "NAME", "API_KEY", "BASE_URL")]
        if not any(values.get(name) for name in names):
            continue  # 账号暂缺时明确未配置，不阻止独立图库和库存部署。
        if not all(values.get(name) for name in names):
            errors.append(f"{role}_MODEL_* 四项须全部配置或全部留空")
        providers = {"glm", "deepseek", "qwen"}
        provider = values.get(f"{role}_MODEL_PROVIDER", "")
        if provider not in providers:
            errors.append(f"{role}_MODEL_PROVIDER 不支持该提供方")
        try:
            model_url = urlsplit(values.get(f"{role}_MODEL_BASE_URL", ""))
            if (
                model_url.scheme != "https"
                or not model_url.hostname
                or model_url.username
                or model_url.password
                or model_url.query
                or model_url.fragment
            ):
                raise ValueError
            if role == "SEARCH" and provider == "qwen" and "compatible-mode" in model_url.path:
                errors.append("通义 SEARCH_MODEL_BASE_URL 必须使用原生搜索接口前缀")
        except ValueError:
            errors.append(f"{role}_MODEL_BASE_URL 必须是无凭据、无查询串的 HTTPS 地址")
    if values.get("APP_ENV") != "production":
        errors.append("APP_ENV 必须为 production")
    if not re.fullmatch(r"[0-9a-f]{7,40}", values.get("SHOP_RELEASE", "")):
        errors.append("SHOP_RELEASE 使用审核通过的 Git 提交 SHA，不使用 latest")
    try:
        if not 20000 <= int(values.get("SHOP_FRONTEND_PORT", "")) <= 29999:
            raise ValueError
    except ValueError:
        errors.append("SHOP_FRONTEND_PORT 必须在 20000–29999；执行前另用 ss 核查占用")
    for name in ("SHOP_PUBLIC_ORIGIN", "OSS_ENDPOINT", "CLOUD_IMAGES_URL"):
        try:
            url = urlsplit(values.get(name, ""))
        except ValueError:
            errors.append(f"{name} 地址格式无效")
            continue
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            errors.append(f"{name} 必须是无凭据、无查询串的 HTTPS 地址")
        if name in {"SHOP_PUBLIC_ORIGIN", "OSS_ENDPOINT"} and url.path not in {"", "/"}:
            errors.append(f"{name} 不应包含路径")
    if len(values.get("POSTGRES_PASSWORD", "")) < 16:
        errors.append("POSTGRES_PASSWORD 至少 16 字符，不能复用开发口令")
    if len(values.get("CLOUD_IMAGES_SECRET", "")) < 32:
        errors.append("CLOUD_IMAGES_SECRET 至少 32 字符，与云处理器保持一致")
    try:
        url = urlsplit(values.get("CONTAINER_DATABASE_URL", ""))
        port = url.port
    except ValueError:
        errors.append("CONTAINER_DATABASE_URL 端口或地址无效")
        return errors
    if (
        url.scheme != "postgresql+psycopg"
        or url.hostname != "db"
        or port not in {None, 5432}
        or unquote(url.username or "") != values.get("POSTGRES_USER")
        or unquote(url.password or "") != values.get("POSTGRES_PASSWORD")
        or unquote(url.path.lstrip("/")) != values.get("POSTGRES_DB")
    ):
        errors.append("CONTAINER_DATABASE_URL 必须指向独立 db，并与 POSTGRES_* 一致")
    if values.get("POSTGRES_DB") in {"itshop_prod", "postgres", "shop_test"}:
        errors.append("POSTGRES_DB 不能使用旧库、系统库或测试库名称")
    path = Path(values.get("SHOP_RUNTIME_ENV_FILE", ""))
    if (
        not path.is_absolute()
        or ".." in path.parts
        or Path("/root/IT-shop/private") not in path.parents
    ):
        errors.append("生产环境文件应位于 /root/IT-shop/private/ 的仓库外目录")
    if values.get("OSS_REGION", "").startswith("oss-"):
        errors.append("OSS_REGION 使用 cn-hangzhou 一类地域 ID，不带 oss- 前缀")
    for name in ("SHOP_INGRESS_NETWORK", "NOCODB_FRONTEND_NETWORK"):
        # 只做静态格式校验；网络是否已存在由发布窗口用 docker network inspect 现场核验。
        if values.get(name) and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", values[name]):
            errors.append(f"{name} 若设置必须是合法的 Docker 网络名")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    if args.env_file.stat().st_mode & 0o077:
        parser.exit(1, "环境文件必须为 owner-only 权限（0600）；未读取内容。\n")
    values = dict(dotenv_values(args.env_file, interpolate=False))
    errors = validate(values)
    runtime_file = values.get("SHOP_RUNTIME_ENV_FILE")
    if runtime_file and Path(runtime_file).resolve() != args.env_file.resolve():
        errors.append("SHOP_RUNTIME_ENV_FILE 必须与本次预检的 --env-file 为同一个文件")
    for error in errors:
        print(error)
    if errors:
        parser.exit(1, "配置预检失败，未启动任何服务。\n")
    bundle_timeout = float(values.get("CLOUD_BUNDLE_TIMEOUT_SECONDS", 300))
    print(f"ZIP云端预算{bundle_timeout:g}秒；函数计算及HTTP网关超时至少{bundle_timeout + 15:g}秒。")
    print("静态配置通过；端口占用、云端同地域、OSS权限和HTTPS仍须现场核验。")


if __name__ == "__main__":
    main()
