"""手机识别使用真实 PostgreSQL、内存图片和显式异步模型替身。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event, Lock
from uuid import UUID, uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.main import create_app
from app.models import PN, SKU, AgentJob, AuditLog, Image, UploadSession
from app.services.cloud_images import FakeCloudImages
from app.services.storage import MemoryStorage
from app.services.vision import (
    VisionAuthenticationFailed,
    VisionBalanceInsufficient,
    VisionBusy,
    VisionCandidate,
    VisionInvalidResponse,
    VisionNotConfigured,
    VisionResult,
    VisionTimeout,
    VisionUnavailable,
)

pytestmark = pytest.mark.postgres
RECOGNIZE_URL = "/api/recognize"
MAX_BYTES = 20 * 1024 * 1024


class StubVision:
    def __init__(self):
        self.result = VisionResult(candidates=[])
        self.error = None
        self.calls = []
        self.entered = Event()
        self.two_entered = Event()
        self.release = Event()
        self.release.set()
        self.lock = Lock()

    async def recognize_pn(self, data, content_type, *, categories=()):
        with self.lock:
            self.calls.append((data, content_type, tuple(categories)))
            self.entered.set()
            if len(self.calls) >= 2:
                self.two_entered.set()
        if not await asyncio.to_thread(self.release.wait, 5):
            raise AssertionError("测试未及时释放模型请求")
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def vision():
    stub = StubVision()
    try:
        yield stub
    finally:
        stub.release.set()


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage, vision):
    return create_app(
        postgres_settings,
        database=postgres_database,
        storage=storage,
        vision=vision,
        cloud_images=FakeCloudImages(storage),
    )


def picture(image_format="PNG"):
    with PillowImage.new("RGB", (64, 48), "red") as image:
        output = BytesIO()
        image.save(output, format=image_format)
        return output.getvalue()


def ticket(client, data, content_type="image/png"):
    response = client.post(
        "/api/uploads/sign",
        json={"filename": "贴码.png", "bytes": len(data), "content_type": content_type},
    )
    assert response.status_code == 200, response.text
    return response.json()


def stage(client, storage, data=None, content_type="image/png"):
    data = picture() if data is None else data
    signed = ticket(client, data, content_type)
    storage.accept_upload(signed["fields"], data, content_type)
    return signed


def recognize(client, signed):
    return client.post(RECOGNIZE_URL, json={"upload_id": signed["upload_id"]})


def product(client, pn_display="EXISTING-PN", **fields):
    response = client.post("/api/pn", json={"pn_display": pn_display, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def register(client, signed, pn_id):
    return client.post(
        "/api/images",
        json={"upload_id": signed["upload_id"], "pn_id": pn_id, "source": "phone"},
    )


def counts(database):
    with database.sessions() as session:
        return [
            session.scalar(select(func.count()).select_from(model))
            for model in (PN, SKU, Image, AgentJob, AuditLog, UploadSession)
        ]


@pytest.mark.parametrize(
    ("image_format", "content_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")],
)
def test_remote_image_url_reaches_vision_and_ticket_remains_available_for_phone_registration(
    login_client, storage, vision, postgres_database, image_format, content_type
):
    client = login_client("staff")
    pn = product(client)
    data = picture(image_format)
    signed = stage(client, storage, data, content_type)
    vision.result = VisionResult(candidates=[VisionCandidate("existing–pn", 0.9)])
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    assert len(vision.calls) == 1
    assert isinstance(vision.calls[0][0], str)
    assert vision.calls[0][0].startswith("http://testserver/fake-storage/file?")
    assert "vision%2F" in vision.calls[0][0]
    assert vision.calls[0][1] == "image/jpeg"
    assert response.json() == {
        "item_category": None,
        "category_confidence": None,
        "candidates": [
            {
                "raw_pn": "existing–pn",
                "pn_norm": "EXISTING-PN",
                "confidence": 0.9,
                "match_type": "exact",
                "category_consistency": None,
                "pn": {
                    "id": pn["id"],
                    "pn_display": "EXISTING-PN",
                    "pn_norm": "EXISTING-PN",
                    "brand": "",
                    "category_major": "",
                },
            }
        ]
    }
    assert counts(postgres_database) == before
    with postgres_database.sessions() as session:
        uploaded = session.get(UploadSession, UUID(signed["upload_id"]))
        assert uploaded.consumed_image_id is None
        assert uploaded.consumed_at is None
    assert storage.objects[signed["fields"]["key"]] == data
    registered = register(client, signed, pn["id"])
    assert registered.status_code == 201, registered.text
    assert registered.json()["image"]["source"] == "phone"


def test_candidates_deduplicate_by_normalized_pn_and_rank_existing_before_confidence(
    login_client, storage, vision
):
    client = login_client()
    first = product(client, "H200-SAS", brand="新华三", category_major="存储")
    spaced = product(client, "AB 12")
    vision.result = VisionResult(
        candidates=[
            VisionCandidate("UNKNOWN", 0.99),
            VisionCandidate("h200–sas", 0.2),
            VisionCandidate("TIE-FIRST", 0.8),
            VisionCandidate("H200−SAS", 0.8),
            VisionCandidate("ab\u00a0 12", 0.4),
            VisionCandidate("TIE-SECOND", 0.8),
            VisionCandidate("h200-sas", 0.8),
            VisionCandidate("AB12", 0.9),
            VisionCandidate("H200", 0.95),
        ],
        provider="private-provider",
        model="private-model",
        request_id="private-request",
        usage={"total_tokens": 100},
    )
    response = recognize(client, stage(client, storage))
    assert response.status_code == 200, response.text
    candidates = response.json()["candidates"]
    assert [item["pn_norm"] for item in candidates] == [
        "H200-SAS",
        "AB 12",
        "UNKNOWN",
        "H200",
        "AB12",
        "TIE-FIRST",
        "TIE-SECOND",
    ]
    assert candidates[0]["raw_pn"] == "H200−SAS"
    assert candidates[0]["confidence"] == 0.8
    assert candidates[0]["pn"]["id"] == first["id"]
    assert candidates[1]["pn"]["id"] == spaced["id"]
    assert all(item["pn"] is None for item in candidates[2:])
    assert "private-" not in response.text
    assert "total_tokens" not in response.text


def test_similar_existing_products_leave_raw_new_option_and_do_not_consume_photo(
    login_client, storage, vision, postgres_database
):
    client = login_client()
    preferred = product(client, "XEON.6248R")
    similar = product(client, "XEON.6240R")
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=[VisionCandidate("6248r", 0.9)])
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    candidates = response.json()["candidates"]
    assert [item["pn"]["id"] for item in candidates if item["pn"]] == [
        preferred["id"], similar["id"]
    ]
    assert [item["match_type"] for item in candidates] == ["similar", "similar", "new"]
    assert all(item["raw_pn"] == "6248r" and item["pn_norm"] == "6248R" for item in candidates)
    assert candidates[-1]["pn"] is None
    assert counts(postgres_database) == before
    with postgres_database.sessions() as session:
        ticket = session.get(UploadSession, UUID(signed["upload_id"]))
        assert ticket.consumed_image_id is None and ticket.consumed_at is None
        assert session.scalar(select(PN).where(PN.pn_norm == "6248R")) is None


def test_recognition_passes_catalog_categories_and_returns_item_category(
    login_client, storage, vision
):
    client = login_client()
    product(client, "HUC101812CS4204", category_major="硬盘")
    product(client, "XEON.6248R", category_major="处理器")
    signed = stage(client, storage)
    vision.result = VisionResult(
        candidates=[VisionCandidate("HUC101812CS4204", 0.9)],
        item_category="硬盘",
        category_confidence=0.85,
    )
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    # 库内实际出现的规范大类进入同一次视觉调用；数量并列时按名称稳定排序。
    assert vision.calls[0][2] == ("处理器", "硬盘")
    payload = response.json()
    assert payload["item_category"] == "硬盘"
    assert payload["category_confidence"] == 0.85
    assert payload["candidates"][0]["match_type"] == "exact"
    assert payload["candidates"][0]["category_consistency"] == "consistent"


def test_success_timing_log_records_phases_without_url_or_pn_text(
    login_client, storage, vision, caplog
):
    """成功识别输出分阶段耗时；日志不得带出 URL、存储键或响应体里的 PN 文本。"""
    import logging

    client = login_client()
    product(client, "EXISTING-PN", category_major="硬盘")
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=[VisionCandidate("existing–pn", 0.9)])
    with caplog.at_level(logging.INFO, logger="app.api.recognize"):
        response = recognize(client, signed)
    assert response.status_code == 200, response.text
    timings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "app.api.recognize" and "recognize.timing" in record.getMessage()
    ]
    assert len(timings) == 1
    message = timings[0]
    for field in (
        "prepare_ms=",
        "cloud_ms=",
        "model_ms=",
        "match_ms=",
        "persist_ms=",
        "candidates=",
        "category_count=",
    ):
        assert field in message
    for forbidden in (
        "http", "fake-storage", "vision%2F", "EXISTING", "existing–pn", "categories="
    ):
        assert forbidden not in message
    # 失败路径不打这条耗时日志；caplog 记录跨 at_level 累积，仍应只有一条。
    vision.error = VisionUnavailable()
    with caplog.at_level(logging.INFO, logger="app.api.recognize"):
        assert recognize(client, signed).status_code == 503
    timings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "app.api.recognize" and "recognize.timing" in record.getMessage()
    ]
    assert len(timings) == 1


def test_recognition_match_ms_excludes_ticket_recheck_and_commit(
    login_client, storage, vision, monkeypatch, caplog
):
    """假时钟证明票据复核及两次提交只计入 persist_ms，匹配单独计时。"""
    import logging

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.api import recognize as recognize_module

    client = login_client()
    product(client, "EXISTING-PN", category_major="硬盘")
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=[VisionCandidate("existing–pn", 0.9)])
    elapsed_ms = 0
    phases = []

    def advance(phase, milliseconds):
        nonlocal elapsed_ms
        elapsed_ms += milliseconds
        phases.append(phase)

    def timed(original, phase, milliseconds):
        def wrapped(*args, **kwargs):
            result = original(*args, **kwargs)
            advance(phase, milliseconds)
            return result

        return wrapped

    monkeypatch.setattr(recognize_module, "perf_counter", lambda: elapsed_ms / 1000)
    monkeypatch.setattr(
        recognize_module,
        "_ticket_snapshot",
        timed(recognize_module._ticket_snapshot, "snapshot", 40),
    )
    monkeypatch.setattr(
        recognize_module,
        "match_recognized_candidates",
        timed(recognize_module.match_recognized_candidates, "match", 25),
    )

    def committed(_session):
        advance("commit", 70)

    event.listen(Session, "after_commit", committed)
    try:
        with caplog.at_level(logging.INFO, logger="app.api.recognize"):
            assert recognize(client, signed).status_code == 200
    finally:
        event.remove(Session, "after_commit", committed)

    message = next(
        record.getMessage()
        for record in caplog.records
        if record.name == "app.api.recognize" and "recognize.timing" in record.getMessage()
    )
    fields = dict(part.split("=", 1) for part in message.split()[1:])
    assert phases[-4:] == ["commit", "snapshot", "match", "commit"]
    assert float(fields["match_ms"]) == 25
    # 票据复核内的短事务提交 + 复核本身 + 匹配后最终提交。
    assert float(fields["persist_ms"]) == 70 + 40 + 70


def test_invalid_category_confidence_degrades_to_no_category(
    login_client, storage, vision
):
    client = login_client()
    product(client, "EXISTING-PN")
    signed = stage(client, storage)
    # 置信度越界（>1）按无品类处理，不连累候选本身。
    vision.result = VisionResult(
        candidates=[VisionCandidate("existing–pn", 0.9)],
        item_category="硬盘",
        category_confidence=1.5,
    )
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["item_category"] is None
    assert payload["category_confidence"] is None
    assert payload["candidates"][0]["match_type"] == "exact"
    assert payload["candidates"][0]["category_consistency"] is None


def test_trusted_item_category_excludes_mismatched_similar_via_api(
    login_client, storage, vision, postgres_database
):
    client = login_client()
    cpu = product(client, "XEON.6248R", category_major="处理器")
    signed = stage(client, storage)
    vision.result = VisionResult(
        candidates=[VisionCandidate("6248r", 0.9)],
        item_category="硬盘",
        category_confidence=0.9,
    )
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["item_category"] == "硬盘"
    # 品类不符的近似不再与正确候选平级出现；原识别值保留为新 PN。
    assert [item["match_type"] for item in payload["candidates"]] == ["new"]
    assert payload["candidates"][0]["pn_norm"] == "6248R"
    assert counts(postgres_database) == before
    assert cpu["pn_display"] == "XEON.6248R"


@pytest.mark.parametrize("candidate_count", [0, 10])
def test_empty_or_ten_candidates_are_valid_and_do_not_create_records(
    login_client, storage, vision, postgres_database, candidate_count
):
    client = login_client()
    signed = stage(client, storage)
    vision.result = VisionResult(
        candidates=[VisionCandidate(f"UNKNOWN-{index}", 0.5) for index in range(candidate_count)]
    )
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == 200, response.text
    assert [item["pn_norm"] for item in response.json()["candidates"]] == [
        f"UNKNOWN-{index}" for index in range(candidate_count)
    ]
    assert all(item["pn"] is None for item in response.json()["candidates"])
    assert counts(postgres_database) == before


def test_recognition_requires_login_and_csrf(client, login_client, storage, vision):
    assert recognize(client, {"upload_id": str(uuid4())}).status_code == 401
    authenticated = login_client()
    signed = stage(authenticated, storage)
    token = authenticated.headers.pop("X-CSRF-Token")
    assert recognize(authenticated, signed).status_code == 403
    authenticated.headers["X-CSRF-Token"] = "invalid"
    assert recognize(authenticated, signed).status_code == 403
    assert vision.calls == []
    authenticated.headers["X-CSRF-Token"] = token
    assert recognize(authenticated, signed).status_code == 200


@pytest.mark.parametrize("state", ["unknown", "wrong_owner", "expired", "consumed"])
def test_unusable_upload_ticket_is_rejected_before_calling_vision(
    login_client, storage, vision, postgres_database, state
):
    owner = login_client()
    signed = stage(owner, storage)
    caller = owner
    if state == "unknown":
        signed = {"upload_id": str(uuid4())}
    elif state == "wrong_owner":
        caller = login_client("staff")
    elif state == "expired":
        with postgres_database.sessions() as session:
            session.get(UploadSession, UUID(signed["upload_id"])).expires_at = datetime.now(
                UTC
            ) - timedelta(seconds=1)
            session.commit()
    else:
        pn = product(owner)
        assert register(owner, signed, pn["id"]).status_code == 201
    before = counts(postgres_database)
    response = recognize(caller, signed)
    assert (
        response.status_code
        == {"unknown": 404, "wrong_owner": 403, "expired": 410, "consumed": 409}[state]
    )
    assert vision.calls == []
    assert counts(postgres_database) == before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"upload_id": "not-a-uuid"},
        {"upload_id": None},
        {"upload_id": str(uuid4()), "prompt": "untrusted extra prompt"},
    ],
)
def test_invalid_recognition_input_is_rejected(login_client, vision, payload):
    assert login_client().post(RECOGNIZE_URL, json=payload).status_code == 422
    assert vision.calls == []


@pytest.mark.parametrize("case", ["missing", "bytes", "mime", "invalid", "oversize"])
def test_unverified_image_is_rejected_before_vision_and_without_writes(
    login_client, storage, vision, postgres_database, case
):
    client = login_client()
    signed = ticket(client, picture())
    if case == "bytes":
        storage.put_if_absent(signed["fields"]["key"], picture() + b"x", "image/png")
    elif case == "mime":
        data = picture("JPEG")
        signed = ticket(client, data)
        storage.put_if_absent(signed["fields"]["key"], data, "image/png")
    elif case == "invalid":
        data = b"not a real photo"
        signed = ticket(client, data)
        storage.put_if_absent(signed["fields"]["key"], data, "image/png")
    elif case == "oversize":
        storage.put_if_absent(signed["fields"]["key"], b"x" * (MAX_BYTES + 1), "image/png")
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == {"missing": 409, "oversize": 413}.get(case, 422)
    assert vision.calls == []
    assert counts(postgres_database) == before


@pytest.mark.parametrize(
    ("error_type", "status"),
    [
        (VisionNotConfigured, 503),
        (VisionUnavailable, 503),
        (VisionAuthenticationFailed, 503),
        (VisionBalanceInsufficient, 503),
        (VisionBusy, 429),
        (VisionTimeout, 504),
        (VisionInvalidResponse, 502),
    ],
)
def test_provider_failures_have_public_status_and_leave_ticket_retryable(
    login_client, storage, vision, postgres_database, error_type, status
):
    client = login_client()
    signed = stage(client, storage)
    vision.error = error_type()
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == status, response.text
    if error_type is VisionBusy:
        assert response.headers["retry-after"] == "1"
    if error_type in {VisionAuthenticationFailed, VisionBalanceInsufficient}:
        assert response.json()["detail"] == error_type.message
        # 上游账号失败不能伪装为员工会话401/403，使正常登录失效。
        assert client.get("/api/auth/me").status_code == 200
    assert counts(postgres_database) == before
    with postgres_database.sessions() as session:
        assert session.get(UploadSession, UUID(signed["upload_id"])).consumed_image_id is None
    vision.error = None
    assert recognize(client, signed).status_code == 200


@pytest.mark.parametrize(
    "candidates",
    [
        [VisionCandidate("TOO-MANY", 0.5)] * 11,
        [VisionCandidate(" \t ", 0.5)],
        [VisionCandidate("a" * 257, 0.5)],
        [VisionCandidate("ß" * 129, 0.5)],
        [VisionCandidate("PN", True)],
        [VisionCandidate("PN", float("nan"))],
        [VisionCandidate("PN", -0.01)],
        [VisionCandidate("PN", 1.01)],
    ],
)
def test_invalid_adapter_candidates_are_502_without_partial_records(
    login_client, storage, vision, postgres_database, candidates
):
    client = login_client()
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=candidates)
    before = counts(postgres_database)
    response = recognize(client, signed)
    assert response.status_code == 502, response.text
    assert counts(postgres_database) == before


def test_waiting_for_async_vision_releases_database_and_allows_current_pn_lookup(
    login_client, storage, vision, postgres_database
):
    client = login_client()
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=[VisionCandidate("LATE-PN", 0.9)])
    vision.release.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(recognize, client, signed)
        try:
            assert vision.entered.wait(timeout=2), "请求未进入异步模型"
            assert postgres_database.engine.pool.checkedout() == 0
            created = pool.submit(product, client, "LATE-PN").result(timeout=2)
            assert not vision.release.is_set()
        finally:
            vision.release.set()
        response = pending.result(timeout=3)
    assert response.status_code == 200, response.text
    assert response.json()["candidates"][0]["pn"]["id"] == created["id"]


@pytest.mark.parametrize("state", ["expired", "consumed"])
def test_ticket_is_rechecked_after_async_vision_without_changing_gallery(
    login_client, storage, vision, postgres_database, state
):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage)
    vision.result = VisionResult(candidates=[VisionCandidate("MUST-NOT-CREATE", 0.99)])
    vision.release.clear()

    def expire():
        with postgres_database.sessions() as session:
            session.get(UploadSession, UUID(signed["upload_id"])).expires_at = datetime.now(
                UTC
            ) - timedelta(seconds=1)
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(recognize, client, signed)
        try:
            assert vision.entered.wait(timeout=2), "请求未进入异步模型"
            if state == "expired":
                pool.submit(expire).result(timeout=2)
            else:
                registered = pool.submit(register, client, signed, pn["id"]).result(timeout=2)
                assert registered.status_code == 201, registered.text
            after_external_change = counts(postgres_database)
        finally:
            vision.release.set()
        response = pending.result(timeout=3)
    assert response.status_code == {"expired": 410, "consumed": 409}[state]
    assert counts(postgres_database) == after_external_change
    detail = client.get(f"/api/pn/{pn['id']}").json()
    assert detail["gallery_revision"] == (1 if state == "consumed" else 0)
    assert len(detail["images"]) == (1 if state == "consumed" else 0)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 1


def test_two_waiting_model_requests_reject_third_and_then_release_capacity(
    login_client, storage, vision
):
    client = login_client()
    signed = [stage(client, storage) for _ in range(3)]
    vision.release.clear()
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(recognize, client, item) for item in signed[:2]]
        try:
            assert vision.two_entered.wait(timeout=2), "两个模型请求未并发进入"
            busy = pool.submit(recognize, client, signed[2]).result(timeout=2)
            assert busy.status_code == 429, busy.text
            assert busy.headers["retry-after"] == "1"
            assert len(vision.calls) == 2
        finally:
            vision.release.set()
        assert [future.result(timeout=3).status_code for future in pending] == [200, 200]
    assert recognize(client, signed[2]).status_code == 200
    assert len(vision.calls) == 3


def test_recognition_limit_also_covers_storage_before_model_without_holding_db_connection(
    login_client, storage, vision, postgres_database, monkeypatch
):
    client = login_client()
    signed = [stage(client, storage) for _ in range(3)]
    entered, release, lock = Event(), Event(), Lock()
    calls = 0
    original_read = storage.read_limited

    def slow_read(key, max_bytes, **kwargs):
        nonlocal calls
        with lock:
            calls += 1
            if calls == 2:
                entered.set()
        if not release.wait(timeout=5):
            raise AssertionError("测试未及时释放图片读取")
        return original_read(key, max_bytes, **kwargs)

    monkeypatch.setattr(storage, "read_limited", slow_read)
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(recognize, client, item) for item in signed[:2]]
        try:
            assert entered.wait(timeout=2), "两个图片读取请求未并发进入"
            assert postgres_database.engine.pool.checkedout() == 0
            busy = pool.submit(recognize, client, signed[2]).result(timeout=2)
            assert busy.status_code == 429, busy.text
            assert busy.headers["retry-after"] == "1"
            assert calls == 2
            assert vision.calls == []
        finally:
            release.set()
        assert [future.result(timeout=3).status_code for future in pending] == [200, 200]
    assert recognize(client, signed[2]).status_code == 200
    # 原图校验和识别副本都在云替身读取，应用端只收元数据与 URL。
    assert calls == 6


def test_recognition_application_never_reads_or_uploads_image_bytes(
    login_client, storage, vision, test_app
):
    class ControlOnlyStorage:
        def __getattr__(self, name):
            if name in {"read_limited", "put_if_absent", "copy_if_absent"}:
                raise AssertionError("应用识别路径不得接触图片字节")
            return getattr(storage, name)

    client = login_client()
    signed = stage(client, storage)
    test_app.state.storage = ControlOnlyStorage()
    assert recognize(client, signed).status_code == 200
    assert len(vision.calls) == 1
    assert isinstance(vision.calls[0][0], str)
    assert "expires_in=120" in vision.calls[0][0]
