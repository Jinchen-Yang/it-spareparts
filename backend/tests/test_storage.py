"""存储契约离线测试：真实字节、受限上传以及 SDK 边界错误。"""

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import oss2
import pytest
import requests

from app.config import Settings
from app.services import storage as storage_module
from app.services.storage import (
    MemoryStorage,
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    OSSStorage,
    StorageError,
    StorageNotConfigured,
    StorageUnavailable,
    create_storage,
)

STAGING_KEY = "uploads/user-1/upload-1"
CANONICAL_KEY = "img/pn-1/hash.png"
ACCESS_KEY_ID = "offline-access-id"
SECRET = "offline-secret-must-never-appear-in-errors"
PRIVATE_URL = f"https://test.invalid/object?Signature={SECRET}"


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(storage_module, "datetime", Clock)
    return Clock


@pytest.fixture
def expires_at(clock):
    return clock.current + timedelta(minutes=10)


@pytest.fixture
def memory():
    result = MemoryStorage()
    result._secret = SECRET
    return result


@pytest.fixture
def oss_settings():
    return Settings(
        oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        oss_bucket="offline-images",
        oss_access_key_id=ACCESS_KEY_ID,
        oss_access_key_secret=SECRET,
    )


@pytest.fixture
def oss(oss_settings):
    result = OSSStorage(oss_settings)
    result._bucket = Mock(spec=["get_object", "put_object", "sign_url", "delete_object"])
    return result


class ObjectStream:
    """只返回被请求的字节数，同时记录有无过量读取和资源泄漏。"""

    def __init__(self, data, *, content_length=None, read_error=None, close_error=None):
        self.data = data
        self.content_length = content_length
        self.read_error = read_error
        self.close_error = close_error
        self.offset = 0
        self.read_sizes = []
        self.closed = False

    def read(self, size):
        self.read_sizes.append(size)
        if self.read_error is not None:
            raise self.read_error
        result = self.data[self.offset : self.offset + size]
        self.offset += len(result)
        return result

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def server_error(status=500, code="InternalError", error_class=oss2.exceptions.ServerError):
    return error_class(status, {}, PRIVATE_URL, {"Code": code, "Message": PRIVATE_URL})


def assert_public_error(error):
    assert SECRET not in str(error)
    assert PRIVATE_URL not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


@pytest.mark.parametrize("adapter", ["memory", "oss"])
def test_upload_policy_limits_exact_key_type_size_and_expiry(request, adapter, expires_at):
    storage = request.getfixturevalue(adapter)
    form = storage.sign_upload(STAGING_KEY, 1234, "image/png", expires_at)
    policy = json.loads(base64.b64decode(form.fields["policy"], validate=True))
    assert form.method == "POST"
    assert form.headers == {}
    assert form.expires_at == expires_at
    assert policy == {
        "expiration": "2026-10-11T12:10:00.000Z",
        "conditions": [
            {"key": STAGING_KEY},
            {"Content-Type": "image/png"},
            ["content-length-range", 1, 1234],
            {"success_action_status": "204"},
            {"x-oss-forbid-overwrite": "true"},
        ],
    }
    assert form.fields["key"] == STAGING_KEY
    assert form.fields["Content-Type"] == "image/png"
    assert form.fields["x-oss-forbid-overwrite"] == "true"
    assert form.fields["success_action_status"] == "204"
    assert SECRET not in repr(form)


def test_oss_upload_form_uses_real_postobject_hmac_sha1(oss, expires_at):
    form = oss.sign_upload(STAGING_KEY, 100, "image/jpeg", expires_at)
    expected = base64.b64encode(
        hmac.new(SECRET.encode(), form.fields["policy"].encode(), hashlib.sha1).digest()
    ).decode()
    assert form.fields["signature"] == expected
    assert form.fields["OSSAccessKeyId"] == ACCESS_KEY_ID
    assert form.url == "https://offline-images.oss-cn-hangzhou.aliyuncs.com"
    assert not oss._bucket.mock_calls


