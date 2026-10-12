"""应用端只交换处理指令和元数据；照片字节只在独立云运行端或显式测试替身读取。"""

import asyncio
import hashlib
import hmac
import json
import logging
import math
import re
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from fastapi import Request

from app.config import Settings
from app.services.cloud_service import CloudGate, CloudPaused
from app.services.image_processing import ImageValidationError, WatermarkUnavailable
from app.services.storage import (
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    Storage,
    StorageNotConfigured,
    StorageUnavailable,
)

MAX_REQUEST_BYTES = 16 * 1024
MAX_BUNDLE_REQUEST_BYTES = 256 * 1024
MAX_BUNDLE_CONTENT_BYTES = 128 * 1024 * 1024
MAX_BUNDLE_ARCHIVE_BYTES = MAX_BUNDLE_CONTENT_BYTES + 1024 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
BUSY_RETRY_DELAYS = (0.5, 1.0, 2.0)
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_OPERATIONS = {
    "inspect",
    "copy",
    "thumbnail",
    "recognition",
    "bundle",
    "import_remote_image",
    "discover_remote_images",
    "clean_remote_image",
}
_ERROR_CODES = {
    "not_found",
    "too_large",
    "watermark_unavailable",
    "invalid_image",
    "conflict",
    "storage_unavailable",
    "processing_failed",
    "not_configured",
    "invalid_request",
    "request_too_large",
    "unauthorized",
    "request_id_conflict",
    "in_progress",
    "busy",
    "processing_timeout",
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RemoteImage:
    sha256: str
    width: int
    height: int
    bytes: int
    content_type: str
    extension: str
    source_etag: str


@dataclass(frozen=True)
class RemoteImportedImage(RemoteImage):
    key: str


@dataclass(frozen=True)
class RemoteImageCandidate:
    url: str
    source_url: str
    caption: str = ""


@dataclass(frozen=True)
class RemoteRecognitionImage:
    key: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True)
class CloudBundleFile:
    key: str
    sha256: str
    size_bytes: int
    filename: str


@dataclass(frozen=True)
class CloudBundleArchive:
    key: str
    size_bytes: int
    sha256: str
    filename: str


