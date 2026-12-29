"""D-0087. Only a pure query can be shared. Authentication and audits belong to each request."""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json

from fastapi import HTTPException, Request
from fastapi.security.utils import get_authorization_scheme_param
from pydantic import TypeAdapter
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import auth, config
from app.access_audit import report_audit_failure
from app.db import SessionLocal, auth_db_session, get_db, REQUEST_STATEMENT_TIMEOUT_MS
from app.models.system import SysAccessLog, SysAuditLog
from app.security import UserContext, record_access_log
from app.services.maintenance_board_store import read_token
from app.services.maintenance_board_worker import start_board_read
from app.services.maintenance_project_assignments import maintenance_scope_project_ids
from app.services.maintenance_quantity_review import quantity_review_scope
from app.services.maintenance_read_queue import UncachedRead, cached_read

_RESPONSE = TypeAdapter(dict)
_WALL = {"boss_board_projects", "boss_board_projects_search"}
_request_session = contextmanager(get_db)


@dataclass(frozen=True)
class Access:
    action: str
    resource: str
    filters: dict
    project_id: str | None = None

    @property
    def resolver(self) -> bool:
        return self.action == "search" and self.filters.get("branch") == "resolver"

    def stamp(self, db: Session) -> tuple:
        return read_token(db, catalog=self.resolver, project_id=self.project_id)

    async def record_attempt(self, ctx: UserContext) -> None:
        """实名访问在查询前独立提交。不得持有此事务排队、回源或等待重试。"""
        if ctx.is_authenticated and config.ENABLE_ACCESS_LOG:
            await run_in_threadpool(self._write_attempt, ctx)

    def _write_attempt(self, ctx: UserContext) -> None:
        with _request_session() as db:
            _commit_audit(db, SysAccessLog(
                username=ctx.user_id[:64] if ctx.user_id else None, role=ctx.role,
                action=self.action, resource=self.resource[:500], detail=self.filters,
            ))


def _commit_audit(db: Session, event: SysAccessLog | SysAuditLog) -> None:
    try:
        db.add(event)
        db.commit()
    except Exception as exc:
        report_audit_failure("access", exc)
        raise HTTPException(503, "访问记录保存失败，请重试") from None


