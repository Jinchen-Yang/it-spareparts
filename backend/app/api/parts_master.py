"""人工主数据维护。通过页面准入后，新建和编辑还要核对在用的实名系统账号。"""

from typing import Literal

from fastapi import Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.query_bounds import PG_INT_MAX
from app.auth import current_identity, current_role
from app.db import get_db
from app.models.dimensions import DimPart
from app.models.system import SysUser
from app.security import UserContext, get_current_user_context, require_page
from app.services import manual_part_input, master_edit, spec_extract, standardize, taxonomy


class PartCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pn_std: str
    description: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    summary: str | None = None
    category_major: str | None = None
    category_minor: str | None = None
    machine_or_part: str | None = "备件"
    unit: str | None = None
    spec_updates: dict | None = None
    force: bool = False   # 确认无重复后强制新建（跳过近似提示）


class PartEditIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(gt=0)
    pn_std: str
    status: Literal["active", "merged"]
    merged_into_id: int | None


class PartSpecBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str
    unit: str | None
    numeric_value: str | None
    source: str


class PartEditBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_mode: Literal["field_snapshot"]
    # edit-state 快照会带对外集成版本；人工入口忽略它，保持旧客户端兼容。
    version: str | None = None
    part_id: int = Field(gt=0)
    pn_std: str
    identity: PartEditIdentity
    fields: dict[str, str | None]
    specs: dict[str, PartSpecBaseline]


class PartEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(gt=0)
    pn_std: str           # 定位被编辑的型号
    base_snapshot: PartEditBaseline
    description: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    summary: str | None = None
    category_major: str | None = None
    category_minor: str | None = None
    machine_or_part: str | None = None
    unit: str | None = None
    spec_updates: dict | None = None


def _real_operator(db: Session, ident: dict) -> str:
    """人工主数据库写入拒绝共享回退/旧凭证和不存在的实名账号。"""
    username = str(ident.get("sub") or "").strip()
    if ident.get("authn") != "sys_user" or ident.get("fb") or not username:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "主数据库编辑必须使用实名系统账号，请重新登录")
    user = db.scalar(select(SysUser).where(SysUser.username == username, SysUser.is_active.is_(True)))
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "主数据库编辑必须使用实名系统账号，请重新登录")
    return username


def master_check_duplicates(
    pn_std: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),   # 硬鉴权：缺/失效凭证 → 401，不依赖全局 RBAC 开关
    ctx: UserContext = Depends(get_current_user_context),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    """新建前查近似重复（前端实时提示）。"""
    return {"near_duplicates": master_edit.find_near_duplicates(db, pn_std)}


def master_create(
    body: PartCreate,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),   # 硬鉴权：缺/失效凭证 → 401，不依赖全局 RBAC 开关
    ctx: UserContext = Depends(get_current_user_context),
    _: None = Depends(require_page("page_master_data")),
    ident: dict = Depends(current_identity),
) -> dict:
    """采购手工新建型号。near_duplicates 非空且未 force → 不建、返回候选待确认。"""
    operated_by = _real_operator(db, ident)
    try:
        manual_part_input.validate_categories(body.category_major, body.category_minor)
        res = master_edit.create_part(
            db, pn_std=body.pn_std, description=body.description, brand=body.brand,
            manufacturer=body.manufacturer, summary=body.summary,
            category_major=body.category_major, category_minor=body.category_minor,
            machine_or_part=body.machine_or_part, unit=body.unit,
            force=body.force, operated_by=operated_by, spec_updates=body.spec_updates)
    except master_edit.MasterEditConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from exc
    except master_edit.MasterEditError as exc:
        code = "duplicate_pn" if str(exc).startswith("型号已存在:") else "validation_error"
        raise HTTPException(status.HTTP_400_BAD_REQUEST, {"code": code, "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            {"code": "validation_error", "message": str(exc)}) from exc
    return res


def master_edit_part(
    body: PartEdit,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),   # 硬鉴权：缺/失效凭证 → 401，不依赖全局 RBAC 开关
    ctx: UserContext = Depends(get_current_user_context),
    _: None = Depends(require_page("page_master_data")),
    ident: dict = Depends(current_identity),
) -> dict:
    """编辑任意型号的人工字段（描述/品类/品牌/单位/类型）；改过的字段重导不覆盖。"""
    operated_by = _real_operator(db, ident)
    updates = body.model_dump(exclude={"pn_std", "part_id", "base_snapshot", "spec_updates"},
                              exclude_unset=True)
    try:
        res = master_edit.edit_part(db, pn_std=body.pn_std, part_id=body.part_id,
                                    base_snapshot=body.base_snapshot.model_dump(), updates=updates,
                                    spec_updates=body.spec_updates,
                                    operated_by=operated_by)
    except master_edit.MasterEditConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from exc
    except master_edit.MasterEditError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"型号不存在: {body.pn_std}")
    return res


def master_edit_state(
    part_id: int,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    result = master_edit.get_part_edit_state(db, part_id)
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "型号不存在")
    return result


def master_catalog_sync_status(
    part_id: int,
    response: Response,
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    from app.config import get_settings
    from app.services.catalog_delivery import read_status

    if not 1 <= part_id <= PG_INT_MAX or db.get(DimPart, part_id) is None:
        raise HTTPException(404, "型号不存在")
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": get_settings().shop_catalog_sync_enabled, **read_status(db, part_id)}


def master_edit_history(
    part_id: str,
    limit: int = Query(20, ge=1, le=100),
    before_id: int | None = Query(None, gt=0),
    db: Session = Depends(get_db),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    # 历史是型号的子资源：非法/不存在的身份不能冒充「尚无人工历史」。
    try:
        resolved_id = int(part_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "型号不存在") from exc
    if not 1 <= resolved_id <= PG_INT_MAX or db.scalar(
        select(DimPart.id).where(DimPart.id == resolved_id)
    ) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "型号不存在")
    return master_edit.list_part_edit_history(
        db, resolved_id, limit=limit, before_id=before_id,
    )


def master_categories(
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    """品类字典（两级树）供编辑页下拉。轻量 C：字典作为代码常量，采购可维护表是 WP3。"""
    tree = [
        {"code": code, "name": name,
         "children": [{"code": c, "name": n} for c, n in taxonomy.CATEGORY_NAMES.items()
                      if len(c) == 4 and c.startswith(code)]}
        for code, name in taxonomy.CATEGORY_NAMES.items() if len(code) == 2
    ]
    return {"categories": tree, "battery_subtypes": taxonomy.BATTERY_SUBTYPES,
            "cooling_types": taxonomy.COOLING_TYPES,
            "spec_fields": [{"key": key, "label": label, "unit": unit}
                            for key, (label, unit) in spec_extract.SPEC_KEYS.items()]}


def master_suggest(
    description: str = Query(""),
    pn: str = Query(""),
    brand: str = Query(""),
    _auth: str = Depends(current_role),
    _: None = Depends(require_page("page_master_data")),
) -> dict:
    """据描述给确定性标准化建议：先识别类型 → 按字段证据渲染标准描述 + 一级/二级分类 +
    品牌归一 + 每字段证据(source/evidence) + 校验 + 审核状态。无可靠证据的字段不猜，
    缺关键字段时 canonical_description=null、分类为 null、review_status=REVIEW_REQUIRED，交人工。"""
    s = standardize.standardize(pn, description, brand)
    return {"suggestion": {k: v for k, v in s.items() if not k.startswith("_")}}
