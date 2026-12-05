"""数据治理 API（报告#25/#11 + 整改 P0/P4 主数据工作流）。

持有 page_governance 的实名用户可查看并处理治理队列；所有输出继续服从 data_* 字段
权限，写操作按 token 中的具体用户名留审计。该页面权限本身标记为高风险，由管理员显式授予。
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_role
from app.db import get_db
from app.models.dimensions import DimPart
from app.models.master_recompute import GovernanceRecomputeJob
from app.models.system import SysAuditLog
from app.security import (
    UserContext,
    apply_field_visibility,
    apply_profit_recompute_visibility,
    get_current_user_context,
    is_field_hidden,
    require_page,
)
from app.services import (
    governance,
    master_data,
    master_recompute,
    match_candidates,
    merge,
    part_rename,
)

router = APIRouter(
    prefix="/governance",
    tags=["governance"],
    dependencies=[Depends(current_role), Depends(require_page("page_governance"))],
)
_KINDS = ("nonstd", "needs_review", "excluded")


def _operated_by(ctx: UserContext) -> str:
    """治理写审计必须能区分同角色的不同员工，真实用户名优先。"""
    return ctx.user_id or ctx.role


def _visible(data: dict, ctx: UserContext) -> dict:
    """治理页也是对外数据通道，统一执行字段级脱敏。"""
    visible = apply_field_visibility(data, ctx)
    if isinstance(visible.get("recompute"), dict):
        visible["recompute"] = apply_profit_recompute_visibility(
            visible["recompute"], ctx,
        )
    return visible


def _audit_bulk(db: Session, action: str, result: dict, ctx: UserContext) -> None:
    """批量治理动作单独留痕；底层服务已提交业务事务，因此这里显式提交审计。"""
    db.add(SysAuditLog(
        entity_type="governance",
        entity_id=0,
        action=action,
        after_json=result,
        operated_by=_operated_by(ctx),
    ))
    db.commit()


def _visible_parts(data: dict, ctx: UserContext) -> dict:
    """治理清单的营收与毛利率可反推成本，混合权限下收敛派生毛利率。"""
    visible = _visible(data, ctx)
    if (
        is_field_hidden(ctx, "cost_moving_avg")
        or is_field_hidden(ctx, "gross_margin")
    ):
        for item in visible.get("items", []):
            item["gross_margin"] = None
    return visible


class ExcludeRequest(BaseModel):
    pn_std: str
    excluded: bool = True
    reason: str | None = None


class MergeRequest(BaseModel):
    source_pn: str
    target_pn: str
    reason: str | None = None
    recompute: bool = True
    async_recompute: bool = False


class UnmergeRequest(BaseModel):
    merge_log_id: int
    recompute: bool = True
    async_recompute: bool = False


class RecomputeRetry(BaseModel):
    version: int


class RenameRequest(BaseModel):
    pn_std: str            # 当前名（被标准化的型号）
    new_pn_std: str        # 厂商规范写法
    reason: str | None = None


class CandidateReview(BaseModel):
    action: str              # merge | reject | independent
    reason: str | None = None


class ConfirmBatchRequest(BaseModel):
    pn_stds: list[str] | None = None   # 指定型号；为空时按 scope
    scope: str | None = None           # no_candidates = 全部无候选的待审型号


class IssueResolve(BaseModel):
    action: str = "resolved"           # resolved | dismissed
    note: str | None = None


class AliasReview(BaseModel):
    action: str                        # approve | reject | reassign
    target_pn: str | None = None


@router.get("/summary")
def summary(
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return _visible(governance.summary(db), ctx)


@router.get("/metrics")
def metrics(
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """主数据建设量化指标（审核说明 §7）：覆盖率/归一率/完整率/积压/可追溯率。"""
    return _visible(master_data.metrics(db), ctx)


@router.post("/refresh")
def refresh(
    with_candidates: bool = Query(True),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """一键回填+扫描（幂等）：字典/别名/规格/质量问题，可选生成合并候选。"""
    stats = master_data.refresh(db)
    if with_candidates:
        try:
            stats["candidates"] = match_candidates.generate(db)
        except Exception as exc:
            # refresh 已在服务层提交；即使候选生成失败，也必须记录已发生的批量写入。
            # SQL 异常会把当前事务标成 failed，先回滚候选阶段才能可靠写入独立审计。
            db.rollback()
            stats["candidates"] = {
                "status": "failed",
                "error_type": type(exc).__name__,
            }
            _audit_bulk(db, "refresh", stats, ctx)
            raise
    _audit_bulk(db, "refresh", stats, ctx)
    return _visible(stats, ctx)


@router.post("/classify-backfill")
def classify_backfill(
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """按描述自动给型号打干净品类（尊重人工分类/锁定，幂等可重跑）。支撑型号查询按品类筛选。"""
    result = master_data.classify_backfill(db)
    _audit_bulk(db, "classify_backfill", result, ctx)
    return _visible(result, ctx)


@router.get("/parts")
def parts(
    kind: str = Query("nonstd"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    k = kind if kind in _KINDS else "nonstd"
    return _visible_parts(governance.list_parts(db, k, page, page_size), ctx)


@router.put("/exclude")
def exclude(
    body: ExcludeRequest,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        res = governance.set_excluded(
            db, body.pn_std, body.excluded, body.reason, operated_by=_operated_by(ctx))
    except governance.GovernanceError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"型号不存在: {body.pn_std}")
    return _visible(res, ctx)


# ---------------- 合并 ----------------

@router.post("/parts/merge")
def merge_parts(
    body: MergeRequest,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        result = merge.merge_parts(
            db, body.source_pn, body.target_pn, body.reason, _operated_by(ctx),
            recompute=body.recompute)
    except merge.MergeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if body.recompute and not body.async_recompute:
        master_recompute.recompute_after_master_write(db, result)
    return _visible(result, ctx)


@router.post("/parts/rename")
def rename_part(
    body: RenameRequest,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """标准化改名（§5）：把型号 pn_std 改成厂商规范写法。

    只改文本不改 part_id/事实，无需重算成本；名下别名 pn_std 同事务跟改（复合外键）。
    目标名被 active 型号占用时不改名、返回 renamed=False 并转合并候选（同款应走合并）。
    """
    part = db.scalar(select(DimPart).where(DimPart.pn_std == body.pn_std))
    if part is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"型号不存在: {body.pn_std}")
    try:
        result = part_rename.rename_part(
            db, part.id, body.new_pn_std, body.reason, _operated_by(ctx))
        return _visible(result, ctx)
    except part_rename.RenameError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.get("/merges")
def list_merges(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """合并历史（最近在前），供回滚选择。"""
    from sqlalchemy import desc, func, select

    from app.models.dimensions import DimPart
    from app.models.master_data import ProductMergeLog
    total = db.scalar(select(func.count()).select_from(ProductMergeLog))
    rows = db.execute(
        select(ProductMergeLog).order_by(desc(ProductMergeLog.id))
        .offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()
    part_ids = {pid for row in rows for pid in (row.source_part_id, row.target_part_id)}
    parts = {row.id: row for row in db.execute(
        select(DimPart.id, DimPart.pn_std, DimPart.status, DimPart.merged_into_id)
        .where(DimPart.id.in_(part_ids))
    )} if rows else {}
    jobs = {job.merge_log_id: master_recompute.describe(job) for job in db.scalars(
        select(GovernanceRecomputeJob).where(GovernanceRecomputeJob.merge_log_id.in_([r.id for r in rows]))
    )} if rows else {}
    latest = dict(db.execute(select(ProductMergeLog.source_part_id, func.max(ProductMergeLog.id))
                             .where(ProductMergeLog.source_part_id.in_([r.source_part_id for r in rows]))
                             .group_by(ProductMergeLog.source_part_id)).all()) if rows else {}
    items = []
    for r in rows:
        source, target = parts.get(r.source_part_id), parts.get(r.target_part_id)
        src = (r.source_snapshot or {}).get("pn_std") or (source.pn_std if source else None)
        items.append({
            "merge_log_id": r.id, "source_pn": src, "target_pn": target.pn_std if target else None,
            "reason": r.merge_reason, "created_by": r.created_by, "created_at": r.created_at,
            "reverted": (latest.get(r.source_part_id) != r.id or source is None or source.status != "merged"
                         or source.merged_into_id != r.target_part_id),
            "recompute_job": jobs.get(r.id),
            "affected_counts": {k: (len(v) if isinstance(v, list) else v)
                                for k, v in (r.affected_records or {}).items()},
        })
    return _visible({"total": total, "page": page, "page_size": page_size, "items": items}, ctx)


@router.get("/merges/{merge_log_id}/recompute")
def recompute_status(merge_log_id: int, db: Session = Depends(get_db)) -> dict:
    job = db.get(GovernanceRecomputeJob, merge_log_id)
    if job is None:
        raise HTTPException(404, "该合并日志没有重算任务")
    return master_recompute.describe(job)


@router.post("/merges/{merge_log_id}/recompute/retry")
def retry_recompute(merge_log_id: int, body: RecomputeRetry, db: Session = Depends(get_db),
                    ctx: UserContext = Depends(get_current_user_context)) -> dict:
    job = master_recompute.retry(db, merge_log_id, body.version)
    if job is None:
        if db.get(GovernanceRecomputeJob, merge_log_id) is None:
            raise HTTPException(404, "该合并日志没有重算任务")
        raise HTTPException(409, "任务状态或版本已变化，请刷新后重试")
    db.add(SysAuditLog(entity_type="merge_log", entity_id=merge_log_id, action="retry_recompute",
                       after_json={"version": body.version}, operated_by=_operated_by(ctx)))
    db.commit()
    return job


@router.post("/parts/unmerge")
def unmerge_parts(
    body: UnmergeRequest,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        result = merge.unmerge(db, body.merge_log_id, _operated_by(ctx), recompute=body.recompute)
    except merge.MergeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if body.recompute and not body.async_recompute:
        master_recompute.recompute_after_master_write(db, result)
    return _visible(result, ctx)


@router.post("/parts/confirm-batch")
def confirm_batch(
    body: ConfirmBatchRequest,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """批量确认独立型号（清待审标记）。pn_stds 与 scope=no_candidates 二选一。"""
    if body.pn_stds:
        from sqlalchemy import select

        from app.models.dimensions import DimPart
        ids = list(db.execute(
            select(DimPart.id).where(DimPart.pn_std.in_(body.pn_stds))).scalars().all())
    elif body.scope == "no_candidates":
        ids = match_candidates.parts_without_candidates(db)
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "需提供 pn_stds 或 scope=no_candidates")
    if not ids:
        return {"confirmed": 0, "obsoleted_candidates": 0}
    return _visible(match_candidates.confirm_independent(db, ids, _operated_by(ctx)), ctx)


# ---------------- 候选审核 ----------------

@router.get("/candidates")
def candidates(
    status_: str = Query("pending", alias="status"),
    order: str = Query("volume"),       # volume | score | age
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return _visible(match_candidates.list_candidates(db, status_, page, page_size, order), ctx)


@router.post("/candidates/{candidate_id}/review")
def review_candidate(
    candidate_id: int,
    body: CandidateReview,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        result = match_candidates.review(
            db, candidate_id, body.action, body.reason, _operated_by(ctx))
        return _visible(result, ctx)
    except (match_candidates.CandidateError, merge.MergeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


# ---------------- 质量问题 ----------------

@router.get("/issues")
def issues(
    issue_type: str | None = Query(None),
    status_: str = Query("open", alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return _visible(master_data.list_issues(db, issue_type, status_, page, page_size), ctx)


@router.post("/issues/{issue_id}/resolve")
def resolve_issue(
    issue_id: int,
    body: IssueResolve,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        res = master_data.resolve_issue(
            db, issue_id, body.action, body.note, _operated_by(ctx))
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"问题不存在: {issue_id}")
    return _visible(res, ctx)


# ---------------- 别名审核 ----------------

@router.get("/aliases")
def aliases(
    status_: str = Query("pending", alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return _visible(master_data.list_aliases(db, status_, page, page_size), ctx)


@router.post("/aliases/{alias_id}/review")
def review_alias(
    alias_id: int,
    body: AliasReview,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        result = master_data.review_alias(
            db, alias_id, body.action, body.target_pn, _operated_by(ctx))
        return _visible(result, ctx)
    except master_data.AliasError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