def _fingerprint(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _revision(db: Session, ctx: UserContext, wall: bool) -> str:
    def scope(ids):
        return None if ids is None else sorted(ids)

    # A manager sees all cards but only reviews or edits assigned projects.
    return _fingerprint([
        vars(ctx),
        scope(maintenance_scope_project_ids(db, ctx)) if wall else None,
        scope(quantity_review_scope(db, ctx)) if wall else None,
    ])


def _before(ctx: UserContext, access: Access) -> tuple:
    with auth_db_session() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        return access.stamp(db), _revision(db, ctx, access.action in _WALL)


def _finish(token: str, ctx: UserContext, stamp: tuple | None, access: Access, miss: bool) -> bool:
    # A new transaction is essential even for waiters and cache hits. Per-session
    # logout and module revocation can leave both the user and project version intact.
    with auth_db_session() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        identity = auth.verify_token_db(token, db)
        if (identity.get("sub"), identity["role"], identity.get("name"), identity.get("perms")) != (
            ctx.user_id, ctx.role, ctx.salesperson_name, ctx.permissions,
        ):
            raise HTTPException(401, "账号权限已变化，请重新登录")
        if stamp is not None and access.stamp(db) != stamp:
            return False
        # 失效的旧结果、查询失败与无效搜索词均不能触发零命中治理。
        if miss and config.SEARCH_MISS_LOG:
            _commit_audit(db, SysAuditLog(
                entity_type="part_search", entity_id=0, action="search_miss",
                after_json={"query": access.filters["q"][:200]}, operated_by=ctx.role,
            ))
        return True


def _load(
    query: Callable[[Session], dict], ctx: UserContext, access: Access, stamp: tuple, revision: str,
) -> bytes | UncachedRead:
    with SessionLocal() as db:
        settings = config.get_settings()
        # 完全回退时保留原查询隔离级别，版本和权限仍在读取前后分别核对。
        if settings.maintenance_board_precompute or settings.maintenance_read_acceleration:
            conn = db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        else:
            conn = db.connection()
        conn.exec_driver_sql(f"SET LOCAL statement_timeout = '{REQUEST_STATEMENT_TIMEOUT_MS}ms'")
        db.info["maintenance_snapshot"] = settings.maintenance_board_precompute
        # 等待名额时可能已经换代。仅在同一可重复读事务中用查询实际看到的版本复核，
        # 不把新数据放到旧键，也不为排队期间的写入消耗一次查询中变更的重试预算。
        current = access.stamp(db) if settings.maintenance_read_acceleration else stamp
        if current != stamp:
            revision = _revision(db, ctx, access.action in _WALL)
        result = query(db)
        data = _RESPONSE.dump_json(result)
        if current != stamp or any(row.get("return_summary_error") for row in result.get("rows", [])):
            return UncachedRead(data, current, revision)
        return data


def _browse(query: Callable[[Session], dict]) -> dict:
    # 结构化浏览保留原请求的隔离级别与语句超时。先归还查询连接，再单独做交付核验。
    with _request_session() as reader:
        return query(reader)


def _recordable_miss(access: Access, result: dict) -> bool:
    if not access.resolver or result["total"]:
        return False
    # 与 part_resolver.resolve 的无有效词分支一致。纯符号仍记访问，不产生治理工单。
    from app.services.part_resolver import preprocess

    parsed, terms = preprocess(access.filters["q"])
    return bool(parsed["main"] or terms)


async def read_api(
    request: Request, db: Session, ctx: UserContext, access: Access, parameters: dict,
    query: Callable[[Session], dict], *, fast: bool = False,
) -> dict:
    """Parameters must include every validated filter, sort, selection and page."""
    wall = access.action in _WALL
    if not ctx.is_authenticated:
        def direct():
            if wall:
                record_access_log(ctx, access.action, access.resource, access.filters)
            if access.action != "search":
                start_board_read(db)
            result = query(db)
            if not wall:
                record_access_log(ctx, access.action, access.resource, access.filters)
            if _recordable_miss(access, result):
                from app.services.part_resolver import _log_miss
                _log_miss(db, access.filters["q"], ctx.role)
            return result

        return await run_in_threadpool(direct)

    # 已通过路由依赖鉴权。每个调用者在合并和重试之外各记一次，包括未等到结果的请求。
    await access.record_attempt(ctx)
    _, token = get_authorization_scheme_param(request.headers.get("Authorization"))
    if access.action == "search" and not access.resolver:
        # 结构化浏览始终直查。它不共享结果，也不产生型号解析零命中记录。
        result = await run_in_threadpool(_browse, query)
        await run_in_threadpool(_finish, token, ctx, None, access, False)
        return result
    accelerated = config.get_settings().maintenance_read_acceleration
    args = _fingerprint([access.action, access.resource, parameters])

    for _ in range(3):
        stamp, revision = await run_in_threadpool(_before, ctx, access)

        async def load(expected=stamp, scope=revision):
            return await run_in_threadpool(_load, query, ctx, access, expected, scope)

        try:
            if accelerated:
                data = await cached_read((args, stamp, revision), load, fast=fast)
            else:
                # 关掉合并与缓存，仍需按本次读取的范围分界并复核实名会话。
                data = await load()
        except HTTPException as exc:
            if wall and exc.status_code == 422:
                # 保留项目墙拒绝响应的身份复核，不重复记访问。
                await run_in_threadpool(_finish, token, ctx, None, access, False)
            raise
        if isinstance(data, UncachedRead):
            stamp, revision, data = data.stamp, data.revision, data.data
        result = json.loads(data)
        miss = _recordable_miss(access, result)
        if await run_in_threadpool(_finish, token, ctx, stamp, access, miss):
            if wall:
                result["access_revision"] = revision
                result["business_revision"] = _fingerprint(stamp)
            return result
    raise HTTPException(503, "数据持续变化，请重试", headers={"Retry-After": "1", "Cache-Control": "no-store"})