@pytest.mark.parametrize("adapter", ["memory", "oss"])
@pytest.mark.parametrize("key", [CANONICAL_KEY, "thumb/pn-1/file.webp", "uploads/../img/x"])
def test_upload_signature_cannot_target_canonical_directories(request, adapter, key, expires_at):
    with pytest.raises(StorageError, match="临时上传目录"):
        request.getfixturevalue(adapter).sign_upload(key, 100, "image/png", expires_at)


@pytest.mark.parametrize(("size", "mime"), [(0, "image/png"), (-1, "image/png"), (1, "text/plain")])
def test_upload_rejects_invalid_size_or_type(memory, expires_at, size, mime):
    with pytest.raises(StorageError, match="大小或图片类型"):
        memory.sign_upload(STAGING_KEY, size, mime, expires_at)


@pytest.mark.parametrize("offset", [timedelta(), timedelta(seconds=-1)])
def test_cannot_issue_expired_upload_form(memory, clock, offset):
    with pytest.raises(StorageError, match="已过期"):
        memory.sign_upload(STAGING_KEY, 100, "image/png", clock.current + offset)


def test_cannot_issue_upload_with_naive_expiry(memory, expires_at):
    with pytest.raises(StorageError, match="已过期"):
        memory.sign_upload(STAGING_KEY, 100, "image/png", expires_at.replace(tzinfo=None))


def test_memory_upload_keeps_real_bytes_and_cannot_be_overwritten(memory, expires_at):
    data = b"\x89PNG\r\n\x1a\n\x00\xff"
    form = memory.sign_upload(STAGING_KEY, len(data), "image/png", expires_at)
    memory.accept_upload(form.fields, data, "image/png")
    assert memory.read_limited(STAGING_KEY, len(data)) == data
    assert memory.content_types[STAGING_KEY] == "image/png"
    with pytest.raises(ObjectConflict, match="不可覆盖"):
        memory.accept_upload(form.fields, b"changed", "image/png")
    assert memory.objects[STAGING_KEY] == data


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "uploads/user-2/upload-2"),
        ("Content-Type", "image/webp"),
        ("x-oss-forbid-overwrite", "false"),
        ("success_action_status", "200"),
        ("signature", "forged-signature"),
        ("policy", "not-valid-base64"),
    ],
)
def test_memory_rejects_tampered_upload_fields(memory, expires_at, field, value):
    form = memory.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
    fields = {**form.fields, field: value}
    with pytest.raises(StorageError, match="凭证无效"):
        memory.accept_upload(fields, b"data", "image/png")
    assert not memory.objects


def test_memory_rejects_policy_edits_even_when_form_fields_match(memory, expires_at):
    form = memory.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
    policy = json.loads(base64.b64decode(form.fields["policy"]))
    policy["conditions"][2] = ["content-length-range", 1, 1000]
    fields = {**form.fields, "policy": base64.b64encode(json.dumps(policy).encode()).decode()}
    with pytest.raises(StorageError, match="凭证无效"):
        memory.accept_upload(fields, b"x" * 100, "image/png")
    assert not memory.objects


def test_memory_rejects_actual_mime_mismatch(memory, expires_at):
    form = memory.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
    with pytest.raises(StorageError, match="凭证无效"):
        memory.accept_upload(form.fields, b"data", "image/jpeg")
    assert not memory.objects


@pytest.mark.parametrize("data", [b"", b"x" * 11])
def test_memory_enforces_upload_content_length_range(memory, expires_at, data):
    form = memory.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
    with pytest.raises(ObjectTooLarge):
        memory.accept_upload(form.fields, data, "image/png")
    assert not memory.objects


def test_memory_rejects_upload_at_exact_expiration(memory, expires_at, clock):
    form = memory.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
    clock.current = expires_at
    with pytest.raises(StorageError, match="已过期"):
        memory.accept_upload(form.fields, b"data", "image/png")
    assert not memory.objects


