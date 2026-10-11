"""OSS 存储与离线替身；浏览器只得到临时上传目录的受限签名。"""

import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import BinaryIO, Protocol
from urllib.parse import quote, urlencode, urlsplit

import requests

from app.config import Settings


class StorageError(Exception):
    """只携带可公开的错误，不把凭据或签名 URL 带给客户端。"""


class StorageNotConfigured(StorageError):
    pass


class StorageUnavailable(StorageError):
    pass


class ObjectNotFound(StorageError):
    pass


class ObjectTooLarge(StorageError):
    pass


class ObjectConflict(StorageError):
    pass


@dataclass(frozen=True)
class MultipartPart:
    part_number: int
    etag: str
    size_bytes: int


@dataclass(frozen=True)
class PartSignature:
    url: str
    headers: dict[str, str]
    expires_at: datetime


@dataclass(frozen=True)
class UploadForm:
    method: str
    url: str
    fields: dict[str, str]
    headers: dict[str, str]
    expires_at: datetime


@dataclass(frozen=True)
class ObjectMetadata:
    etag: str
    size_bytes: int
    content_type: str
    # 这是对象元数据，不代表上传者声明的哈希可信；正式对象仅由云端校验后写入。
    sha256: str | None
    request_fingerprint: str | None = None


class Storage(Protocol):
    def start_multipart(self, key: str, content_type: str, fingerprint: str) -> str: ...

    def sign_part(
        self, key: str, upload_id: str, number: int, size: int, expires_at: datetime
    ) -> PartSignature: ...

    def list_parts(self, key: str, upload_id: str) -> list[MultipartPart]: ...

    def complete_multipart(self, key: str, upload_id: str, parts: list[MultipartPart]) -> None: ...

    def abort_multipart(self, key: str, upload_id: str | None) -> None: ...

    def sign_upload(
        self, key: str, expected_size: int, content_type: str, expires_at: datetime
    ) -> UploadForm: ...

    def read_limited(
        self,
        key: str,
        max_bytes: int,
        *,
        source_etag: str | None = None,
        check: Callable[[], None] | None = None,
    ) -> bytes: ...

    def put_if_absent(self, key: str, data: bytes, content_type: str) -> bool: ...

    def put_file_if_absent(
        self,
        key: str,
        file: BinaryIO,
        content_type: str,
        *,
        request_fingerprint: str | None = None,
    ) -> bool: ...

    def head(self, key: str) -> ObjectMetadata: ...

    def copy_if_absent(
        self, source_key: str, target_key: str, source_etag: str, content_type: str, sha256: str
    ) -> bool: ...

    def signed_get(
        self, key: str, expires_in: int = 3600, *, download_filename: str | None = None
    ) -> str: ...

    def delete_staging(self, key: str) -> None: ...


def file_digest(file: BinaryIO) -> tuple[int, str]:
    """分块计算完整可定位文件，保留调用者偏移，不关闭文件。"""
    position = file.tell()
    try:
        file.seek(0)
        digest, size = hashlib.sha256(), 0
        while chunk := file.read(65536):
            digest.update(chunk)
            size += len(chunk)
        return size, digest.hexdigest()
    finally:
        file.seek(position)


def _staging_key(key: str) -> None:
    if not key.startswith("uploads/") or ".." in key.split("/"):
        raise StorageError("上传凭证只能访问临时上传目录")


def _policy(
    key: str,
    expected_size: int,
    content_type: str,
    expires_at: datetime,
    signed_fields: dict[str, str],
) -> str:
    _staging_key(key)
    if expected_size <= 0 or content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise StorageError("上传大小或图片类型无效")
    if expires_at.tzinfo is None or expires_at <= datetime.now(UTC):
        raise StorageError("上传凭证已过期")
    policy = {
        "expiration": expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "conditions": [
            {"key": key},
            {"Content-Type": content_type},
            ["content-length-range", 1, expected_size],
            {"success_action_status": "204"},
            {"x-oss-forbid-overwrite": "true"},
            *({name: value} for name, value in signed_fields.items()),
        ],
    }
    return base64.b64encode(json.dumps(policy, separators=(",", ":")).encode()).decode()


