"""OSS 存储与离线替身；浏览器只得到临时上传目录的受限签名。"""

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Protocol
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
class UploadForm:
    method: str
    url: str
    fields: dict[str, str]
    headers: dict[str, str]
    expires_at: datetime


class Storage(Protocol):
    def sign_upload(
        self, key: str, expected_size: int, content_type: str, expires_at: datetime
    ) -> UploadForm: ...

    def read_limited(self, key: str, max_bytes: int) -> bytes: ...

    def put_if_absent(self, key: str, data: bytes, content_type: str) -> bool: ...

    def signed_get(self, key: str, expires_in: int = 3600) -> str: ...

    def delete_staging(self, key: str) -> None: ...


def _staging_key(key: str) -> None:
    if not key.startswith("uploads/") or ".." in key.split("/"):
        raise StorageError("上传凭证只能访问临时上传目录")


def _policy(key: str, expected_size: int, content_type: str, expires_at: datetime) -> str:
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
        ],
    }
    return base64.b64encode(json.dumps(policy, separators=(",", ":")).encode()).decode()


def _signature(policy: str, secret: str) -> str:
    # OSS PostObject 的 policy 签名；AK Secret 永不出现在返回字段中。
    digest = hmac.new(secret.encode(), policy.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _upload_form(
    url: str,
    key: str,
    expected_size: int,
    content_type: str,
    expires_at: datetime,
    access_key_id: str,
    access_key_secret: str,
) -> UploadForm:
    policy = _policy(key, expected_size, content_type, expires_at)
    return UploadForm(
        method="POST",
        url=url,
        fields={
            "key": key,
            "Content-Type": content_type,
            "policy": policy,
            "OSSAccessKeyId": access_key_id,
            "signature": _signature(policy, access_key_secret),
            "success_action_status": "204",
            "x-oss-forbid-overwrite": "true",
        },
        headers={},
        expires_at=expires_at,
    )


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
                settings.oss_access_key_id.get_secret_value(),
                settings.oss_access_key_secret.get_secret_value(),
            )
        ):
            raise StorageNotConfigured("图片存储尚未配置，请联系管理员配置 OSS")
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

            auth = oss2.Auth(
                self._settings.oss_access_key_id.get_secret_value(),
                self._settings.oss_access_key_secret.get_secret_value(),
            )
            self._bucket = oss2.Bucket(
                auth, self._settings.oss_endpoint, self._settings.oss_bucket, connect_timeout=10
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
        )

    def read_limited(self, key: str, max_bytes: int) -> bytes:
        client = self._client()
        import oss2

        result = None
        try:
            result = client.get_object(key)
            if result.content_length is not None and result.content_length > max_bytes:
                raise ObjectTooLarge("图片文件超过允许大小")
            parts = []
            total = 0
            while True:
                chunk = result.read(min(65536, max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ObjectTooLarge("图片文件超过允许大小")
                parts.append(chunk)
            return b"".join(parts)
        except oss2.exceptions.NoSuchKey:
            raise ObjectNotFound("上传文件尚不存在，请完成上传后再试") from None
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

    def signed_get(self, key: str, expires_in: int = 3600) -> str:
        client = self._client()
        import oss2

        try:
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
        self._secret = secrets.token_hex(32)
        self._lock = RLock()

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
        )

    def accept_upload(self, fields: dict[str, str], data: bytes, content_type: str) -> None:
        """临时测试上传路由调用本方法；生产应用没有对应路由。"""
        try:
            if not hmac.compare_digest(
                fields["signature"], _signature(fields["policy"], self._secret)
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
                    if any(fields.get(name) != value for name, value in condition.items()):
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

    def read_limited(self, key: str, max_bytes: int) -> bytes:
        with self._lock:
            if key not in self.objects:
                raise ObjectNotFound("上传文件尚不存在，请完成上传后再试")
            value = self.objects[key]
            if len(value) > max_bytes:
                raise ObjectTooLarge("图片文件超过允许大小")
            return value

    def put_if_absent(self, key: str, data: bytes, content_type: str) -> bool:
        with self._lock:
            if key in self.objects:
                return False
            self.objects[key] = data
            self.content_types[key] = content_type
            return True

    def signed_get(self, key: str, expires_in: int = 3600) -> str:
        query = urlencode({"key": key, "expires_in": expires_in}, quote_via=quote)
        return f"{self.base_url}/file?{query}"

    def delete_staging(self, key: str) -> None:
        _staging_key(key)
        with self._lock:
            self.objects.pop(key, None)
            self.content_types.pop(key, None)


def create_storage(settings: Settings) -> Storage:
    # 配置缺失时依然返回真实适配器，调用时明确报错，绝不自动降级成内存存储。
    return OSSStorage(settings)
