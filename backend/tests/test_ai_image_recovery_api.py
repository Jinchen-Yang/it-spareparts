"""恢复错误对员工可见，但不能泄漏对象键、取证资料或底层异常。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.agent_schemas import ResearchHistoryResponse
from app.ai_image_recovery_models import AiImageRecovery
from app.models import Image
from app.services.ai_image_recovery import RECOVERY_MESSAGES, public_recovery_status


def add_recovery(session, pn_id, index, *, status="failed", code="missing_reservation_evidence"):
    image = Image(
        pn_id=pn_id,
        file_no=index + 1,
        filename=f"test_{index}.png",
        oss_key=f"img/{pn_id}/private-source-{index}.png",
        width=1,
        height=1,
        bytes=1,
        content_type="image/png",
        sha256=f"{index:064x}",
        source="crawl",
        status="processing",
        source_url="https://private-business.example/image.png",
    )
    session.add(image)
    session.flush()
    row = AiImageRecovery(
        image_id=image.id,
        pn_id=pn_id,
        status=status,
        attempts=1,
        error_code=code,
        updated_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=index),
        evidence={
            "source_url": "https://private-business.example",
            "staging_key": "uploads/private-source",
            "secret": "raw-error-private-secret",
        },
    )
    session.add(row)
    return image.id


def test_history_includes_unlinked_recovery_failure_without_private_evidence(
    login_client, postgres_database, client
):
    auth = login_client()
    pn_id = UUID(auth.post("/api/pn", json={"pn_display": "RECOVERY-API"}).json()["id"])
    other_id = UUID(auth.post("/api/pn", json={"pn_display": "OTHER-RECOVERY"}).json()["id"])
    with postgres_database.sessions.begin() as session:
        image_id = add_recovery(session, pn_id, 0)
        add_recovery(session, other_id, 0)
    response = auth.get(f"/api/pn/{pn_id}/runs")
    assert response.status_code == 200
    body = response.json()
    assert body["runs"] == []  # 没有可信的run关联也必须可见。
    assert body["image_recoveries"] == [
        {
            "image_id": str(image_id),
            "status": "failed",
            "attempts": 1,
            "error_code": "missing_reservation_evidence",
            "message": "缺少原图预留记录，请人工核查。",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    ]
    assert "private" not in response.text
    assert "staging_key" not in response.text and "evidence" not in response.text.replace(
        "missing_reservation_evidence", ""
    )
    assert client.get(f"/api/pn/{pn_id}/runs").status_code == 401


def test_history_returns_latest_100_and_sanitizes_unknown_error(login_client, postgres_database):
    auth = login_client()
    pn_id = UUID(auth.post("/api/pn", json={"pn_display": "RECOVERY-LIMIT"}).json()["id"])
    with postgres_database.sessions.begin() as session:
        ids = [
            add_recovery(session, pn_id, index, code="https://private-error.example?secret=raw")
            for index in range(101)
        ]
    response = auth.get(f"/api/pn/{pn_id}/runs?limit=1")
    rows = response.json()["image_recoveries"]
    assert len(rows) == 100
    assert rows[0]["image_id"] == str(ids[-1]) and rows[-1]["image_id"] == str(ids[1])
    assert {entry["error_code"] for entry in rows} == {"recovery_failed"}
    assert "private-error" not in response.text and "secret" not in response.text


@pytest.mark.parametrize(
    "stored,public",
    [
        ("pending", "pending"),
        ("running", "running"),
        ("waiting_cloud", "pending"),
        ("recovered", "done"),
        ("failed", "failed"),
        ("skipped", "skipped"),
    ],
)
def test_public_status_is_stable_and_never_passes_private_fields(stored, public):
    row = SimpleNamespace(
        image_id=uuid4(),
        status=stored,
        attempts=0,
        error_code="cloud_paused" if stored == "waiting_cloud" else None,
        updated_at=datetime.now(UTC),
        evidence={"private": "secret"},
    )
    value = public_recovery_status(row)
    assert value["status"] == public and "evidence" not in value
    if stored == "waiting_cloud":
        assert value["message"] == "云图片服务已暂停，恢复后会自动继续。"
    elif public == "done":
        assert value["message"] == "原图已恢复到候选区，待人工确认。"


def test_history_field_defaults_to_empty_and_exhausted_retry_does_not_promise_more():
    assert ResearchHistoryResponse(latest_job=None, runs=[], threshold=0.7).image_recoveries == []
    row = SimpleNamespace(
        image_id=uuid4(),
        status="failed",
        attempts=3,
        error_code="cloud_operation_failed",
        updated_at=datetime.now(UTC),
    )
    assert public_recovery_status(row)["message"] == RECOVERY_MESSAGES["retry_exhausted"]
