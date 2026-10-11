"""已安装 OSS SDK 的分片接口与签名离线契约，不调用真实云资源。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import oss2
import pytest
import requests

from app.config import Settings
from app.services.storage import (
    MultipartPart,
    ObjectConflict,
    ObjectNotFound,
    OSSStorage,
    StorageUnavailable,
)

KEY = "uploads/offline-user/offline-session"


@pytest.fixture
def storage():
    return OSSStorage(
        Settings(
            oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            oss_bucket="offline-images",
            oss_region="cn-hangzhou",
            oss_access_key_id="offline-key",
            oss_access_key_secret="offline-secret",
        )
    )


def listing(entries=()):
    return SimpleNamespace(
        upload_list=list(entries),
        prefix_list=[],
        is_truncated=False,
        next_upload_id_marker="",
        next_key_marker="",
    )


def test_real_sdk_v4_signs_key_upload_id_part_number_and_exact_length(storage):
    expires = datetime.now(UTC) + timedelta(minutes=10)
    first = storage.sign_part(KEY, "remote-upload", 2, 7, expires)
    second = storage.sign_part(KEY, "remote-upload", 2, 8, expires)
    url, query = urlsplit(first.url), parse_qs(urlsplit(first.url).query)
    assert url.scheme == "https" and url.hostname == "offline-images.oss-cn-hangzhou.aliyuncs.com"
    assert query["uploadId"] == ["remote-upload"] and query["partNumber"] == ["2"]
    assert query["x-oss-signature-version"] == ["OSS4-HMAC-SHA256"]
    assert query["x-oss-additional-headers"] == ["content-length"]
    assert query["x-oss-signature"] != parse_qs(urlsplit(second.url).query)["x-oss-signature"]
    assert first.headers == {"Content-Type": "application/octet-stream"}
    assert "offline-secret" not in first.url


def test_init_recovers_lost_response_and_preserves_metadata(storage):
    client = storage._bucket = Mock()
    client.list_multipart_uploads.return_value = listing(
        [SimpleNamespace(key=KEY, upload_id="existing")]
    )
    assert storage.start_multipart(KEY, "image/png", "a" * 64) == "existing"
    client.init_multipart_upload.assert_not_called()
    client.list_multipart_uploads.return_value = listing()
    client.init_multipart_upload.return_value = SimpleNamespace(upload_id="new")
    assert storage.start_multipart(KEY, "image/png", "a" * 64) == "new"
    client.init_multipart_upload.assert_called_once_with(
        KEY, headers={"Content-Type": "image/png", "x-oss-meta-request-fingerprint": "a" * 64}
    )


def test_list_parts_and_complete_use_sdk_fields_and_forbid_overwrite(storage):
    client = storage._bucket = Mock()
    client.list_parts.return_value = SimpleNamespace(
        is_truncated=False, parts=[oss2.models.PartInfo(1, '"' + "A" * 32 + '"', size=1024)]
    )
    parts = storage.list_parts(KEY, "remote")
    assert parts == [MultipartPart(1, "A" * 32, 1024)]
    client.list_parts.assert_called_once_with(KEY, "remote", max_parts=21)
    storage.complete_multipart(KEY, "remote", parts)
    call = client.complete_multipart_upload.call_args
    assert call.args[:2] == (KEY, "remote")
    assert [(part.part_number, part.etag, part.size) for part in call.args[2]] == [
        (1, "A" * 32, 1024)
    ]
    assert call.kwargs["headers"] == {"x-oss-forbid-overwrite": "true"}


def test_unexpected_more_than_twenty_parts_is_not_silently_truncated(storage):
    storage._bucket = Mock()
    storage._bucket.list_parts.return_value = SimpleNamespace(is_truncated=True, parts=[])
    with pytest.raises(ObjectConflict):
        storage.list_parts(KEY, "remote")


def test_missing_upload_is_explicit_but_abort_is_idempotent(storage):
    client = storage._bucket = Mock()
    missing = oss2.exceptions.NoSuchUpload(404, {}, "sensitive", {"Code": "NoSuchUpload"})
    client.list_parts.side_effect = missing
    with pytest.raises(ObjectNotFound):
        storage.list_parts(KEY, "remote")
    client.complete_multipart_upload.side_effect = missing
    with pytest.raises(ObjectNotFound):
        storage.complete_multipart(KEY, "remote", [MultipartPart(1, "a" * 32, 1)])
    client.list_multipart_uploads.return_value = listing()
    client.abort_multipart_upload.side_effect = missing
    storage.abort_multipart(KEY, "remote")
    client.abort_multipart_upload.assert_called_once_with(KEY, "remote")


@pytest.mark.parametrize("operation", ["start", "list", "complete", "abort"])
def test_sdk_transport_errors_never_include_signed_urls_or_credentials(storage, operation):
    client = storage._bucket = Mock()
    error = requests.ConnectionError("private-key https://private/?Signature=secret")
    for method in ["list_multipart_uploads", "list_parts", "complete_multipart_upload"]:
        getattr(client, method).side_effect = error
    with pytest.raises(StorageUnavailable) as result:
        if operation == "start":
            storage.start_multipart(KEY, "image/png", "a" * 64)
        elif operation == "list":
            storage.list_parts(KEY, "remote")
        elif operation == "complete":
            storage.complete_multipart(KEY, "remote", [])
        else:
            storage.abort_multipart(KEY, "remote")
    assert "private" not in str(result.value) and "Signature" not in str(result.value)
    assert result.value.__suppress_context__
