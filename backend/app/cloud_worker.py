"""独立部署到同地域函数计算的图片运行端；禁止挂到业务应用路由。"""

import asyncio
import hashlib
import hmac
import json
import re
import time
from dataclasses import asdict, dataclass
from threading import BoundedSemaphore, Lock

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.services.cloud_images import (
    MAX_BUNDLE_REQUEST_BYTES,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_REQUEST_BYTES,
    CloudBundleArchive,
    CloudBundleFile,
    RemoteImage,
    RemoteImageCandidate,
    RemoteImportedImage,
    RemoteRecognitionImage,
    _limits,
    object_key,
    request_signature,
)
from app.services.image_processing import (
    ImageValidationError,
    WatermarkUnavailable,
    generate_thumbnail,
    inspect_image,
    prepare_vision_image,
)
from app.services.storage import (
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    Storage,
    StorageError,
    create_storage,
)


class LocalCloudImages:
    """只有独立云进程使用的执行器。所有正式对象保持不可变，派生操作可重复执行。"""

    def __init__(self, storage: Storage, settings: Settings | None = None, *, fetcher=None):
        self.storage = storage
        self.settings = settings or Settings()
        self.fetcher = fetcher

    def _read(self, key: str, max_bytes: int) -> tuple[bytes, str]:
        metadata = self.storage.head(key)
        if metadata.size_bytes > max_bytes:
            raise ObjectTooLarge("图片文件超过允许大小")
        data = self.storage.read_limited(key, max_bytes, source_etag=metadata.etag)
        return data, metadata.etag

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
        data, etag = self._read(key, max_bytes)
        info = inspect_image(data, content_type, max_bytes=max_bytes, max_pixels=max_pixels)
        return RemoteImage(**asdict(info), source_etag=etag)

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
        object_key(source_key, ("uploads/", "img/"))
        object_key(target_key, ("img/",))
        if (
            not isinstance(sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", sha256)
            or not isinstance(source_etag, str)
            or not 1 <= len(source_etag) <= 256
            or any(ord(c) < 32 or ord(c) == 127 for c in source_etag)
            or content_type not in {"image/jpeg", "image/png", "image/webp"}
            or (
                expected_bytes is not None
                and (type(expected_bytes) is not int or not 1 <= expected_bytes <= MAX_IMAGE_BYTES)
            )
        ):
            raise ImageValidationError("图片复制参数无效")
        # 先查目标使已完成的复制即使临时对象已清理，重试也可完成登记。
        try:
            existing = self.storage.head(target_key)
        except ObjectNotFound:
            existing = None
        if existing is None:
            try:
                self.storage.copy_if_absent(
                    source_key,
                    target_key,
                    source_etag,
                    content_type=content_type,
                    sha256=sha256,
                )
            except (ObjectNotFound, ObjectConflict) as copy_error:
                # 同票据的另一请求可能已经归档并清掉临时对象；必须重查正式目标。
                # 目标不存在时保留原错误，不把真实的源丢失/变化当成成功。
                try:
                    existing = self.storage.head(target_key)
                except ObjectNotFound:
                    raise copy_error from None
            else:
                existing = self.storage.head(target_key)
        if (
            existing.sha256 != sha256
            or existing.content_type != content_type
            or (expected_bytes is not None and existing.size_bytes != expected_bytes)
        ):
            raise ObjectConflict("正式图片已存在且内容不一致")

    def _put_derived(self, key: str, data: bytes, content_type: str) -> None:
        self.storage.put_if_absent(key, data, content_type)
        actual = self.storage.head(key)
        if (
            actual.sha256 != hashlib.sha256(data).hexdigest()
            or actual.size_bytes != len(data)
            or actual.content_type != content_type
        ):
            raise ObjectConflict("派生图片已存在且内容不一致")

    def thumbnail(
        self,
        source_key: str,
        target_key: str,
        *,
        expected_sha256: str | None = None,
        expected_bytes: int | None = None,
    ) -> None:
        object_key(source_key, ("img/",))
        object_key(target_key, ("thumb/",))
        data, _ = self._read(source_key, MAX_IMAGE_BYTES)
        if (
            expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256
        ) or (expected_bytes is not None and len(data) != expected_bytes):
            raise ObjectConflict("正式图片与登记摘要不一致")
        self._put_derived(target_key, generate_thumbnail(data), "image/webp")

    def recognition(
        self,
        source_key: str,
        content_type: str,
        *,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> RemoteRecognitionImage:
        object_key(source_key, ("uploads/", "img/"))
        _limits(max_bytes, max_pixels)
        data, _ = self._read(source_key, max_bytes)
        info = inspect_image(data, content_type, max_bytes=max_bytes, max_pixels=max_pixels)
        jpeg = prepare_vision_image(data, content_type)
        # v2：识别副本长边从 2560 降到 1600（2026-10-16 提速）；put_if_absent
        # 会复用旧对象，编码参数变化必须换前缀，FC 代码包需随本文件重新发布。
        key = f"vision/v2/{info.sha256}.jpg"
        self._put_derived(key, jpeg, "image/jpeg")
        return RemoteRecognitionImage(key=key, content_type="image/jpeg", size_bytes=len(jpeg))

    def bundle(
        self,
        bundle_id: str,
        part_number: int,
        files: list[CloudBundleFile] | list[dict],
        *,
        watermark_text: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CloudBundleArchive:
        from app.services.cloud_bundles import create_bundle

        return create_bundle(
            self.storage,
            self.settings,
            bundle_id,
            part_number,
            files,
            watermark_text=watermark_text,
            timeout_seconds=timeout_seconds,
        )

    def import_remote_image(self, url: str, staging_key: str) -> RemoteImportedImage:
        from app.services.cloud_import import import_remote_image

        return import_remote_image(self.storage, url, staging_key, fetcher=self.fetcher)

    def discover_remote_images(self, source_url: str) -> list[RemoteImageCandidate]:
        from app.services.cloud_import import discover_remote_images

        return discover_remote_images(source_url, fetcher=self.fetcher)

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
        from app.services.cloud_clean import clean_remote_image

        return clean_remote_image(
            self.storage,
            source_key,
            target_key,
            regions,
            expected_sha256=expected_sha256,
            expected_bytes=expected_bytes,
            content_type=content_type,
            protected_regions=protected_regions,
        )

    def dispatch(self, operation: str, arguments: dict) -> dict:
        if operation not in {
            "inspect",
            "copy",
            "thumbnail",
            "recognition",
            "bundle",
            "import_remote_image",
            "discover_remote_images",
            "clean_remote_image",
        }:
            raise ImageValidationError("图片处理操作无效")
        try:
            result = getattr(self, operation)(**arguments)
        except TypeError:
            raise ImageValidationError("图片处理参数无效") from None
        if operation == "discover_remote_images":
            return {"candidates": [asdict(item) for item in result]}
        return {"ok": True} if result is None else asdict(result)


@dataclass
class _Result:
    fingerprint: str
    expires_at: float
    response: tuple[int, dict] | None = None


def create_cloud_app(
    settings: Settings | None = None,
    *,
    storage: Storage | None = None,
    runtime: LocalCloudImages | None = None,
) -> FastAPI:
    """自定义运行时入口，提供硬请求上限、短期验签、并发限额与进程内重复请求合并。"""
    settings = settings or Settings()
    runtime = runtime or LocalCloudImages(storage or create_storage(settings), settings=settings)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    slots = BoundedSemaphore(2)
    cache_lock = Lock()
    results: dict[str, _Result] = {}
    running: set[asyncio.Task] = set()
    app.state.cloud_runtime = runtime
    app.state.operation_timeout_seconds = 55

    def execute(request_id: str, operation: str, arguments: dict) -> tuple[int, dict]:
        try:
            try:
                result = (200, runtime.dispatch(operation, arguments))
            except ObjectNotFound:
                result = (404, {"error": "not_found"})
            except ObjectTooLarge:
                result = (413, {"error": "too_large"})
            except WatermarkUnavailable:
                result = (422, {"error": "watermark_unavailable"})
            except ImageValidationError:
                result = (422, {"error": "invalid_image"})
            except ObjectConflict:
                result = (409, {"error": "conflict"})
            except StorageError:
                result = (503, {"error": "storage_unavailable"})
            except Exception:
                # 不回显 SDK 异常（可能含签名 URL）；生产应以 request_id 统计错误码。
                result = (500, {"error": "processing_failed"})
            with cache_lock:
                results[request_id].response = result
                results[request_id].expires_at = time.monotonic() + 300
            return result
        finally:
            slots.release()

    @app.post("/v1/process")
    @app.post("/v1/bundle")
    async def process(request: Request):
        secret = settings.cloud_images_secret.get_secret_value()
        if len(secret) < 32:
            return JSONResponse({"error": "not_configured"}, status_code=503)
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
            return JSONResponse({"error": "invalid_request"}, status_code=415)
        if request.headers.get("content-encoding", "identity") != "identity":
            return JSONResponse({"error": "invalid_request"}, status_code=415)
        path = request.url.path
        is_bundle = path == "/v1/bundle"
        body_limit = MAX_BUNDLE_REQUEST_BYTES if is_bundle else MAX_REQUEST_BYTES
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > body_limit:
                return JSONResponse({"error": "request_too_large"}, status_code=413)
        timestamp = request.headers.get("x-cloud-timestamp", "")
        request_id = request.headers.get("x-cloud-request-id", "")
        signature = request.headers.get("x-cloud-signature", "")
        valid = (
            bool(re.fullmatch(r"[0-9]{10,11}", timestamp))
            and abs(time.time() - int(timestamp)) <= 60
            and bool(re.fullmatch(r"[0-9a-f]{32}", request_id))
            and bool(re.fullmatch(r"[0-9a-f]{64}", signature))
        )
        if not valid or not hmac.compare_digest(
            signature, request_signature(secret, timestamp, request_id, bytes(body), path=path)
        ):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            payload = json.loads(body)
            if (
                not isinstance(payload, dict)
                or set(payload) != {"operation", "arguments"}
                or payload["operation"]
                not in (
                    {"bundle"}
                    if is_bundle
                    else {
                        "inspect",
                        "copy",
                        "thumbnail",
                        "recognition",
                        "import_remote_image",
                        "discover_remote_images",
                        "clean_remote_image",
                    }
                )
                or not isinstance(payload["arguments"], dict)
            ):
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        operation_timeout = app.state.operation_timeout_seconds
        if is_bundle:
            requested_timeout = payload["arguments"].get("timeout_seconds")
            configured_timeout = settings.cloud_bundle_timeout_seconds
            if requested_timeout is not None and (
                type(requested_timeout) not in {int, float}
                or not 1 <= requested_timeout <= configured_timeout
            ):
                return JSONResponse({"error": "invalid_request"}, status_code=422)
            budget = requested_timeout if requested_timeout is not None else configured_timeout
            operation_timeout = budget - min(5, budget * 0.02)
        fingerprint = hashlib.sha256(body).hexdigest()
        with cache_lock:
            now = time.monotonic()
            for key in list(results):
                if results[key].response is not None and results[key].expires_at <= now:
                    del results[key]
            previous = results.get(request_id)
            if previous:
                if previous.fingerprint != fingerprint:
                    return JSONResponse({"error": "request_id_conflict"}, status_code=409)
                if previous.response is None:
                    return JSONResponse({"error": "in_progress"}, status_code=409)
                status, value = previous.response
                return JSONResponse(value, status_code=status)
            # 只淘汰已完成结果；处理本身幂等，不因短时上传量把缓存变成吞吐上限。
            while len(results) >= 1024:
                oldest = next((key for key, value in results.items() if value.response), None)
                if oldest is None:
                    return JSONResponse({"error": "busy"}, status_code=429)
                del results[oldest]
            if not slots.acquire(blocking=False):
                return JSONResponse({"error": "busy"}, status_code=429)
            results[request_id] = _Result(fingerprint=fingerprint, expires_at=now + 300)
        task = asyncio.create_task(
            asyncio.to_thread(
                execute,
                request_id,
                payload["operation"],
                payload["arguments"],
            )
        )
        # HTTP 取消/超时不会终止 Pillow 线程。保留任务引用，执行结束才释放并发槽。
        running.add(task)
        task.add_done_callback(running.discard)
        try:
            status, value = await asyncio.wait_for(
                asyncio.shield(task),
                timeout=operation_timeout,
            )
            return JSONResponse(value, status_code=status)
        except TimeoutError:
            return JSONResponse({"error": "processing_timeout"}, status_code=504)

    return app


app = create_cloud_app()