class CloudImages(Protocol):
    def inspect(
        self,
        key: str,
        content_type: str,
        *,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> RemoteImage: ...

    def copy(
        self,
        source_key: str,
        target_key: str,
        source_etag: str,
        *,
        sha256: str,
        content_type: str,
        expected_bytes: int | None = None,
    ) -> None: ...

    def thumbnail(
        self,
        source_key: str,
        target_key: str,
        *,
        expected_sha256: str | None = None,
        expected_bytes: int | None = None,
    ) -> None: ...

    def recognition(
        self,
        source_key: str,
        content_type: str,
        *,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> RemoteRecognitionImage: ...

    def bundle(
        self,
        bundle_id: str,
        part_number: int,
        files: list[CloudBundleFile],
        *,
        watermark_text: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CloudBundleArchive: ...

    def import_remote_image(self, url: str, staging_key: str) -> RemoteImportedImage: ...

    def discover_remote_images(self, source_url: str) -> list[RemoteImageCandidate]: ...

    def clean_remote_image(
        self,
        source_key: str,
        target_key: str,
        regions: list[dict],
        *,
        expected_sha256: str,
        expected_bytes: int,
        content_type: str,
        protected_regions: list[dict] | None = None,
    ) -> RemoteImportedImage: ...


def object_key(value: object, prefixes: tuple[str, ...]) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 1024
        or not value.startswith(prefixes)
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in value)
    ):
        raise ImageValidationError("图片对象位置无效")
    return value


def _limits(max_bytes: int, max_pixels: int) -> None:
    if (
        type(max_bytes) is not int
        or not 1 <= max_bytes <= MAX_IMAGE_BYTES
        or type(max_pixels) is not int
        or not 1 <= max_pixels <= MAX_IMAGE_PIXELS
    ):
        raise ImageValidationError("图片处理限额无效")


def canonical_body(operation: str, arguments: dict) -> bytes:
    return json.dumps(
        {"operation": operation, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def request_signature(
    secret: str,
    timestamp: str,
    request_id: str,
    body: bytes,
    *,
    path: str = "/v1/process",
) -> str:
    digest = hashlib.sha256(body).hexdigest()
    message = f"POST\n{path}\n{timestamp}\n{request_id}\n{digest}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class HTTPCloudImages:
    """仅向运维配置的 HTTPS 云处理端发送小 JSON；不接受任意目标 URL。"""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sessions=None,
    ):
        self._settings = settings
        self._transport = transport
        self.gate = CloudGate(sessions) if sessions is not None else None

    def ensure_available(self):
        if self.gate is not None:
            self.gate.probe_if_due(self._probe)
            self.gate.check()

    def _probe(self):
        # 固定不存在的合法位置；只允许应用明确 not_found 证明 FC 和 OSS 已恢复。
        try:
            asyncio.run(
                self._request(
                    "inspect",
                    {
                        "key": "uploads/health/cloud-service-probe.png",
                        "content_type": "image/png",
                        "max_bytes": MAX_IMAGE_BYTES,
                        "max_pixels": MAX_IMAGE_PIXELS,
                    },
                    _probe=True,
                )
            )
        except ObjectNotFound:
            return
        raise StorageUnavailable("云服务探测未返回预期结果")

    def _pause(self, reason, *, probe=False):
        return (
            self.gate.pause(reason) if self.gate is not None and not probe else CloudPaused(reason)
        )

    def _configuration(self) -> tuple[str, str, float]:
        url = self._settings.cloud_images_url.rstrip("/")
        secret = self._settings.cloud_images_secret.get_secret_value()
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme == "https"
                and bool(parsed.hostname)
                and not parsed.username
                and not parsed.password
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
                and parsed.port != 0
                and not any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url)
            )
        except ValueError:
            valid = False
        if not valid or len(secret) < 32:
            raise StorageNotConfigured("云端图片处理尚未配置，请联系管理员")
        return url + "/v1/process", secret, self._settings.cloud_images_timeout_seconds

    async def _request(self, operation: str, arguments: dict, *, _probe=False) -> dict:
        if self.gate is not None and not _probe:
            self.gate.check()
        url, secret, timeout = self._configuration()
        if _probe:
            timeout = min(timeout, 15)
        path = "/v1/bundle" if operation == "bundle" else "/v1/process"
        if operation == "bundle":
            url = url.removesuffix("/v1/process") + path
            timeout = (
                arguments.get("timeout_seconds") or self._settings.cloud_bundle_timeout_seconds
            )
        body = canonical_body(operation, arguments)
        limit = MAX_BUNDLE_REQUEST_BYTES if operation == "bundle" else MAX_REQUEST_BYTES
        if len(body) > limit:
            raise ImageValidationError("图片处理请求过大")
        request_id = uuid.uuid4().hex
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(transport=self._transport) as client:
                    for attempt in range(len(BUSY_RETRY_DELAYS) + 1):
                        timestamp = str(int(time.time()))
                        headers = {
                            "Content-Type": "application/json",
                            "Accept-Encoding": "identity",
                            "X-Cloud-Timestamp": timestamp,
                            "X-Cloud-Request-Id": request_id,
                            "X-Cloud-Signature": request_signature(
                                secret, timestamp, request_id, body, path=path
                            ),
                        }
                        async with client.stream(
                            "POST",
                            url,
                            content=body,
                            headers=headers,
                            follow_redirects=False,
                            timeout=httpx.Timeout(timeout),
                        ) as response:
                            if response.headers.get("content-encoding", "identity") != "identity":
                                raise StorageUnavailable("云端图片处理返回格式无效")
                            data = bytearray()
                            async for chunk in response.aiter_raw():
                                data.extend(chunk)
                                if len(data) > MAX_RESPONSE_BYTES:
                                    raise StorageUnavailable("云端图片处理返回过大")
                            try:
                                result = json.loads(data)
                                if not isinstance(result, dict):
                                    raise ValueError
                            except (ValueError, RecursionError):
                                if response.status_code in {401, 403}:
                                    raise self._pause("authentication", probe=_probe) from None
                                if response.status_code in {429, 500, 502, 503, 504}:
                                    raise self._pause("unavailable", probe=_probe) from None
                                raise StorageUnavailable("云端图片处理返回格式无效") from None
                        if response.status_code != 200:
                            error = result.get("error")
                            logger.warning(
                                "云端图片处理失败 operation=%s status=%s error=%s attempt=%s",
                                operation
                                if isinstance(operation, str) and operation in _OPERATIONS
                                else "unknown",
                                response.status_code,
                                error
                                if isinstance(error, str) and error in _ERROR_CODES
                                else "unknown",
                                attempt + 1,
                            )
                        if response.status_code in {401, 403}:
                            code = result.get("ErrorCode", result.get("Code", result.get("code")))
                            message = result.get(
                                "ErrorMessage", result.get("Message", result.get("message"))
                            )
                            debt = (
                                response.status_code == 403
                                and code == "AccessDenied"
                                and isinstance(message, str)
                                and message.strip().rstrip(".").lower() == "current user is in debt"
                            )
                            raise self._pause("debt" if debt else "authentication", probe=_probe)
                        if result.get("error") in ("not_configured", "unauthorized"):
                            raise self._pause("authentication", probe=_probe)
                        if response.status_code in {429, 500, 502, 503, 504} and (
                            not isinstance(result.get("error"), str)
                            or result.get("error") not in _ERROR_CODES
                            or (
                                result.get("error") == "storage_unavailable"
                                and operation
                                not in {"discover_remote_images", "import_remote_image"}
                            )
                        ):
                            raise self._pause("unavailable", probe=_probe)
                        # 仅重试云端明确尚未接纳的 busy；超时或其他错误可能已执行。
                        if (
                            response.status_code == 429
                            and result.get("error") == "busy"
                            and attempt < len(BUSY_RETRY_DELAYS)
                        ):
                            await asyncio.sleep(BUSY_RETRY_DELAYS[attempt])
                            continue
                        if response.status_code == 429 and result.get("error") == "busy":
                            raise self._pause("unavailable", probe=_probe)
                        if response.status_code != 200:
                            error = result.get("error")
                            # 云端仅发送枚举码；不反射上游响应正文、URL 或异常。
                            if error == "not_found" and (not _probe or response.status_code == 404):
                                raise ObjectNotFound("上传文件尚不存在，请完成上传后再试")
                            if error == "too_large":
                                raise ObjectTooLarge("图片文件超过允许大小")
                            if error == "watermark_unavailable":
                                raise WatermarkUnavailable("水印字体尚未正确配置，请选择原图下载")
                            if error == "invalid_image":
                                raise ImageValidationError("图片格式、尺寸或内容不符合要求")
                            if error == "conflict":
                                raise ObjectConflict("图片对象已变化，请重新上传")
                            raise StorageUnavailable("云端图片处理暂时不可用，请稍后重试")
                        return result
        except (httpx.HTTPError, TimeoutError, OSError):
            raise self._pause("unavailable", probe=_probe) from None

    def _call(self, operation: str, arguments: dict) -> dict:
        # API 在线程池调用本同步协议；用独立事件循环保证 HTTP 整体超时而非单次读取超时。
        return asyncio.run(self._request(operation, arguments))

    def inspect(
        self,
        key: str,
        content_type: str,
        *,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> RemoteImage:
        object_key(key, ("uploads/", "img/"))
        _limits(max_bytes, max_pixels)
        result = self._call(
            "inspect",
            {
                "key": key,
                "content_type": content_type,
                "max_bytes": max_bytes,
                "max_pixels": max_pixels,
            },
        )
        try:
            image = RemoteImage(**result)
            if (
                not isinstance(image.sha256, str)
                or not _HASH.fullmatch(image.sha256)
                or type(image.width) is not int
                or type(image.height) is not int
                or min(image.width, image.height) < 1
                or image.width * image.height > max_pixels
                or type(image.bytes) is not int
                or not 1 <= image.bytes <= max_bytes
                or (image.content_type, image.extension)
                not in {
                    ("image/jpeg", "jpg"),
                    ("image/png", "png"),
                    ("image/webp", "webp"),
                }
                or image.content_type != content_type
                or not isinstance(image.source_etag, str)
                or not 1 <= len(image.source_etag) <= 256
                or any(ord(c) < 32 or ord(c) == 127 for c in image.source_etag)
            ):
                raise ValueError
            return image
        except (TypeError, ValueError):
            raise StorageUnavailable("云端图片校验结果无效") from None

    def copy(
        self,
        source_key: str,
        target_key: str,
        source_etag: str,
        *,
        sha256: str,
        content_type: str,
        expected_bytes: int | None = None,
    ) -> None:
        result = self._call(
            "copy",
            {
                "source_key": source_key,
                "target_key": target_key,
                "source_etag": source_etag,
                "sha256": sha256,
                "content_type": content_type,
                "expected_bytes": expected_bytes,
            },
        )
        if result != {"ok": True}:
            raise StorageUnavailable("云端图片复制结果无效")

    def thumbnail(
        self,
        source_key: str,
        target_key: str,
        *,
        expected_sha256: str | None = None,
        expected_bytes: int | None = None,
    ) -> None:
        result = self._call(
            "thumbnail",
            {
                "source_key": source_key,
                "target_key": target_key,
                "expected_sha256": expected_sha256,
                "expected_bytes": expected_bytes,
            },
        )
        if result != {"ok": True}:
            raise StorageUnavailable("云端缩略图处理结果无效")

    def recognition(
        self,
        source_key: str,
        content_type: str,
        *,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> RemoteRecognitionImage:
        _limits(max_bytes, max_pixels)
        result = self._call(
            "recognition",
            {
                "source_key": source_key,
                "content_type": content_type,
                "max_bytes": max_bytes,
                "max_pixels": max_pixels,
            },
        )
        try:
            image = RemoteRecognitionImage(**result)
            object_key(image.key, ("vision/",))
            if (
                image.content_type != "image/jpeg"
                or type(image.size_bytes) is not int
                or not 1 <= image.size_bytes <= 4 * 1024 * 1024
            ):
                raise ValueError
            return image
        except (TypeError, ValueError):
            raise StorageUnavailable("云端识别副本结果无效") from None

    def bundle(
        self,
        bundle_id: str,
        part_number: int,
        files: list[CloudBundleFile],
        *,
        watermark_text: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CloudBundleArchive:
        if timeout_seconds is not None and (
            type(timeout_seconds) not in {int, float}
            or not math.isfinite(timeout_seconds)
            or not 1 <= timeout_seconds <= self._settings.cloud_bundle_timeout_seconds
        ):
            raise ImageValidationError("下载包执行时间限制无效")
        result = self._call(
            "bundle",
            {
                "timeout_seconds": timeout_seconds,
                "bundle_id": bundle_id,
                "part_number": part_number,
                "files": [asdict(item) for item in files],
                "watermark_text": watermark_text,
            },
        )
        try:
            archive = CloudBundleArchive(**result)
            expected_key = f"bundle/{uuid.UUID(bundle_id)}/part-{part_number}.zip"
            if (
                archive.key != expected_key
                or type(archive.size_bytes) is not int
                or not 1 <= archive.size_bytes <= MAX_BUNDLE_ARCHIVE_BYTES
                or not isinstance(archive.sha256, str)
                or not _HASH.fullmatch(archive.sha256)
                or not isinstance(archive.filename, str)
                or not archive.filename.endswith(".zip")
                or len(archive.filename) > 256
                or any(ord(c) < 32 or c in "/\\" for c in archive.filename)
            ):
                raise ValueError
            return archive
        except (TypeError, ValueError, AttributeError):
            raise StorageUnavailable("云端打包结果无效") from None

    def _imported(self, result: dict, expected_key: str) -> RemoteImportedImage:
        try:
            image = RemoteImportedImage(**result)
            object_key(image.key, ("uploads/ai/",))
            if (
                image.key != expected_key
                or not isinstance(image.sha256, str)
                or not _HASH.fullmatch(image.sha256)
                or type(image.width) is not int
                or type(image.height) is not int
                or min(image.width, image.height) < 1
                or image.width * image.height > MAX_IMAGE_PIXELS
                or type(image.bytes) is not int
                or not 1 <= image.bytes <= MAX_IMAGE_BYTES
                or (image.content_type, image.extension)
                not in {
                    ("image/jpeg", "jpg"),
                    ("image/png", "png"),
                    ("image/webp", "webp"),
                }
                or not isinstance(image.source_etag, str)
                or not 1 <= len(image.source_etag) <= 256
                or any(ord(c) < 32 or ord(c) == 127 for c in image.source_etag)
            ):
                raise ValueError
            return image
        except (TypeError, ValueError):
            raise StorageUnavailable("云端抓图或修补结果无效") from None

    def import_remote_image(self, url: str, staging_key: str) -> RemoteImportedImage:
        result = self._call("import_remote_image", {"url": url, "staging_key": staging_key})
        return self._imported(result, staging_key)

    def discover_remote_images(self, source_url: str) -> list[RemoteImageCandidate]:
        result = self._call("discover_remote_images", {"source_url": source_url})
        try:
            if set(result) != {"candidates"} or not isinstance(result["candidates"], list):
                raise ValueError
            if len(result["candidates"]) > 20:
                raise ValueError
            candidates = [RemoteImageCandidate(**raw) for raw in result["candidates"]]
            for item in candidates:
                for url in (item.url, item.source_url):
                    parsed = urlsplit(url)
                    if (
                        not isinstance(url, str)
                        or len(url) > 4096
                        or parsed.scheme != "https"
                        or not parsed.hostname
                        or parsed.username
                        or parsed.password
                        or parsed.port not in {None, 443}
                        or any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url)
                    ):
                        raise ValueError
                if not isinstance(item.caption, str) or len(item.caption) > 500:
                    raise ValueError
            return candidates
        except (TypeError, ValueError, AttributeError):
            raise StorageUnavailable("云端网页候选结果无效") from None

    def clean_remote_image(
        self,
        source_key: str,
        target_key: str,
        regions: list[dict],
        *,
        expected_sha256: str,
        expected_bytes: int,
        content_type: str,
        protected_regions: list[dict] | None = None,
    ) -> RemoteImportedImage:
        result = self._call(
            "clean_remote_image",
            {
                "source_key": source_key,
                "target_key": target_key,
                "regions": regions,
                "expected_sha256": expected_sha256,
                "expected_bytes": expected_bytes,
                "content_type": content_type,
                "protected_regions": protected_regions,
            },
        )
        return self._imported(result, target_key)


def create_cloud_images(
    settings: Settings, storage: Storage | None = None, *, sessions=None
) -> CloudImages:
    # storage 参数便于工厂注入，绝不据其类型自动启用本地执行。
    return HTTPCloudImages(settings, sessions=sessions)


def get_cloud_images(request: Request) -> CloudImages:
    return request.app.state.cloud_images


class FakeCloudImages:
    """显式测试替身；延迟导入，应用生产路径不加载图像解码运行端。"""

    def __init__(self, storage: Storage, settings: Settings | None = None, *, fetcher=None):
        from app.cloud_worker import LocalCloudImages

        self._runtime = LocalCloudImages(storage, settings=settings, fetcher=fetcher)

    def inspect(self, *args, **kwargs) -> RemoteImage:
        return self._runtime.inspect(*args, **kwargs)

    def copy(self, *args, **kwargs) -> None:
        return self._runtime.copy(*args, **kwargs)

    def thumbnail(self, *args, **kwargs) -> None:
        return self._runtime.thumbnail(*args, **kwargs)

    def recognition(self, *args, **kwargs) -> RemoteRecognitionImage:
        return self._runtime.recognition(*args, **kwargs)

    def bundle(self, *args, **kwargs) -> CloudBundleArchive:
        return self._runtime.bundle(*args, **kwargs)

    def import_remote_image(self, *args, **kwargs) -> RemoteImportedImage:
        return self._runtime.import_remote_image(*args, **kwargs)

    def discover_remote_images(self, *args, **kwargs) -> list[RemoteImageCandidate]:
        return self._runtime.discover_remote_images(*args, **kwargs)

    def clean_remote_image(self, *args, **kwargs) -> RemoteImportedImage:
        return self._runtime.clean_remote_image(*args, **kwargs)

    def dispatch(self, operation: str, arguments: dict) -> dict:
        return self._runtime.dispatch(operation, arguments)