def test_memory_canonical_put_if_absent_preserves_bytes_and_content_type(memory):
    assert memory.put_if_absent(CANONICAL_KEY, b"original", "image/png") is True
    assert memory.put_if_absent(CANONICAL_KEY, b"replacement", "image/jpeg") is False
    assert memory.read_limited(CANONICAL_KEY, 8) == b"original"
    assert memory.content_types[CANONICAL_KEY] == "image/png"
    with pytest.raises(ObjectTooLarge):
        memory.read_limited(CANONICAL_KEY, 7)
    with pytest.raises(ObjectNotFound):
        memory.read_limited("missing", 100)


@pytest.mark.parametrize("adapter", ["memory", "oss"])
@pytest.mark.parametrize(
    "key", [CANONICAL_KEY, "thumb/pn-1/a.webp", "uploads/../img/a", "upload/x"]
)
def test_cleanup_refuses_every_nonstaging_key(request, adapter, key):
    storage = request.getfixturevalue(adapter)
    with pytest.raises(StorageError, match="临时上传目录"):
        storage.delete_staging(key)
    if adapter == "oss":
        storage._bucket.delete_object.assert_not_called()


def test_memory_cleanup_is_idempotent_and_preserves_canonical_object(memory):
    memory.put_if_absent(STAGING_KEY, b"temp", "image/png")
    memory.put_if_absent(CANONICAL_KEY, b"original", "image/png")
    memory.delete_staging(STAGING_KEY)
    memory.delete_staging(STAGING_KEY)
    assert memory.objects == {CANONICAL_KEY: b"original"}
    assert memory.content_types == {CANONICAL_KEY: "image/png"}


@pytest.mark.parametrize("operation", ["sign_upload", "read_limited", "put", "get", "delete"])
def test_missing_configuration_never_silently_uses_fake_storage(operation, expires_at):
    storage = create_storage(
        Settings(oss_endpoint="", oss_bucket="", oss_access_key_id="", oss_access_key_secret="")
    )
    assert isinstance(storage, OSSStorage)
    with pytest.raises(StorageNotConfigured, match="尚未配置"):
        if operation == "sign_upload":
            storage.sign_upload(STAGING_KEY, 10, "image/png", expires_at)
        elif operation == "read_limited":
            storage.read_limited(STAGING_KEY, 10)
        elif operation == "put":
            storage.put_if_absent(CANONICAL_KEY, b"data", "image/png")
        elif operation == "get":
            storage.signed_get(CANONICAL_KEY)
        else:
            storage.delete_staging(STAGING_KEY)


@pytest.mark.parametrize("advertised_length", [None, 0, 1, 10])
def test_oss_stream_read_does_not_trust_small_content_length(oss, advertised_length):
    stream = ObjectStream(b"x" * 100, content_length=advertised_length)
    oss._bucket.get_object.return_value = stream
    with pytest.raises(ObjectTooLarge):
        oss.read_limited(STAGING_KEY, 10)
    assert stream.offset == 11
    assert stream.read_sizes == [11]
    assert stream.closed is True


def test_oss_stream_large_read_stops_at_max_plus_one(oss):
    stream = ObjectStream(b"x" * 200_000)
    oss._bucket.get_object.return_value = stream
    with pytest.raises(ObjectTooLarge):
        oss.read_limited(STAGING_KEY, 70_000)
    assert stream.offset == 70_001
    assert stream.read_sizes == [65536, 4465]
    assert stream.closed is True


def test_oss_stream_exact_limit_succeeds_and_closes(oss):
    stream = ObjectStream(b"abc\x00def", content_length=7)
    oss._bucket.get_object.return_value = stream
    assert oss.read_limited(STAGING_KEY, 7) == b"abc\x00def"
    assert stream.read_sizes == [8, 1]
    assert stream.closed is True


def test_oss_large_advertised_length_is_rejected_before_read_and_closed(oss):
    stream = ObjectStream(b"data", content_length=100)
    oss._bucket.get_object.return_value = stream
    with pytest.raises(ObjectTooLarge):
        oss.read_limited(STAGING_KEY, 10)
    assert stream.read_sizes == []
    assert stream.closed is True


def test_oss_missing_key_has_public_error(oss):
    oss._bucket.get_object.side_effect = server_error(404, "NoSuchKey", oss2.exceptions.NoSuchKey)
    with pytest.raises(ObjectNotFound) as caught:
        oss.read_limited(STAGING_KEY, 10)
    assert_public_error(caught.value)