def _signature(policy: str, secret: str, date: str, region: str) -> str:
    # OSS POST V4：密钥派生含日期、地域和服务；只返回签名，不返回 AK Secret。
    # https://help.aliyun.com/zh/oss/developer-reference/signature-version-4-recommend
    signing_key = f"aliyun_v4{secret}".encode()
    for value in (date, region, "oss", "aliyun_v4_request"):
        signing_key = hmac.new(signing_key, value.encode(), hashlib.sha256).digest()
    return hmac.new(signing_key, policy.encode(), hashlib.sha256).hexdigest()


def _upload_form(
    url: str,
    key: str,
    expected_size: int,
    content_type: str,
    expires_at: datetime,
    access_key_id: str,
    access_key_secret: str,
    bucket: str,
    region: str,
) -> UploadForm:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    date = timestamp[:8]
    signed_fields = {
        "bucket": bucket,
        "x-oss-signature-version": "OSS4-HMAC-SHA256",
        "x-oss-credential": f"{access_key_id}/{date}/{region}/oss/aliyun_v4_request",
        "x-oss-date": timestamp,
    }
    policy = _policy(key, expected_size, content_type, expires_at, signed_fields)
    return UploadForm(
        method="POST",
        url=url,
        fields={
            "key": key,
            "Content-Type": content_type,
            "policy": policy,
            **{name: value for name, value in signed_fields.items() if name != "bucket"},
            "x-oss-signature": _signature(policy, access_key_secret, date, region),
            "success_action_status": "204",
            "x-oss-forbid-overwrite": "true",
        },
        headers={},
        expires_at=expires_at,
    )


def _copy_arguments(source_key: str, target_key: str, source_etag: str, sha256: str) -> None:
    if source_key == target_key:
        raise ObjectConflict("不能通过复制修改源图片")
    if (
        not source_etag
        or len(source_etag) > 256
        or any(ord(char) < 32 or ord(char) > 126 for char in source_etag)
        or not re.fullmatch(r"[0-9a-f]{64}", sha256)
    ):
        raise StorageError("图片校验信息无效")


def _download_disposition(filename: str) -> str:
    # 两种文件名同时提供；去掉路径与控制字符，避免响应头注入。
    name = "".join(char for char in filename if ord(char) >= 32 and ord(char) != 127)
    name = name.replace("\\", "_").replace("/", "_").strip()[:240] or "download"
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


