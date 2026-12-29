"""型号与主数据 API。统一注册 /parts 路由，保留兼容导入和批量应用开关。"""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.parts_master import (
    PartCreate as PartCreate,
    PartEdit as PartEdit,
    PartEditBaseline as PartEditBaseline,
    PartEditIdentity as PartEditIdentity,
    PartSpecBaseline as PartSpecBaseline,
    _real_operator as _real_operator,
    master_catalog_sync_status,
    master_categories,
    master_check_duplicates,
    master_create,
    master_edit_history,
    master_edit_part,
    master_edit_state,
    master_suggest,
)
from app.api.parts_queries import (
    PoolReferencesRequest as PoolReferencesRequest,
    PriceRefsRequest as PriceRefsRequest,
    overview,
    part_categories,
    pool_reference,
    pool_references,
    price_refs,
    purchases,
    sales,
    search,
    suggest,
)
from app.auth import current_role
from app.db import get_db
from app.security import UserContext, get_current_user_context, require_page
from app.services import batch_normalize, part_search as part_search
from app.services.maintenance_read_queue import MaintenanceReadRoute


# 批量应用 kill-switch：确定性 standardize 引擎已接入并上线(v1.2.3)，已解冻(v1.2.4)。
# 写回门槛在 apply_batch（仅 review_status=AUTO_OK 才写回，§17）。如线上发现问题，改回 True 即刻冻结。
BATCH_APPLY_FROZEN = False


class BatchApply(BaseModel):
    part_ids: list[int]
    fields: list[str] | None = None   # description / category / brand，缺省全应用


def master_batch_preview(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    only_changes: bool = Query(True),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    """批量规范化预览：按近期销售额降序列出备件 + 标准化建议（高价值先清）。"""
    return batch_normalize.preview(db, page, page_size, only_changes)


def master_batch_apply(
    body: BatchApply,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    """批量应用标准化（服务端重算，锁定字段不动，应用后字段锁定防重导覆盖）。"""
    if BATCH_APPLY_FROZEN:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "批量规范化「应用」已暂停：描述标准化引擎正在升级为确定性系统，避免批量写入低质量结果。"
            "升级完成后开放。期间可单条手工编辑。",
        )
    return batch_normalize.apply_batch(db, body.part_ids, body.fields, (ctx.user_id or ctx.role))


# 只在此处注册，保留同一个路由类、前缀与路径匹配顺序。
router = APIRouter(prefix="/parts", tags=["parts"], route_class=MaintenanceReadRoute)
router.add_api_route("/suggest", suggest, methods=["GET"])
router.add_api_route("/search", search, methods=["GET"])
router.add_api_route("/categories", part_categories, methods=["GET"])
router.add_api_route("/overview", overview, methods=["GET"])
router.add_api_route("/price-refs", price_refs, methods=["POST"])
router.add_api_route("/purchases", purchases, methods=["GET"])
router.add_api_route("/sales", sales, methods=["GET"])
router.add_api_route("/{part_id}/pool-reference", pool_reference, methods=["GET"])
router.add_api_route("/pool-references", pool_references, methods=["POST"])
router.add_api_route("/master/check", master_check_duplicates, methods=["GET"])
router.add_api_route("/master", master_create, methods=["POST"])
router.add_api_route("/master", master_edit_part, methods=["PATCH"])
router.add_api_route("/master/{part_id}/edit-state", master_edit_state, methods=["GET"])
router.add_api_route("/master/{part_id}/catalog-sync", master_catalog_sync_status, methods=["GET"])
router.add_api_route("/master/{part_id}/edit-history", master_edit_history, methods=["GET"])
router.add_api_route("/master/categories", master_categories, methods=["GET"])
router.add_api_route("/master/suggest", master_suggest, methods=["GET"])
router.add_api_route("/master/batch-preview", master_batch_preview, methods=["GET"])
router.add_api_route("/master/batch-apply", master_batch_apply, methods=["POST"])
