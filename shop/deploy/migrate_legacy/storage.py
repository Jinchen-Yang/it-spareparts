"""仅供迁移执行端使用的 V4 直传适配；应用服务器不引用此模块。"""

import hashlib
from typing import Protocol

from app.config import Settings

from .source import MigrationError


class MigrationStorage(Protocol):
    def put_verified(self, key: str, data: bytes, content_type: str) -> None: ...


class OSSMigrationStorage:
    def __init__(self, settings: Settings):
        import oss2
        from oss2.credentials import StaticCredentialsProvider

        region = getattr(settings, "oss_region", "")
        if (
            not region
            or not settings.oss_bucket
            or not settings.oss_endpoint.startswith("https://")
        ):
            raise MigrationError("迁移 OSS 需要私有 bucket、HTTPS Endpoint 和明确 region")
        if (
            not settings.oss_access_key_id.get_secret_value()
            or not settings.oss_access_key_secret.get_secret_value()
        ):
            raise MigrationError("迁移 OSS 凭据未配置")
        auth = oss2.ProviderAuthV4(
            StaticCredentialsProvider(
                settings.oss_access_key_id.get_secret_value(),
                settings.oss_access_key_secret.get_secret_value(),
            )
        )
        self.bucket = oss2.Bucket(
            auth, settings.oss_endpoint, settings.oss_bucket, region=region, connect_timeout=10
        )

    def put_verified(self, key: str, data: bytes, content_type: str) -> None:
        import oss2

        sha256 = hashlib.sha256(data).hexdigest()
        try:
            self.bucket.put_object(
                key,
                data,
                headers={
                    "Content-Type": content_type,
                    "x-oss-forbid-overwrite": "true",
                    "x-oss-meta-sha256": sha256,
                },
            )
        except oss2.exceptions.ServerError as error:
            if error.status != 409 or error.code != "FileAlreadyExists":
                raise MigrationError("OSS 上传失败；保留迁移意图，修复后重试") from None
        except oss2.exceptions.OssError:
            raise MigrationError("OSS 上传失败；保留迁移意图，修复后重试") from None
        result = self.bucket.head_object(key)
        if (
            result.content_length != len(data)
            or result.headers.get("x-oss-meta-sha256") != sha256
            or result.headers.get("Content-Type", "").split(";", 1)[0] != content_type
        ):
            raise MigrationError("OSS 已有对象校验不符，拒绝覆盖；需人工核对")