@pytest.mark.parametrize("during_read", [False, True])
def test_oss_sdk_network_failure_is_sanitized(oss, during_read):
    error = oss2.exceptions.RequestError(requests.ConnectionError(PRIVATE_URL))
    stream = ObjectStream(b"data", read_error=error)
    if during_read:
        oss._bucket.get_object.return_value = stream
    else:
        oss._bucket.get_object.side_effect = error
    with pytest.raises(StorageUnavailable) as caught:
        oss.read_limited(STAGING_KEY, 10)
    assert_public_error(caught.value)
    assert stream.closed is during_read


def test_oss_raw_stream_network_failure_is_sanitized_and_closed(oss):
    # oss2 的 Response.read 直接迭代 requests 响应，读取中的错误不包装为 OssError。
    stream = ObjectStream(b"data", read_error=requests.ConnectionError(PRIVATE_URL))
    oss._bucket.get_object.return_value = stream
    with pytest.raises(StorageUnavailable) as caught:
        oss.read_limited(STAGING_KEY, 10)
    assert_public_error(caught.value)
    assert stream.closed is True


def test_oss_close_failure_does_not_leak_transport_details(oss):
    stream = ObjectStream(b"data", close_error=requests.ConnectionError(PRIVATE_URL))
    oss._bucket.get_object.return_value = stream
    try:
        result = oss.read_limited(STAGING_KEY, 10)
    except StorageError as error:
        assert_public_error(error)
    else:
        assert result == b"data"
    assert stream.closed is True


def test_oss_put_forbids_overwrite_and_uses_actual_data_hash(oss):
    data = b"\x00actual bytes\xff"
    assert oss.put_if_absent(CANONICAL_KEY, data, "image/png") is True
    oss._bucket.put_object.assert_called_once_with(
        CANONICAL_KEY,
        data,
        headers={
            "Content-Type": "image/png",
            "x-oss-forbid-overwrite": "true",
            "x-oss-meta-sha256": hashlib.sha256(data).hexdigest(),
        },
    )


def test_oss_put_duplicate_is_not_overwritten(oss):
    oss._bucket.put_object.side_effect = server_error(409, "FileAlreadyExists")
    assert oss.put_if_absent(CANONICAL_KEY, b"data", "image/png") is False
    assert oss._bucket.put_object.call_count == 1
    oss._bucket.delete_object.assert_not_called()


@pytest.mark.parametrize("error", [server_error(), server_error(409, "OtherConflict")])
def test_oss_put_other_server_errors_are_sanitized(oss, error):
    oss._bucket.put_object.side_effect = error
    with pytest.raises(StorageUnavailable) as caught:
        oss.put_if_absent(CANONICAL_KEY, b"data", "image/png")
    assert_public_error(caught.value)


def test_oss_get_signature_defaults_to_one_hour(oss):
    oss._bucket.sign_url.return_value = "https://test.invalid/signed-read"
    assert oss.signed_get(CANONICAL_KEY) == "https://test.invalid/signed-read"
    oss._bucket.sign_url.assert_called_once_with("GET", CANONICAL_KEY, 3600)


def test_oss_signing_failure_is_sanitized(oss):
    oss._bucket.sign_url.side_effect = oss2.exceptions.RequestError(
        requests.ConnectionError(PRIVATE_URL)
    )
    with pytest.raises(StorageUnavailable) as caught:
        oss.signed_get(CANONICAL_KEY)
    assert_public_error(caught.value)


def test_oss_cleanup_deletes_only_requested_staging_key(oss):
    oss.delete_staging(STAGING_KEY)
    oss._bucket.delete_object.assert_called_once_with(STAGING_KEY)


def test_oss_cleanup_failure_is_sanitized(oss):
    oss._bucket.delete_object.side_effect = server_error()
    with pytest.raises(StorageUnavailable) as caught:
        oss.delete_staging(STAGING_KEY)
    assert_public_error(caught.value)
