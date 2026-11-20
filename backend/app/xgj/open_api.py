"""闲管家开放平台签名与 HTTPS 调用。"""

import hashlib
import json
import time
from typing import Any

import httpx

from app.config import Settings

OPEN_API_ORIGIN = "https://open.goofish.pro"
MIN_REQUEST_INTERVAL_SECONDS = 0.125


class OpenApiError(RuntimeError):
    """请求未取得可确认的结果。"""


class OpenApiRejected(OpenApiError):
    """开放平台明确拒绝请求。"""


def md5(value: bytes) -> str:
    # 协议要求 MD5。这里不用于保存密码。
    return hashlib.md5(value, usedforsecurity=False).hexdigest()


class OpenApi:
    def __init__(self, client: httpx.Client, settings: Settings) -> None:
        self.client = client
        self.app_key = settings.xgj_open_api_app_key.get_secret_value().strip()
        self.app_secret = settings.xgj_open_api_app_secret.get_secret_value().strip()
        self.next_request_at = 0.0

    def post(self, endpoint: str, payload: dict[str, Any]) -> Any:
        delay = self.next_request_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_request_at = time.monotonic() + MIN_REQUEST_INTERVAL_SECONDS
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        sign = md5(f"{self.app_key},{md5(body)},{timestamp},{self.app_secret}".encode())
        try:
            response = self.client.post(
                f"{OPEN_API_ORIGIN}/api/open/{endpoint}",
                params={"appid": self.app_key, "timestamp": timestamp, "sign": sign},
                content=body,
                headers={"Content-Type": "application/json;charset=utf-8"},
            )
            response.raise_for_status()
            envelope = response.json()
        except (httpx.HTTPError, ValueError):
            raise OpenApiError("开放平台请求未取得可确认的响应") from None
        if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
            raise OpenApiError("开放平台响应缺少有效状态码")
        if envelope["code"] != 0:
            # 不把远端原文、URL 或签名写入日志及本地任务。
            raise OpenApiRejected(f"开放平台拒绝请求（错误码 {envelope['code']}）")
        return envelope.get("data")
