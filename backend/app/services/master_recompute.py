"""持久化治理重算。合并与撤销在事实事务里登记版本，后台合并处理成本计算。"""
import logging
import time

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app import config
from app.models.master_recompute import GovernanceRecomputeJob as Job
from app.services import inventory as inventory_svc
from app.services import maintenance_cost as maintenance_svc
from app.services import profit as profit_svc

_log = logging.getLogger(__name__)
RECOMPUTE_FAILED = "治理操作已完成，但后置重算失败，请联系管理员处理"
PUBLIC_ERROR = "成本重算失败，请重试或联系管理员查看服务端日志"
SYNC_WAIT_SECONDS = 1.0
_READY = ("pending", "running")


def describe(job: Job) -> dict:
    return {
        "merge_log_id": job.merge_log_id, "version": job.version, "operation": job.operation,
        "status": job.status, "attempts": job.attempts, "error": job.error,
    }


def enqueue(db: Session, merge_log_id: int, operation: str, *, enabled: bool) -> dict:
    values = dict(operation=operation, status="pending" if enabled else "skipped",
                  attempts=0, error=None, result=None, updated_at=func.now())
    stmt = insert(Job).values(merge_log_id=merge_log_id, version=1, **values)
    stmt = stmt.on_conflict_do_update(index_elements=[Job.merge_log_id],
                                      set_=dict(version=Job.version + 1, **values))
    job = db.scalars(stmt.returning(Job), execution_options={"populate_existing": True}).one()
    return describe(job)


def retry(db: Session, merge_log_id: int, version: int) -> dict | None:
    job = db.scalar(update(Job).where(
        Job.merge_log_id == merge_log_id, Job.version == version, Job.status == "failed"
    ).values(status="pending", version=Job.version + 1, error=None, updated_at=func.now()).returning(Job),
        execution_options={"populate_existing": True})
    return describe(job) if job is not None else None


def _claim(db: Session, target: tuple[int, int] | None) -> list[tuple[int, int, int]]:
    criteria = [Job.status.in_(_READY)]
    if target is not None:
        criteria.extend((Job.merge_log_id == target[0], Job.version == target[1]))
    ids = select(Job.merge_log_id).where(*criteria).order_by(Job.merge_log_id).limit(256)
    return list(db.execute(
        update(Job).where(Job.merge_log_id.in_(ids), *criteria)
        .values(status="running", attempts=Job.attempts + 1, error=None, updated_at=func.now())
        .returning(Job.merge_log_id, Job.version, Job.attempts)
    ).tuples())


def _finish(db: Session, claims, status: str, error: str | None = None, result: dict | None = None) -> int:
    return db.execute(update(Job).where(
        tuple_(Job.merge_log_id, Job.version, Job.attempts).in_(claims), Job.status == "running",
    ).values(status=status, error=error, result=result, updated_at=func.now())).rowcount


class _RecomputeConflict(Exception):
    """本轮计算与新的事实版本冲突，旧快照必须整体丢弃。"""


def process_pending(session_factory, *, target: tuple[int, int] | None = None) -> int:
    """处理一批已提交的版本。单个数据库只运行一轮；进程中断后下一轮可认领 running。"""
    with session_factory() as coordinator:
        if not coordinator.scalar(select(Job.merge_log_id).where(Job.status.in_(_READY)).limit(1)):
            return 0
        # 与成本/导入的事务锁分开：协调锁跨越认领、计算、失败回写，进程退出会自动释放。
        worker_key = func.hashtextextended("itsp:governance:master-recompute", 0)
        if not coordinator.scalar(select(func.pg_try_advisory_xact_lock(worker_key))):
            return 0
        # 导入忙时暂缓认领。短事务提交 running，让 UI 在计算中可见。
        with session_factory() as tracker, tracker.begin():
            if not tracker.scalar(select(func.pg_try_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY))):
                return 0
            claims = _claim(tracker, target)
        if not claims:
            return 0
        with session_factory() as writer:
            try:
                writer.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                if not writer.scalar(select(func.pg_try_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY))):
                    raise _RecomputeConflict()
                result = {
                    "recompute": profit_svc.recompute(writer, commit=False),
                    "inventory_costs": inventory_svc.backfill_costs(writer, commit=False),
                    "maintenance_costs": maintenance_svc.recompute(writer, commit=False),
                }
                if _finish(writer, claims, "succeeded", result=jsonable_encoder(result)) != len(claims):
                    raise _RecomputeConflict()
                writer.commit()
                return len(claims)
            except Exception as exc:
                writer.rollback()
                # PG 40001/40P01 表示有并发写入；在新快照上自动重试。
                sqlstate = (getattr(exc.orig, "sqlstate", "") or "") if isinstance(exc, DBAPIError) else ""
                transient = isinstance(exc, _RecomputeConflict) or (
                    isinstance(exc, DBAPIError) and (
                        exc.connection_invalidated or sqlstate.startswith("08")
                        or sqlstate in {"40001", "40P01", "57P01"}
                    )
                )
                if not transient:
                    _log.exception("治理成本重算失败，任务版本/尝试 %s", claims)
                with session_factory() as tracker, tracker.begin():
                    _finish(tracker, claims, "pending" if transient else "failed",
                            None if transient else PUBLIC_ERROR)
                return 0

def recompute_after_master_write(db: Session, result: dict) -> dict:
    """兼容同步调用方：读取同一持久任务的结果；已完成的版本不会重复运行。"""
    requested = result["recompute_job"]
    factory = sessionmaker(bind=db.get_bind(), autoflush=False)
    target = (requested["merge_log_id"], requested["version"])
    # 合并/幂等回执已提交；此前为取 ORM 返回字段而打开的只读事务应先释放。
    db.rollback()
    deadline = time.monotonic() + SYNC_WAIT_SECONDS
    try:
        while True:
            process_pending(factory, target=target)
            with factory() as reader:
                job = reader.get(Job, target[0])
                if job is None or job.version != target[1]:
                    result["recompute_superseded"] = "该次重算已被更新的版本取代"
                    if job is not None:
                        result["recompute_job"] = describe(job)
                    return result
                result["recompute_job"] = describe(job)
                if job.status == "succeeded":
                    result.update(job.result or {})
                    return result
                if job.status == "failed":
                    result["recompute_failed"] = RECOMPUTE_FAILED
                    return result
            if time.monotonic() >= deadline:
                break
            # 等其他进程的计算结果时，连接均已归还池。超过预算可按 job 再查询。
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    except Exception:
        _log.exception("无法同步读取治理成本任务 %s", target)
    result["recompute_pending"] = "成本重算已登记，可在合并历史查看进度"
    return result
