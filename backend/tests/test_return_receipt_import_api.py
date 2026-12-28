"""HTTP gates, durable rejection audit, atomic recovery and real concurrency."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from time import monotonic, sleep

import pytest
from app import config
from app.api import maintenance_return_receipt_import as api
from app.db import SessionLocal
from app.models.dimensions import DimPart
from app.models.system import SysAuditLog, SysImportBatch, SysRawFile
from app.services import maintenance_doc_import as legacy
from app.services import maintenance_workbook_state
from psycopg.errors import LockNotAvailable
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

from tests.test_maintenance_return_receipts_api import _client
from tests.test_return_receipt_import import (
    Audit,
    Batch,
    Receipt,
    apply,
    imports,
    ledger,
    preview,
    workbook,
)
from tests.test_return_receipt_import import project as project

BASE = "/api/maintenance/doc-imports/return-receipts/jobs"


def client(db, username="tester", **kwargs):
    client = _client(db, username=username, **kwargs)
    client.app.include_router(api.router, prefix="/api")
    return client


def upload(client, data=None, key="upload-api-key"):
    response = client.post(
        BASE,
        files={"file": ("test.xlsx", data or workbook())},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return response.json()["batch_id"]


def payload(client, batch_id):
    response = client.get(f"{BASE}/{batch_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready", body
    return {"plan_hash": body["plan_hash"], "preview_token": body["preview_token"]}


def test_http_standard_job_apply_and_archive_path_is_private(db, project):
    c = client(db)
    batch_id = upload(c)
    body = payload(c, batch_id)
    response = c.get(f"{BASE}/{batch_id}")
    assert "storage_path" not in response.text
    assert response.json()["rows_total"] == 1
    response = c.post(f"{BASE}/{batch_id}/apply", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["applied_lines"] == 1
    assert c.post(f"{BASE}/{batch_id}/apply", json=body).status_code == 409


def test_upload_staging_failure_logs_archive_failed_without_creating_job(
    db, tmp_path, monkeypatch
):
    c = client(db)
    events = []

    def capture_access(_ctx, action, _resource, details):
        events.append((action, details["code"]))

    monkeypatch.setattr(api, "record_access_log", capture_access)
    # 用普通文件占住目录路径，让真实的外层暂存目录创建失败。
    blocked = tmp_path / "raw"
    blocked.write_bytes(b"occupied")
    monkeypatch.setattr(config.get_settings(), "raw_file_dir", str(blocked))
    response = c.post(
        BASE,
        files={"file": ("test.xlsx", workbook())},
        headers={"Idempotency-Key": "upload-staging-failed"},
    )
    assert response.status_code == 500, response.text
    # ReceiptAuditRoute 统一隐藏 500 的内部原因，只有 _error 记录归档失败码。
    assert response.json() == {"detail": "返还台账操作失败，请稍后重试"}
    assert events == [("return_receipt_import_denied", "archive_failed")]
    for model in (Batch, SysImportBatch, SysRawFile, Receipt):
        assert db.scalar(select(func.count()).select_from(model)) == 0


def test_owner_gate_and_request_validation_are_durably_audited(
    db, project, monkeypatch
):
    monkeypatch.setattr(config, "ENABLE_ACCESS_LOG", False)
    c = client(db)
    batch_id = upload(c)
    other = client(db, username="other")
    denied = other.get(f"{BASE}/{batch_id}")
    assert denied.status_code == 403
    assert "rows" not in denied.json()
    assert c.post(f"{BASE}/{batch_id}/apply", json={}).status_code == 422
    db.expire_all()
    failures = list(
        db.scalars(
            select(SysAuditLog).where(
                SysAuditLog.entity_type == "return_receipt_attempt"
            )
        )
    )
    assert {row.after_json["status_code"] for row in failures} == {403, 422}
    assert "preview_token" not in str([row.after_json for row in failures])


def test_http_possible_manual_duplicate_requires_its_own_confirmation(db, project):
    ledger.register_receipt(
        db,
        project_id=project.project_id,
        pn="MEMORY",
        qty=2,
        occurred_at=datetime(2026, 9, 11, 17, tzinfo=UTC),
        operated_by="tester",
    )
    db.commit()
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    job = c.get(f"{BASE}/{batch_id}").json()
    assert job["possible_duplicates_count"] == 1
    assert len(job["rows"][0]["possible_duplicates"]) == 1
    refused = c.post(f"{BASE}/{batch_id}/apply", json=frozen)
    assert refused.status_code == 422, refused.text
    assert (
        refused.json()["detail"]["code"] == "possible_duplicate_confirmation_required"
    )
    assert c.get(f"{BASE}/{batch_id}").json()["status"] == "ready"
    invalid = c.post(
        f"{BASE}/{batch_id}/apply",
        json={**frozen, "confirm_possible_duplicates": "false"},
    )
    assert invalid.status_code == 422
    applied = c.post(
        f"{BASE}/{batch_id}/apply",
        json={**frozen, "confirm_possible_duplicates": True},
    )
    assert applied.status_code == 200, applied.text
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Receipt)) == 2


def test_formal_route_uses_boss_gate_and_works_with_beta_disabled(
    db, project, monkeypatch
):
    settings = config.get_settings()
    monkeypatch.setattr(settings, "maintenance_beta_enabled", False)
    c = client(db)
    batch_id = upload(c)
    assert c.get(f"{BASE}/{batch_id}").status_code == 200
    monkeypatch.setattr(settings, "maintenance_boss_dashboard_enabled", False)
    assert c.get(f"{BASE}/{batch_id}").status_code == 404


def test_stale_http_apply_has_failed_state_and_can_retry(db, project):
    c = client(db)
    first = upload(c)
    assert c.post(f"{BASE}/{first}/apply", json=payload(c, first)).status_code == 200
    second = upload(c, workbook(qty="3"), "upload-second-key")
    frozen = payload(c, second)
    db.expire_all()
    row = db.scalar(select(Receipt))
    ledger.update_receipt(
        db,
        receipt_id=row.rkd_line_id,
        expected_version=1,
        updates={"qty": 8},
        reason="manual",
        operated_by="tester",
    )
    db.commit()
    response = c.post(
        f"{BASE}/{second}/apply",
        json={**frozen, "confirm_changes": True, "reason": "source correction"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "stale_preview"
    assert c.get(f"{BASE}/{second}").json()["status"] == "failed"
    assert c.post(f"{BASE}/{second}/retry").status_code == 202
    assert c.get(f"{BASE}/{second}").json()["status"] == "ready"


@pytest.mark.parametrize(
    ("code", "status"),
    [("stale_preview", 409), ("apply_failed", 500)],
)
@pytest.mark.parametrize("successor", ["retry", "same_plan", "generation_only", "applied"])
def test_apply_failure_preserves_successor_after_rollback(
    db, project, monkeypatch, code, status, successor
):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    original_apply = imports.apply
    expected = {}

    def finish_successor(session, transaction):
        # Run between the failed request releasing its locks and recording failure.
        with SessionLocal() as writer:
            if successor == "applied":
                original_apply(writer, batch_id, "tester", **frozen)
            elif successor == "retry":
                queued = imports.control(writer, batch_id, "retry")
                imports.run_job(batch_id, queued.report_json["generation"])
            else:
                # Isolate generation matching from both token and plan matching.
                batch = imports._load(writer, batch_id, lock=True)
                imports._state(batch, generation=batch.report_json["generation"] + 1)
                if successor == "same_plan":
                    imports._state(batch, preview_token="next-generation-token-" * 2)
                writer.commit()
            expected.update(imports._load(writer, batch_id).report_json)

    def fail_apply(request_db, *args, **kwargs):
        event.listen(request_db, "after_soft_rollback", finish_successor, once=True)
        if code == "stale_preview":
            raise imports.ImportError(code, "preview expired")
        raise RuntimeError("simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(imports, "apply", fail_apply)
        response = c.post(f"{BASE}/{batch_id}/apply", json=frozen)
    assert response.status_code == status, response.text
    if status == 500:
        assert response.json()["detail"] == "返还台账操作失败，请稍后重试"
    else:
        assert response.json()["detail"]["code"] == code
    assert imports._load(db, batch_id).report_json == expected
    if successor == "applied":
        assert expected["status"] == "applied"
        assert db.scalar(select(func.count()).select_from(Receipt)) == 1
        return
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert expected["generation"] == 2
    if successor == "generation_only":
        assert expected["preview_token"] == frozen["preview_token"]
    else:
        assert expected["preview_token"] != frozen["preview_token"]
    if successor in ("same_plan", "generation_only"):
        assert expected["plan_hash"] == frozen["plan_hash"]
    current = payload(c, batch_id)
    assert current == {key: expected[key] for key in frozen}
    applied = c.post(f"{BASE}/{batch_id}/apply", json=current)
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied_lines"] == 1


def test_busy_apply_preserves_ready_preview(db, project, monkeypatch):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)

    def busy(*args, **kwargs):
        raise DBAPIError(None, None, LockNotAvailable())

    monkeypatch.setattr(imports, "apply", busy)
    response = c.post(f"{BASE}/{batch_id}/apply", json=frozen)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "repair_part_busy"
    assert payload(c, batch_id) == frozen
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0


def _wait_for_apply_lock(holder, request):
    # pg_locks reads the live wait queue, even within the holder's transaction.
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if request.done():
            response = request.result()
            pytest.fail(f"Apply returned before waiting: {response.status_code} {response.text}")
        if holder.scalar(text("""
            SELECT EXISTS (
                SELECT FROM pg_locks
                WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
            )
        """)):
            return
        sleep(0.01)
    pytest.fail("PostgreSQL did not report apply waiting for the holder")


@pytest.mark.parametrize(
    ("lock", "expire"),
    [("workbook", False), ("workbook", True), ("part", True), ("head", True), ("batch", True)],
)
def test_apply_rechecks_expiry_after_lock_wait(db, project, monkeypatch, lock, expire):
    if lock == "part":
        db.add(DimPart(pn_std="MEMORY"))
        db.commit()
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    report = imports._load(db, batch_id).report_json
    expires_at = datetime.fromisoformat(report["expires_at"])
    expired = Event()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = expires_at + timedelta(seconds=1 if expired.is_set() else -1)
            return instant.astimezone(tz)

    monkeypatch.setattr(imports, "datetime", Clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            if lock == "workbook":
                maintenance_workbook_state.lock_workbook_states(
                    holder, project_ids=[project.project_id]
                )
            elif lock == "batch":
                # Allow SELECT FOR UPDATE but block publishing the applied status.
                holder.execute(text("LOCK TABLE maintenance_doc_import_batch IN SHARE MODE"))
            elif lock == "head":
                # The source head is updated when the ORM flushes the receipt.
                holder.execute(
                    select(imports.Head).where(imports.Head.batch_id == batch_id).with_for_update()
                ).scalar_one()
            else:
                # The part binding is locked after the second batch read.
                holder.execute(
                    select(DimPart.id).where(DimPart.pn_std == "MEMORY").with_for_update()
                ).scalar_one()
            request = pool.submit(c.post, f"{BASE}/{batch_id}/apply", json=frozen)
            _wait_for_apply_lock(holder, request)
            if expire:
                expired.set()
        response = request.result(timeout=10)

    if not expire:
        assert response.status_code == 200, response.text
        assert response.json()["applied_lines"] == 1
        assert db.scalar(select(func.count()).select_from(Receipt)) == 1
        return
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "stale_preview"
    batch = imports._load(db, batch_id)
    assert batch.status == batch.report_json["status"] == "failed"
    assert batch.report_json["error"]["code"] == "stale_preview"
    assert batch.report_json["preview_token"] is None
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert db.scalar(select(func.count()).select_from(Audit)) == 0


@pytest.mark.parametrize("lock", ["apply", "context"])
def test_apply_lock_timeout_keeps_preview_retryable(db, project, lock):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    report = imports._load(db, batch_id).report_json
    path = f"{BASE}/{batch_id}/apply"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            if lock == "apply":
                imports._lock(holder, "return-receipt-import-apply")
            else:
                holder.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": config.DATA_CHANGE_ADVISORY_LOCK_KEY},
                )
            request = pool.submit(c.post, path, json=frozen)
            _wait_for_apply_lock(holder, request)
            # Keep holding through the response, including the old 30s SQL timeout.
            response = request.result(timeout=35)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "repair_part_busy"
    batch = imports._load(db, batch_id)
    assert batch.status == "pending"
    assert batch.report_json["status"] == "ready"
    assert batch.report_json == report
    assert payload(c, batch_id) == frozen
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert db.scalar(select(func.count()).select_from(Audit)) == 0
    retried = c.post(path, json=frozen)
    assert retried.status_code == 200, retried.text
    assert retried.json()["applied_lines"] == 1
    assert db.scalar(select(func.count()).select_from(Receipt)) == 1


def test_expired_apply_preserves_stale_response_when_failure_record_is_busy(db, project):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    batch = imports._load(db, batch_id)
    imports._state(batch, expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    db.commit()
    path = f"{BASE}/{batch_id}/apply"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with SessionLocal.begin() as holder:
            imports._load(holder, batch_id, lock=True)
            request = pool.submit(c.post, path, json=frozen)
            _wait_for_apply_lock(holder, request)
            response = request.result(timeout=35)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "stale_preview"
    assert imports._load(db, batch_id).report_json["status"] == "ready"
    # Reapplying the expired credentials still fails once the holder releases.
    assert c.post(path, json=frozen).status_code == 409
    assert imports._load(db, batch_id).report_json["status"] == "failed"
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert db.scalar(select(func.count()).select_from(Audit)) == 0


def test_non_ascii_token_is_invalid_and_preserves_original_preview(db, project):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    path = f"{BASE}/{batch_id}/apply"
    response = c.post(path, json={**frozen, "preview_token": "错" * 40})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "invalid_token"
    assert payload(c, batch_id) == frozen
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert db.scalar(select(func.count()).select_from(Audit)) == 0
    assert c.post(path, json=frozen).status_code == 200
    assert db.scalar(select(func.count()).select_from(Receipt)) == 1


def test_multi_part_contention_cannot_exhaust_statement_timeout(db, project):
    # Each row lock could wait just under 5s, cumulatively exceeding the 30s
    # SQL deadline. A multi-row binding must fail busy without losing the plan.
    pns = [f"PART{i}" for i in range(7)]
    db.add_all([DimPart(pn_std=pn) for pn in pns])
    db.commit()
    c = client(db)
    data = workbook(pn=pns[0], extra=[
        {"备件明细.备件PN": pn, "备件明细.入库数量": "3", "备件明细.测试结果": "成品",
         "备件明细.数据ID(不可修改)": f"LINE{i}", "备件明细.序号": str(i + 1)}
        for i, pn in enumerate(pns[1:], 1)
    ])
    batch_id = upload(c, data)
    frozen = payload(c, batch_id)
    path = f"{BASE}/{batch_id}/apply"
    with ThreadPoolExecutor(max_workers=1) as pool, ExitStack() as stack:
        holders = []
        for pn in pns:
            holder = stack.enter_context(SessionLocal())
            holder.execute(select(DimPart.id).where(DimPart.pn_std == pn).with_for_update())
            holders.append(holder)
        request = pool.submit(c.post, path, json=frozen)
        for holder in holders:
            try:
                request.result(timeout=4.5)
                break
            except TimeoutError:
                holder.commit()
        response = request.result(timeout=10)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "repair_part_busy"
    assert payload(c, batch_id) == frozen
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    retried = c.post(path, json=frozen)
    assert retried.status_code == 200, retried.text
    assert retried.json()["applied_lines"] == len(pns)


@pytest.mark.parametrize("lock", ["source", "intent"])
def test_correction_repair_batch_lock_preserves_preview(db, project, monkeypatch, lock):
    from app.models.maintenance_cycle import MaintenanceCycleSellIntent
    from app.models.maintenance_repair import MaintenanceRepairRecordSource
    from app.services import maintenance_repair

    part = DimPart(pn_std="MEMORY")
    db.add(part)
    db.commit()
    apply(db, preview(db, workbook(condition="坏品")))
    # Even one receipt can fan out to multiple sources and sell intents.
    for i in range(2):
        maintenance_repair.submit_result(
            db, actor="tester", part_id=part.id, fixed_qty=1, scrap_qty=0,
            idempotency_key=f"repair-before-correction-{i}",
        )
        db.commit()
    c = client(db)
    batch_id = upload(c, workbook(condition="坏品", qty="3"))
    frozen = payload(c, batch_id)
    body = {**frozen, "confirm_changes": True, "reason": "更正数量"}
    path = f"{BASE}/{batch_id}/apply"
    guard = imports._guard_repair_deductions

    def short_budget(session, writes):
        # Simulate a nearly spent statement budget on the last row lock.
        session.execute(text("SET LOCAL statement_timeout = '1s'"))
        guard(session, writes)

    model = MaintenanceRepairRecordSource if lock == "source" else MaintenanceCycleSellIntent
    with SessionLocal.begin() as holder, monkeypatch.context() as patch:
        holder.execute(
            select(model.record_id).order_by(model.record_id.desc()).limit(1).with_for_update()
        ).scalar_one()
        patch.setattr(imports, "_guard_repair_deductions", short_budget)
        response = c.post(path, json=body)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "repair_part_busy"
    assert payload(c, batch_id) == frozen
    assert db.scalar(select(Receipt.qty)) == 2
    retried = c.post(path, json=body)
    assert retried.status_code == 200, retried.text
    assert retried.json()["applied_lines"] == 1
    assert db.scalar(select(Receipt.qty)) == 3


def test_apply_statement_timeout_is_not_lock_busy(db, project, monkeypatch):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    states = []

    def slow_plan(session, *args, **kwargs):
        session.execute(text("SET LOCAL statement_timeout = '100ms'"))
        try:
            session.execute(text("SELECT pg_sleep(1)"))
        except DBAPIError as exc:
            states.append(exc.orig.sqlstate)
            raise

    monkeypatch.setattr(imports, "build_plan", slow_plan)
    response = c.post(f"{BASE}/{batch_id}/apply", json=frozen)
    assert states == ["57014"]
    assert response.status_code == 500, response.text
    batch = imports._load(db, batch_id)
    assert batch.status == batch.report_json["status"] == "failed"
    assert batch.report_json["error"]["code"] == "apply_failed"
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0


def test_mid_apply_exception_rolls_back_entire_batch_and_fails_job(
    db, project, monkeypatch
):
    c = client(db)
    batch_id = upload(
        c,
        workbook(
            extra=[
                {
                    "备件明细.备件PN": "DISK",
                    "备件明细.入库数量": "3",
                    "备件明细.数据ID(不可修改)": "SECOND",
                    "备件明细.序号": "2",
                }
            ]
        ),
    )
    frozen = payload(c, batch_id)
    original = ledger._audit
    calls = []

    def failing_audit(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("simulated write failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(ledger, "_audit", failing_audit)
    assert c.post(f"{BASE}/{batch_id}/apply", json=frozen).status_code == 500
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0
    assert c.get(f"{BASE}/{batch_id}").json()["status"] == "failed"


def test_tampered_archive_is_nonterminal_and_writes_nothing(db, project):
    c = client(db)
    batch_id = upload(c)
    frozen = payload(c, batch_id)
    db.expire_all()
    batch = db.get(Batch, batch_id)
    Path(batch.report_json["storage_path"]).write_bytes(b"corrupt")
    response = c.post(f"{BASE}/{batch_id}/apply", json=frozen)
    assert response.status_code == 500
    assert c.get(f"{BASE}/{batch_id}").json()["status"] == "ready"
    assert db.scalar(select(func.count()).select_from(Receipt)) == 0


def test_parallel_distinct_previews_create_same_source_at_most_once(db, project):
    batches = [preview(db, workbook()) for _ in range(2)]
    frozen = [
        (b.batch_id, b.report_json["plan_hash"], b.report_json["preview_token"])
        for b in batches
    ]
    db.commit()
    barrier = Barrier(2)

    def worker(item):
        with SessionLocal() as session:
            barrier.wait(timeout=5)
            try:
                imports.apply(
                    session, item[0], "tester", plan_hash=item[1], preview_token=item[2]
                )
                return "applied"
            except imports.ImportError as exc:
                session.rollback()
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(worker, frozen))
    assert sorted(outcomes) == ["applied", "stale_preview"]
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Receipt)) == 1


def test_cancelling_running_worker_prevents_late_ready_state(db, project, monkeypatch):
    batch, _ = imports.enqueue(
        db, workbook(), "test.xlsx", "tester", "cancel-running-key"
    )
    batch_id = batch.batch_id
    entered, release = Event(), Event()
    original = imports.parse_standard

    def pause(data):
        entered.set()
        assert release.wait(timeout=10)
        return original(data)

    monkeypatch.setattr(imports, "parse_standard", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(imports.run_job, batch_id, 1)
        assert entered.wait(timeout=5)
        imports.control(db, batch_id, "cancel")
        release.set()
        future.result(timeout=10)
    db.expire_all()
    assert imports._load(db, batch_id).report_json["status"] == "cancelled"


def test_abandoned_worker_lease_can_be_retried(db, project):
    batch, _ = imports.enqueue(db, workbook(), "test.xlsx", "tester", "abandoned-key")
    imports._state(
        batch,
        status="processing",
        started_at=(datetime.now(UTC) - timedelta(minutes=20)).isoformat(),
    )
    db.commit()
    batch = imports.control(db, batch.batch_id, "retry")
    imports.run_job(batch.batch_id, batch.report_json["generation"])
    assert imports._load(db, batch.batch_id).report_json["status"] == "ready"


def test_legacy_apply_cannot_bypass_token_or_duplicate_native_facts(db, project):
    batch = preview(db, workbook(condition="坏品"))
    with pytest.raises(legacy.DocBatchError, match="专用"):
        legacy.apply_batch(db, batch.batch_id, "tester")
    db.rollback()
    apply(db, batch)
    parsed = legacy.parse_doc_workbook(
        "rkd_inbound", workbook(condition="坏品"), "legacy.xlsx"
    )
    legacy_id = legacy.store_preview(db, parsed, "tester", idempotency_key="legacy-key")
    with pytest.raises(legacy.DocBatchError):
        legacy.apply_batch(db, legacy_id, "tester")
    assert db.scalar(select(func.count()).select_from(Receipt)) == 1
