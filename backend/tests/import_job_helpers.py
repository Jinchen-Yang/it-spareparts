"""同步驱动同一个持久任务执行器，用于逐文件故障注入及断言。"""
from pathlib import Path
from app.db import SessionLocal
from app.models.system import SysImportJob
from app.services.import_job_queue import run_next_import_step, stage_files


def stage_job(job_id, files):
    with SessionLocal.begin() as db:
        stage_files(db, db.get(SysImportJob, job_id), files, {})
    for path, _ in files:
        Path(path).unlink()


def drain_job(job_id):
    while run_next_import_step(job_id):
        pass


def run_job(job_id, files):
    stage_job(job_id, files)
    drain_job(job_id)
