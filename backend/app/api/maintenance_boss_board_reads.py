"""看板合并读取使用的查询回调，按实际读取事务复核范围并转换业务错误。"""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.maintenance_boss_board_access import _allowed_scope, _project_card_scope
from app.security import UserContext
from app.services import maintenance_boss_board as board


def _list_projects(db: Session, ctx: UserContext, params: dict) -> dict:
    try:
        return board.projects(db, user_ctx=ctx, allowed_project_ids=_project_card_scope(db, ctx), **params)
    except board.BoardSortNotPermitted as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "sort_requires_cost_permission",
             "message": "按成本排序需要成本数据权限"},
        ) from exc
    except board.BoardCostContractNotPermitted as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "cost_contract_permission_required",
             "message": "成本及合同财务数据权限"},
        ) from exc


def _project(db: Session, ctx: UserContext, project_id: str) -> dict:
    allowed = _allowed_scope(db, ctx)
    if allowed is not None and project_id not in allowed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在或无权查看")
    result = board.projects(
        db,
        user_ctx=ctx,
        page=1,
        page_size=1,
        lifecycle="all",
        allowed_project_ids={project_id},
    )
    row = next(
        (item for item in result["rows"] if item["project_id"] == project_id),
        None,
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在或无权查看")
    from app.services import maintenance_project_assignments as _assignments

    # D-03：项目负责人/销售对本人项目可传总表。前端上传入口按这个服务端判定显示，
    # 与 master-workbook 上传门是同一函数，不在客户端复算挂靠关系。
    row["can_edit_master_workbook"] = _assignments.can_edit_master_workbook(
        db, project_id=project_id, user_ctx=ctx,
    )
    return row


def _orders(db: Session, ctx: UserContext, project_id: str, params: dict) -> dict:
    allowed = _allowed_scope(db, ctx)
    if project_id == board.UNASSIGNED_BUCKET:
        # 未归属单没有「本人范围」可言：仅全范围账号可见，其余 404（不暴露存在性）
        if allowed is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在")
    elif (allowed is not None and project_id not in allowed) or not (
        board.project_exists(db, project_id=project_id)
    ):
        # 不存在的 id 与越权 id 返回同一个 404：既不暴露存在性，也不用空列表
        # 冒充「这个项目没有单」（M0-B 改判后范围不再收敛，存在性校验必须自己做）
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在")
    return board.project_orders(db, user_ctx=ctx, project_id=project_id, **params)
