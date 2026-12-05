"""批量清单、真实进程死亡、租约篡先、后置重算及 GC 的持久化回归。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from app.api import imports
from app.auth import hash_password
from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY, get_settings
from app.db import SessionLocal, engine
from app.main import app
from app.models.inventory import Inventory
from app.models.system import SysImportBatch, SysImportJob, SysImportJobFile, SysRawFile, SysUser
from app.services import import_job_queue, raw_archive_gc
from tests.conftest import _alembic_cfg
from tests.import_job_helpers import drain_job


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "raw_file_dir", str(tmp_path / "raw"))
    monkeypatch.setenv("RAW_FILE_DIR", str(tmp_path / "raw"))
    db.add(SysUser(username="resume-test", role="admin", password_hash=hash_password("resume-test-pw")))
    db.commit()
    client = TestClient(app)
    login = client.post("/api/auth/login", json={"username": "resume-test", "password": "resume-test-pw"})
    assert login.status_code == 200, login.text
    client.headers.update({"Authorization": f"Bearer {login.json()['token']}"})
    return client


def _inventory(number):
    book = Workbook()
    sheet = book.active
    sheet.append(["产品库存ID", "产品名称(PN)", "库存数量", "仓库"])
    sheet.append([f"INV-{number}", f"PN-{number}", number * 3, "总仓"])
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def _upload(client, *payloads):
    response = client.post("/api/import/upload-batch?mode=upsert", files=[
        ("files", (f"{n}.xlsx", payload, "application/octet-stream"))
        for n, payload in enumerate(payloads, start=1)
    ])
    assert response.status_code == 200, response.text
    return response.json()["job_id"]


def _expire(db, job_id):
    db.execute(text("UPDATE sys_import_job SET lease_until = now() - interval '1 second' WHERE id=:job"),
               {"job": job_id})
    db.commit()


def _child(source, *args):
    return subprocess.run([sys.executable, "-c", source, *map(str, args)], capture_output=True,
                          text=True, timeout=60, cwd=Path(__file__).resolve().parents[1])


def test_restart_after_dying_during_second_upsert_commits_each_file_once(db, client):
    job_id = _upload(client, _inventory(1), _inventory(2))
    initial = client.get(f"/api/import/jobs/{job_id}").json()
    assert [(f["position"], f["status"]) for f in initial["files"]] == [(1, "pending"), (2, "pending")]
    # 真正关掉一个进程（跳过 finally/SQLAlchemy 回滚）。断点位于第二份文件的事实
    # 已经 flush、但文件事务及检查点尚未 commit 的窗口。
    child = _child("""
import os, sys
from sqlalchemy import select
from app.services import import_job_queue
from app.models.inventory import Inventory
job_id = int(sys.argv[1])
assert import_job_queue.run_next_import_step(job_id)
apply = import_job_queue._apply_job_file
def die_after_flush(db, job, file):
    apply(db, job, file)
    db.flush()
    assert file.position == 2 and file.status == 'done'
    assert db.scalar(select(Inventory.id).where(Inventory.raw_inventory_id == 'INV-2'))
    os._exit(89)
import_job_queue._apply_job_file = die_after_flush
import_job_queue.run_next_import_step(job_id)
""", job_id)
    assert child.returncode == 89, child.stderr
    inter = client.get(f"/api/import/jobs/{job_id}").json()
    assert inter["done_files"] == 1 and inter["error_files"] == 0
    assert [f["status"] for f in inter["files"]] == ["done", "processing"]
    first_batch_id = inter["files"][0]["batch_id"]
    assert [b["id"] for b in inter["batches"]] == [first_batch_id]
    assert db.scalars(select(Inventory.raw_inventory_id)).all() == ["INV-1"]
    assert import_job_queue.claim_step(job_id) is None
    _expire(db, job_id)
    # 第二个服务进程直接启动 lifespan；没有新上传/唤醒也能取回过期任务。
    restart = _child("""
import sys, time
from fastapi.testclient import TestClient
from app.db import SessionLocal
from app.main import app
from app.models.system import SysImportJob
with TestClient(app):
    for _ in range(150):
        with SessionLocal() as db:
            if db.get(SysImportJob, int(sys.argv[1])).status == 'done':
                break
        time.sleep(.1)
    else:
        raise AssertionError('worker did not resume')