class OSSStorage:
    """通过官方 oss2 SDK 访问 OSS；实例化不联网，使用时才检查配置。"""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._bucket = None

    def _configured(self) -> None:
        settings = self._settings
        if not all(
            (
                settings.oss_endpoint,
                settings.oss_bucket,
                settings.oss_region,
                settings.oss_access_key_id.get_secret_value(),
                settings.oss_access_key_secret.get_secret_value(),
            )
        ):
            raise StorageNotConfigured("图片存储尚未配置，请联系管理员配置 OSS")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", settings.oss_region):
            raise StorageNotConfigured("OSS Region 必须是有效地域标识")
        endpoint = urlsplit(settings.oss_endpoint)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username
            or endpoint.password
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
        ):
            raise StorageNotConfigured("OSS Endpoint 必须是完整的 HTTPS 服务地址")

    def _client(self):
        self._configured()
        if self._bucket is None:
            import oss2

            auth = oss2.AuthV4(
                self._settings.oss_access_key_id.get_secret_value(),
                self._settings.oss_access_key_secret.get_secret_value(),
            )
            self._bucket = oss2.Bucket(
                auth,
                self._settings.oss_endpoint,
                self._settings.oss_bucket,
                connect_timeout=10,
                region=self._settings.oss_region,
            )
        return self._bucket

    def sign_upload(
        self, key: str, expected_size: int, content_type: str, expires_at: datetime
    ) -> UploadForm:
        self._configured()
        endpoint = urlsplit(self._settings.oss_endpoint)
        return _upload_form(
            f"https://{self._settings.oss_bucket}.{endpoint.netloc}",
            key,
            expected_size,
            content_type,
            expires_at,
            self._settings.oss_access_key_id.get_secret_value(),
            self._settings.oss_access_key_secret.get_secret_value(),
            self._settings.oss_bucket,
            self._settings.oss_region,
        )

    def start_multipart(self, key: str, content_type: str, fingerprint: str) -> str:
        _staging_key(key)
        import oss2

        client = self._client()
        try:
            # 随机 key 只属于当前会话；初始化响应丢失时恢复同一个 OSS uploadId。
            for pending in oss2.MultipartUploadIterator(client, prefix=key):
                if pending.key == key:
                    return pending.upload_id
            return client.init_multipart_upload(
                key,
                headers={
                    "Content-Type": content_type,
                    "x-oss-meta-request-fingerprint": fingerprint,
                },
            ).upload_id
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法初始化分片上传，请使用同一请求重试") from None

    def sign_part(self, key, upload_id, number, size, expires_at):
        _staging_key(key)
        seconds = int((expires_at - datetime.now(UTC)).total_seconds())
        if seconds <= 0 or not 1 <= number <= 20 or not 0 < size <= 1024 * 1024:
            raise StorageError("分片参数或有效期无效")
        import oss2

        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size)}
        try:
            url = self._client().sign_url(
                "PUT",
                key,
                seconds,
                headers=headers,
                params={"uploadId": upload_id, "partNumber": str(number)},
                additional_headers={"content-length"},
            )
            # 浏览器禁止脚本设置 Content-Length，但发送 Blob 时自动带精确长度。
            return PartSignature(url, {"Content-Type": headers["Content-Type"]}, expires_at)
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法签发分片上传链接") from None

    def list_parts(self, key, upload_id):
        _staging_key(key)
        import oss2

        try:
            result = self._client().list_parts(key, upload_id, max_parts=21)
            if result.is_truncated or len(result.parts) > 20:
                raise ObjectConflict("分片数量超出允许范围")
            return [
                MultipartPart(item.part_number, item.etag.strip('"'), item.size)
                for item in result.parts
            ]
        except oss2.exceptions.NoSuchUpload:
            raise ObjectNotFound("分片上传会话已不存在") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法读取已上传分片") from None

    def complete_multipart(self, key, upload_id, parts):
        _staging_key(key)
        import oss2

        try:
            self._client().complete_multipart_upload(
                key,
                upload_id,
                [
                    oss2.models.PartInfo(part.part_number, part.etag, size=part.size_bytes)
                    for part in parts
                ],
                headers={"x-oss-forbid-overwrite": "true"},
            )
        except oss2.exceptions.NoSuchUpload:
            raise ObjectNotFound("分片上传会话已完成或不存在") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("合并结果暂未确认，请查询上传状态后重试") from None

    def abort_multipart(self, key, upload_id):
        _staging_key(key)
        import oss2

        client = self._client()
        try:
            # 也覆盖初始化响应丢失、数据库尚未记录 uploadId 的孤立分片。
            identifiers = {upload_id} if upload_id else set()
            identifiers.update(
                item.upload_id
                for item in oss2.MultipartUploadIterator(client, prefix=key)
                if item.key == key
            )
            for identifier in identifiers:
                try:
                    client.abort_multipart_upload(key, identifier)
                except oss2.exceptions.NoSuchUpload:
                    pass
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法取消分片上传，请重试") from None

    def read_limited(
        self,
        key: str,
        max_bytes: int,
        *,
        source_etag: str | None = None,
        check: Callable[[], None] | None = None,
    ) -> bytes:
        client = self._client()
        import oss2

        result = None
        try:
            if check is not None:
                check()
            result = (
                client.get_object(key, headers={"If-Match": source_etag})
                if source_etag is not None
                else client.get_object(key)
            )
            if result.content_length is not None and result.content_length > max_bytes:
                raise ObjectTooLarge("图片文件超过允许大小")
            parts = []
            total = 0
            while True:
                if check is not None:
                    check()
                chunk = result.read(min(65536, max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ObjectTooLarge("图片文件超过允许大小")
                parts.append(chunk)
            return b"".join(parts)
        except oss2.exceptions.NotFound:
            raise ObjectNotFound("上传文件尚不存在，请完成上传后再试") from None
        except oss2.exceptions.ServerError as error:
            if error.status == 412:
                raise ObjectConflict("源图片已变化，请重新上传") from None
            raise StorageUnavailable("暂时无法读取图片存储，请稍后重试") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法读取图片存储，请稍后重试") from None
        finally:
            if result is not None:
                try:
                    result.close()
                except (oss2.exceptions.OssError, requests.RequestException, OSError):
                    pass

    def put_if_absent(self, key: str, data: bytes, content_type: str) -> bool:
        """未启用版本控制的 OSS bucket 保证禁止覆盖；正式 key 由内容哈希生成。"""
        client = self._client()
        import oss2

        try:
            client.put_object(
                key,
                data,
                headers={
                    "Content-Type": content_type,
                    "x-oss-forbid-overwrite": "true",
                    "x-oss-meta-sha256": hashlib.sha256(data).hexdigest(),
                },
            )
            return True
        except oss2.exceptions.ServerError as error:
            if error.status == 409 and error.code == "FileAlreadyExists":
                return False
            raise StorageUnavailable("暂时无法保存图片，请稍后重试") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法保存图片，请稍后重试") from None

    def put_file_if_absent(
        self,
        key: str,
        file: BinaryIO,
        content_type: str,
        *,
        request_fingerprint: str | None = None,
    ) -> bool:
        """只供云运行端上传临时文件；SDK流式读取，ZIP不整体进入内存。"""
        if request_fingerprint is not None and not re.fullmatch(
            r"[0-9a-f]{64}", request_fingerprint
        ):
            raise StorageError("下载包请求指纹无效")
        client = self._client()
        import oss2

        position = file.tell()
        try:
            size, digest = file_digest(file)
            headers = {
                "Content-Type": content_type,
                "Content-Length": str(size),
                "x-oss-forbid-overwrite": "true",
                "x-oss-meta-sha256": digest,
            }
            if request_fingerprint is not None:
                headers["x-oss-meta-request-fingerprint"] = request_fingerprint
            file.seek(0)
            client.put_object(key, file, headers=headers)
            return True
        except oss2.exceptions.ServerError as error:
            if error.status == 409 and error.code == "FileAlreadyExists":
                return False
            raise StorageUnavailable("暂时无法保存下载包，请稍后重试") from None
        except (oss2.exceptions.OssError, requests.RequestException, OSError):
            raise StorageUnavailable("暂时无法保存下载包，请稍后重试") from None
        finally:
            file.seek(position)

    def head(self, key: str) -> ObjectMetadata:
        """只读取 OSS 响应头，应用服务器不接收图片字节。"""
        client = self._client()
        import oss2

        try:
            result = client.head_object(key)
            if not result.etag or result.content_length is None or result.content_length < 0:
                raise StorageUnavailable("图片存储返回了无效的文件信息")
            digest = result.headers.get("x-oss-meta-sha256")
            return ObjectMetadata(
                etag=result.etag,
                size_bytes=result.content_length,
                content_type=result.content_type or "application/octet-stream",
                sha256=digest if digest and re.fullmatch(r"[0-9a-f]{64}", digest) else None,
                request_fingerprint=result.headers.get("x-oss-meta-request-fingerprint"),
            )
        except oss2.exceptions.NotFound:
            raise ObjectNotFound("上传文件尚不存在，请完成上传后再试") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法读取图片信息，请稍后重试") from None

    def copy_if_absent(
        self, source_key: str, target_key: str, source_etag: str, content_type: str, sha256: str
    ) -> bool:
        """OSS 内部复制；源 ETag 固定，目标禁止覆盖并仅写入云校验结果。

        Bucket 必须从未启用版本控制；已开启或暂停版本控制会使禁止覆盖失效。
        返回 False 时调用者须 HEAD 目标核验，不能把对象已存在视为处理成功。
        """
        _copy_arguments(source_key, target_key, source_etag, sha256)
        client = self._client()
        import oss2

        try:
            client.copy_object(
                self._settings.oss_bucket,
                source_key,
                target_key,
                headers={
                    "x-oss-copy-source-if-match": source_etag,
                    "x-oss-forbid-overwrite": "true",
                    "x-oss-metadata-directive": "REPLACE",
                    "Content-Type": content_type,
                    "x-oss-meta-sha256": sha256,
                },
            )
            return True
        except oss2.exceptions.NotFound:
            raise ObjectNotFound("上传文件尚不存在，请完成上传后再试") from None
        except oss2.exceptions.ServerError as error:
            if error.status == 409 and error.code == "FileAlreadyExists":
                return False
            if error.status == 412:
                raise ObjectConflict("源图片已变化，请重新上传") from None
            raise StorageUnavailable("暂时无法归档图片，请稍后重试") from None
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法归档图片，请稍后重试") from None

    def signed_get(
        self, key: str, expires_in: int = 3600, *, download_filename: str | None = None
    ) -> str:
        client = self._client()
        import oss2

        try:
            if download_filename is not None:
                return client.sign_url(
                    "GET",
                    key,
                    expires_in,
                    params={
                        "response-content-disposition": _download_disposition(download_filename)
                    },
                )
            return client.sign_url("GET", key, expires_in)
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法生成图片访问链接") from None

    def delete_staging(self, key: str) -> None:
        _staging_key(key)
        client = self._client()
        import oss2

        try:
            client.delete_object(key)
        except (oss2.exceptions.OssError, requests.RequestException):
            raise StorageUnavailable("暂时无法清理临时上传文件") from None


class MemoryStorage:
    """只供显式测试注入；保存真实字节，可挂载到临时验收应用。"""

    def __init__(self, base_url: str = "http://testserver/fake-storage"):
        self.base_url = base_url.rstrip("/")
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self._hashes: dict[str, str] = {}
        self._fingerprints: dict[str, str] = {}
        self._secret = secrets.token_hex(32)
        self._lock = RLock()
        self.multipart = {}

    def start_multipart(self, key, content_type, fingerprint):
        _staging_key(key)
        with self._lock:
            for upload_id, item in self.multipart.items():
                if item["key"] == key:
                    return upload_id
            upload_id = secrets.token_hex(16)
            self.multipart[upload_id] = {
                "key": key,
                "type": content_type,
                "fingerprint": fingerprint,
                "parts": {},
            }
            return upload_id

    def sign_part(self, key, upload_id, number, size, expires_at):
        data = json.dumps(
            [key, upload_id, number, size, expires_at.isoformat()], separators=(",", ":")
        )
        token = base64.urlsafe_b64encode(data.encode()).decode()
        signature = hmac.new(self._secret.encode(), token.encode(), hashlib.sha256).hexdigest()
        return PartSignature(
            f"{self.base_url}/part?partNumber={number}&token={quote(token)}&signature={signature}",
            {"Content-Type": "application/octet-stream"},
            expires_at,
        )

    def accept_part(self, token, signature, data):
        if not hmac.compare_digest(
            signature, hmac.new(self._secret.encode(), token.encode(), hashlib.sha256).hexdigest()
        ):
            raise StorageError("分片签名无效")
        key, upload_id, number, size, expires = json.loads(base64.urlsafe_b64decode(token))
        if datetime.fromisoformat(expires) <= datetime.now(UTC) or len(data) != size:
            raise StorageError("分片签名已过期或大小不符")
        with self._lock:
            item = self.multipart.get(upload_id)
            if item is None or item["key"] != key:
                raise ObjectNotFound("分片上传会话不存在")
            item["parts"][number] = bytes(data)

    def list_parts(self, key, upload_id):
        with self._lock:
            item = self.multipart.get(upload_id)
            if item is None or item["key"] != key:
                raise ObjectNotFound("分片上传会话不存在")
            return [
                MultipartPart(
                    number, hashlib.md5(data, usedforsecurity=False).hexdigest(), len(data)
                )
                for number, data in sorted(item["parts"].items())
            ]

    def complete_multipart(self, key, upload_id, parts):
        with self._lock:
            if self.list_parts(key, upload_id) != parts:
                raise ObjectConflict("分片内容已变化")
            item = self.multipart[upload_id]
            if not self.put_if_absent(
                key, b"".join(item["parts"][part.part_number] for part in parts), item["type"]
            ):
                raise ObjectConflict("上传对象已经存在")
            self._fingerprints[key] = item["fingerprint"]
            del self.multipart[upload_id]

    def abort_multipart(self, key, upload_id):
        with self._lock:
            for identifier, item in list(self.multipart.items()):
                if item["key"] == key:
                    del self.multipart[identifier]

    def sign_upload(
        self, key: str, expected_size: int, content_type: str, expires_at: datetime
    ) -> UploadForm:
        return _upload_form(
            f"{self.base_url}/upload",
            key,
            expected_size,
            content_type,
            expires_at,
            "offline-test-key",
            self._secret,
            "offline-images",
            "cn-hangzhou",
        )

    def accept_upload(self, fields: dict[str, str], data: bytes, content_type: str) -> None:
        """临时测试上传路由调用本方法；生产应用没有对应路由。"""
        try:
            if set(fields) != {
                "key",
                "Content-Type",
                "policy",
                "x-oss-signature-version",
                "x-oss-credential",
                "x-oss-date",
                "x-oss-signature",
                "success_action_status",
                "x-oss-forbid-overwrite",
            }:
                raise ValueError
            if fields["x-oss-credential"] != (
                f"offline-test-key/{fields['x-oss-date'][:8]}/cn-hangzhou/oss/aliyun_v4_request"
            ):
                raise ValueError
            if not hmac.compare_digest(
                fields["x-oss-signature"],
                _signature(fields["policy"], self._secret, fields["x-oss-date"][:8], "cn-hangzhou"),
            ):
                raise ValueError
            policy = json.loads(base64.b64decode(fields["policy"], validate=True))
            if datetime.fromisoformat(policy["expiration"].replace("Z", "+00:00")) <= datetime.now(
                UTC
            ):
                raise ValueError
            key = fields["key"]
            _staging_key(key)
            for condition in policy["conditions"]:
                if isinstance(condition, dict):
                    if any(
                        ("offline-images" if name == "bucket" else fields.get(name)) != value
                        for name, value in condition.items()
                    ):
                        raise ValueError
                elif condition[0] == "content-length-range":
                    if not condition[1] <= len(data) <= condition[2]:
                        raise ObjectTooLarge("图片文件超过上传凭证允许大小")
            if fields["Content-Type"] != content_type:
                raise ValueError
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise StorageError("上传凭证无效或已过期") from None
        if not self.put_if_absent(key, data, content_type):
            raise ObjectConflict("上传凭证已使用，临时图片不可覆盖")

    def read_limited(
        self,
        key: str,
        max_bytes: int,
        *,
        source_etag: str | None = None,
        check: Callable[[], None] | None = None,
    ) -> bytes:
        if check is not None:
            check()
        with self._lock:
            if key not in self.objects:
                raise ObjectNotFound("上传文件尚不存在，请完成上传后再试")
            value = self.objects[key]
            if source_etag is not None and self.head(key).etag != source_etag:
                raise ObjectConflict("源图片已变化，请重新上传")
            if len(value) > max_bytes:
                raise ObjectTooLarge("图片文件超过允许大小")
            return value

    def put_if_absent(self, key: str, data: bytes, content_type: str) -> bool:
        with self._lock:
            if key in self.objects:
                return False
            self.objects[key] = data
            self.content_types[key] = content_type
            self._hashes[key] = hashlib.sha256(data).hexdigest()
            return True

    def put_file_if_absent(
        self,
        key: str,
        file: BinaryIO,
        content_type: str,
        *,
        request_fingerprint: str | None = None,
    ) -> bool:
        if request_fingerprint is not None and not re.fullmatch(
            r"[0-9a-f]{64}", request_fingerprint
        ):
            raise StorageError("下载包请求指纹无效")
        position = file.tell()
        try:
            file.seek(0)
            chunks = []
            while chunk := file.read(65536):
                chunks.append(chunk)
            with self._lock:
                saved = self.put_if_absent(key, b"".join(chunks), content_type)
                if saved and request_fingerprint is not None:
                    self._fingerprints[key] = request_fingerprint
                return saved
        finally:
            file.seek(position)

    def head(self, key: str) -> ObjectMetadata:
        with self._lock:
            if key not in self.objects:
                raise ObjectNotFound("上传文件尚不存在，请完成上传后再试")
            data = self.objects[key]
            return ObjectMetadata(
                etag=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                content_type=self.content_types.get(key, "application/octet-stream"),
                sha256=self._hashes.get(key),
                request_fingerprint=self._fingerprints.get(key),
            )

    def copy_if_absent(
        self, source_key: str, target_key: str, source_etag: str, content_type: str, sha256: str
    ) -> bool:
        _copy_arguments(source_key, target_key, source_etag, sha256)
        with self._lock:
            if self.head(source_key).etag != source_etag:
                raise ObjectConflict("源图片已变化，请重新上传")
            if target_key in self.objects:
                return False
            self.objects[target_key] = self.objects[source_key]
            self.content_types[target_key] = content_type
            self._hashes[target_key] = sha256
            return True

    def signed_get(
        self, key: str, expires_in: int = 3600, *, download_filename: str | None = None
    ) -> str:
        params = {"key": key, "expires_in": expires_in}
        if download_filename is not None:
            params["response-content-disposition"] = _download_disposition(download_filename)
        query = urlencode(params, quote_via=quote)
        return f"{self.base_url}/file?{query}"

    def delete_staging(self, key: str) -> None:
        _staging_key(key)
        with self._lock:
            self.objects.pop(key, None)
            self.content_types.pop(key, None)
            self._hashes.pop(key, None)
            self._fingerprints.pop(key, None)


def create_storage(settings: Settings) -> Storage:
    # 配置缺失时依然返回真实适配器，调用时明确报错，绝不自动降级成内存存储。
    return OSSStorage(settings)
