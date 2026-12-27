"""持久云服务暂停：不保存供应商原始响应、账号、凭据或地址。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.cloud_service_models import CloudServiceState
from app.services.storage import StorageUnavailable

MESSAGES = {
    "debt": (
        "云图片服务欠费，图片处理与 AI 补全已暂停；充值恢复后会自动继续，已完成资料和任务进度保留。"
    ),
    "unavailable": "云图片服务超时或暂时不可用，任务已保留，服务恢复后自动继续。",
    "authentication": "云图片服务访问未获授权，任务已暂停保留，请管理员检查云服务配置。",
}
PROBE_INTERVALS = {"debt": 300, "unavailable": 60, "authentication": 300}
PROBE_LEASE_SECONDS = 30


class CloudPaused(StorageUnavailable):
    def __init__(self, reason_code="unavailable"):
        self.reason_code = reason_code if reason_code in MESSAGES else "unavailable"
        super().__init__(MESSAGES[self.reason_code])


def public_status(session):
    row = session.get(CloudServiceState, "images")
    return {
        "state": row.state if row else "ready",
        "reason_code": row.reason_code if row else None,
        "message": MESSAGES.get(row.reason_code, "云图片服务正常") if row else "云图片服务正常",
        **{
            key: getattr(row, key) if row else None
            for key in ("paused_at", "next_probe_at", "last_probe_at", "recovered_at")
        },
    }


def is_paused(session):
    row = session.get(CloudServiceState, "images")
    return row is not None and row.state == "paused"


def _locked(session):
    session.execute(
        insert(CloudServiceState)
        .values(name="images", state="ready", generation=0)
        .on_conflict_do_nothing(index_elements=["name"])
    )
    return session.scalar(
        select(CloudServiceState)
        .where(CloudServiceState.name == "images")
        .with_for_update()
        .execution_options(populate_existing=True)
    )


class CloudGate:
    def __init__(self, sessions):
        self.sessions = sessions

    def check(self):
        with self.sessions() as session:
            state = public_status(session)
        if state["state"] == "paused":
            raise CloudPaused(state["reason_code"])

    def pause(self, reason, *, now=None):
        reason = reason if reason in MESSAGES else "unavailable"
        now = now or datetime.now(UTC)
        with self.sessions.begin() as session:
            row = _locked(session)
            if row.state != "paused":
                row.paused_at = now
                row.next_probe_at = now + timedelta(seconds=PROBE_INTERVALS[reason])
            # 普通后续超时不能把已确认的欠费降级为无具体原因。
            if row.reason_code != "debt" or reason == "debt":
                row.reason_code = reason
            row.state = "paused"
            row.generation += 1
            row.last_failure_at = now
            row.updated_at = now
            row.probe_token = None
            row.probe_until = None
        return CloudPaused(reason)

    def claim_probe(self, *, now=None):
        now = now or datetime.now(UTC)
        with self.sessions.begin() as session:
            row = _locked(session)
            if (
                row.state != "paused"
                or (row.next_probe_at and row.next_probe_at > now)
                or (row.probe_until and row.probe_until > now)
            ):
                return None
            token = uuid4()
            row.probe_token = token
            row.probe_until = now + timedelta(seconds=PROBE_LEASE_SECONDS)
            row.last_probe_at = now
            row.updated_at = now
            return token

    def finish_probe(self, token, *, healthy, reason=None, now=None):
        now = now or datetime.now(UTC)
        with self.sessions.begin() as session:
            row = _locked(session)
            if row.probe_token != token or row.probe_until is None or row.probe_until <= now:
                return False
            row.probe_token = None
            row.probe_until = None
            row.updated_at = now
            if healthy:
                row.state = "ready"
                row.reason_code = None
                row.recovered_at = now
                row.next_probe_at = None
            else:
                if reason in MESSAGES:
                    row.reason_code = reason
                row.next_probe_at = now + timedelta(seconds=PROBE_INTERVALS[row.reason_code])
            return True

    def probe_if_due(self, probe):
        token = self.claim_probe()
        if token is None:
            return
        try:
            probe()
        except CloudPaused as error:
            self.finish_probe(token, healthy=False, reason=error.reason_code)
        except Exception:
            # 探测异常只延后探测，不写任何原始响应，不触碰业务重试预算。
            self.finish_probe(token, healthy=False)
        else:
            self.finish_probe(token, healthy=True)


def park_expired_jobs(sessions, *, now=None):
    """进程意外退出后，云暂停期间也将已过期租约变为可解释的等待态。"""
    from sqlalchemy import or_

    from app.agents.manual_requests import can_process_request
    from app.models import PN, AgentJob, AgentRun, BundleRequest

    now = now or datetime.now(UTC)
    with sessions.begin() as session:
        status = public_status(session)
        if status["state"] != "paused":
            return 0
        jobs = session.scalars(
            select(AgentJob)
            .join(PN, PN.id == AgentJob.pn_id)
            .where(
                AgentJob.status == "running",
                or_(AgentJob.kind != "research", AgentJob.manual_request_id.is_not(None)),
                can_process_request(session),
                or_(AgentJob.locked_until <= now, AgentJob.locked_until.is_(None)),
            )
            .with_for_update(skip_locked=True, of=[PN, AgentJob])
            .limit(50)
        ).all()
        for job in jobs:
            if job.kind == "research":
                run = session.scalar(
                    select(AgentRun).where(AgentRun.job_id == job.id, AgentRun.status == "running")
                )
                if run is not None:
                    run.status = "waiting_cloud"
                    run.error = status["message"]
                    run.finished_at = now
                    run.steps = [
                        *run.steps,
                        {
                            "node": "wait_cloud",
                            "output": {
                                "reason_code": status["reason_code"],
                                "expired_lease": True,
                                "attempt_preserved": True,
                            },
                        },
                    ]
            else:
                job.attempts = max(0, job.attempts - 1)
                if job.kind == "bundle":
                    bundle = session.scalar(
                        select(BundleRequest)
                        .where(BundleRequest.job_id == job.id)
                        .with_for_update()
                    )
                    if bundle is not None:
                        bundle.deadline_at = None
            job.status = "queued"
            job.available_at = now
            job.error = status["message"]
            job.finished_at = None
            job.lease_token = None
            job.locked_until = None
        return len(jobs)