""", job_id)
    assert restart.returncode == 0, restart.stderr
    result = client.get(f"/api/import/jobs/{job_id}").json()
    assert (result["status"], result["done_files"], result["error_files"]) == ("done", 2, 0)
    assert [f["status"] for f in result["files"]] == ["done", "done"]
    assert [b["id"] for b in result["batches"]] == [first_batch_id, result["files"][1]["batch_id"]]
    assert [b["status"] for b in result["batches"]] == ["success", "success"]
    assert result["files"][0]["batch_id"] == first_batch_id
    assert db.execute(select(Inventory.raw_inventory_id, Inventory.source_qty)
                      .order_by(Inventory.raw_inventory_id)).all() == [("INV-1", 3), ("INV-2", 6)]
    assert len(db.scalars(select(SysRawFile.id)).all()) == 2
    assert db.scalars(select(SysImportBatch.uploaded_by)).all() == ["resume-test", "resume-test"]
    assert not import_job_queue.run_next_import_step(job_id)


def test_old_claim_cannot_apply_after_reclaim_and_pending_original_survives_gc(db, client):
    payload = _inventory(1)
    job_id = _upload(client, payload)
    archive = Path(get_settings().raw_file_dir) / f"{hashlib.sha256(payload).hexdigest()}.xlsx"
    old = time.time() - 10 * 86400
    os.utime(archive, (old, old))
    result = raw_archive_gc.reap_orphan_archives(execute=True)
    assert result["errors"] == 0 and result["referenced"] == 1 and archive.is_file()
    first = import_job_queue.claim_step(job_id)
    _expire(db, job_id)
    second = import_job_queue.claim_step(job_id)
    assert second.position == first.position and second.token != first.token
    import_job_queue.execute_step(first)
    assert db.scalar(select(func.count()).select_from(Inventory)) == 0
    import_job_queue.execute_step(second)
    drain_job(job_id)
    assert db.scalars(select(Inventory.raw_inventory_id)).all() == ["INV-1"]


def test_pending_input_is_bound_to_content_and_historical_jobs_untouched(db, client):
    legacy = SysImportJob(status="processing", mode="upsert", total_files=2, done_files=1)
    db.add(legacy)
    db.commit()
    assert import_job_queue.claim_step(legacy.id) is None
    prior = client.get(f"/api/import/jobs/{legacy.id}").json()
    assert prior["files"] == [] and "旧作业" in prior["note"] and prior["done_files"] == 1

    payload = _inventory(1)
    job_id = _upload(client, payload)
    path = Path(get_settings().raw_file_dir) / f"{hashlib.sha256(payload).hexdigest()}.xlsx"
    path.write_bytes(_inventory(9))
    drain_job(job_id)
    detail = client.get(f"/api/import/jobs/{job_id}").json()
    assert detail["status"] == "failed" and detail["files"][0]["status"] == "failed"
    assert detail["batches"] == []
    assert db.scalar(select(func.count()).select_from(Inventory)) == 0


def test_final_refresh_rolls_back_then_resumes_without_reimport(db, client, monkeypatch):
    job_id = _upload(client, _inventory(1))
    assert import_job_queue.run_next_import_step(job_id)
    original = imports.master_data.refresh

    def disconnect(session, *, commit):
        assert not commit
        session.execute(text("UPDATE inventory SET source_qty=99"))
        raise OperationalError(None, None, OSError("test disconnect"))

    monkeypatch.setattr(imports.master_data, "refresh", disconnect)
    with pytest.raises(OperationalError):
        import_job_queue.run_next_import_step(job_id)
    job = db.get(SysImportJob, job_id)
    assert job.status == "processing" and job.done_files == 1
    assert db.scalar(select(Inventory.source_qty)) == 3
    monkeypatch.setattr(imports.master_data, "refresh", original)
    _expire(db, job_id)
    drain_job(job_id)
    assert client.get(f"/api/import/jobs/{job_id}").json()["status"] == "done"
    assert db.scalar(select(func.count()).select_from(SysImportBatch)) == 1


def test_upload_can_enqueue_while_business_import_lock_is_held(db, client):
    # 同一线程持全局数据写锁时，HTTP 请求仍能完成归档和登记。
    with SessionLocal.begin() as held:
        held.execute(select(func.pg_advisory_xact_lock(DATA_CHANGE_ADVISORY_LOCK_KEY)))
        job_id = _upload(client, _inventory(1))
    assert db.get(SysImportJobFile, (job_id, 1)).status == "pending"


def test_temp_cleanup_error_preserves_accepted_job_and_original_error(db, client, monkeypatch):
    from app.etl import pipeline

    saved = []
    save_upload = imports._save_upload_to_temp

    def record_path(*args):
        path = save_upload(*args)
        saved.append(path)
        return path

    unlink = Path.unlink
    def fail_upload_cleanup(path, *args, **kwargs):
        if str(path) in saved:
            raise PermissionError("simulated temporary cleanup failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(imports, "_save_upload_to_temp", record_path)
    monkeypatch.setattr(Path, "unlink", fail_upload_cleanup)
    try:
        job_id = _upload(client, _inventory(1))
        assert db.get(SysImportJobFile, (job_id, 1)).status == "pending"

        def fail_archive(*_args):
            raise pipeline.ArchiveError()

        monkeypatch.setattr(pipeline, "_archive", fail_archive)
        refused = client.post("/api/import/upload-batch", files=[("files", ("2.xlsx", _inventory(2)))])
        assert refused.status_code == 500 and "原件未能保存" in refused.json()["detail"]
        assert db.scalar(select(func.count()).select_from(SysImportJob)) == 1
    finally:
        for path in saved:
            unlink(Path(path), missing_ok=True)


def test_downgrade_waits_for_concurrent_enqueue_and_preserves_original(db, tmp_path, monkeypatch):
    raw_dir = tmp_path / "raw"
    monkeypatch.setattr(get_settings(), "raw_file_dir", str(raw_dir))
    source = tmp_path / "inventory.xlsx"
    payload = _inventory(1)
    source.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    cfg = _alembic_cfg()
    head = ScriptDirectory.from_config(cfg).get_current_head()
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            with SessionLocal.begin() as writer:
                job = SysImportJob(mode="upsert", total_files=1, status="processing")
                writer.add(job)
                import_job_queue.stage_files(writer, job, [(str(source), source.name)], {})
                writer.flush()
                job_id = job.id
                writer_pid = writer.scalar(text("SELECT pg_backend_pid()"))
                downgrade = workers.submit(command.downgrade, cfg, "ab73d15c804e")
                deadline = time.monotonic() + 15
                with engine.connect() as observer:
                    while time.monotonic() < deadline:
                        waiting = observer.scalar(text("""
                            SELECT EXISTS (
                                SELECT 1 FROM pg_stat_activity
                                WHERE datname = current_database()
                                  AND :writer = ANY(pg_blocking_pids(pid))
                            )
                        """), {"writer": writer_pid})
                        observer.rollback()
                        if waiting:
                            break
                        time.sleep(0.05)
                    else:
                        pytest.fail("降级没有等待正在提交清单的事务")
            with pytest.raises(RuntimeError, match="请先完成进行中的批量导入作业"):
                downgrade.result(timeout=15)

        assert db.scalar(text("SELECT version_num FROM alembic_version")) == head
        assert db.get(SysImportJob, job_id).status == "processing"
        assert db.get(SysImportJobFile, (job_id, 1)).file_hash == digest
        archive = raw_dir / f"{digest}.xlsx"
        assert archive.read_bytes() == payload
        old = time.time() - 10 * 86400
        os.utime(archive, (old, old))
        result = raw_archive_gc.reap_orphan_archives(execute=True)
        assert result["errors"] == 0 and result["referenced"] == 1
        assert archive.is_file()
        db.rollback()
        drain_job(job_id)
        assert db.get(SysImportJob, job_id).status == "done"
        db.rollback()
        command.downgrade(cfg, "ab73d15c804e")
    finally:
        db.rollback()
        command.upgrade(cfg, "head")
    assert db.scalar(text("SELECT version_num FROM alembic_version")) == head
