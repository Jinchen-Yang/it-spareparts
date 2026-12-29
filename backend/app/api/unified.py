"""D-0085。主站实名入口与两家公司成员管理。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import auth
from app.config import get_settings
from app.db import get_db
from app.models.system import SysAuditLog, SysUser
from app.services import login_transition, unified_identity as identity


def _enabled(response: Response) -> None:
    if not get_settings().unified_mode:
        raise HTTPException(404, "未启用统一入口")
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/unified", tags=["统一入口"], dependencies=[Depends(_enabled)])


def _admin(ident: dict = Depends(auth.session_identity)) -> dict:
    if not ident["modules"]["manage"]:
        raise HTTPException(403, "需要实名主站管理员权限")
    return ident


@router.get("/me")
def me(request: Request, ident: dict = Depends(auth.session_identity),
       db: Session = Depends(get_db)) -> dict:
    # 已开通商城但浏览器没有对应凭证时禁止跳转，避免在两端反复登录。
    if ident["modules"]["shop"] and not request.cookies.get(identity.COOKIE):
        raise HTTPException(401, "商城登录凭证已失效，请重新登录")
    modules = ident["modules"]
    if login_transition.notice_pending(db, modules["id"]):
        return {**modules, "login_notice": True, "login_notice_username": ident["sub"]}
    return modules


async def _no_notice_parameters(request: Request) -> None:
    # 身份来自 Bearer 和同一浏览器的商城凭证，禁止调用方指定收件人。
    if request.query_params:
        raise HTTPException(422, "确认通知不接受参数")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "确认通知不接受参数")


def _lock_account(db: Session, user_id: int) -> None:
    # 与登录、改密、退出串行。应用角色没有商城会话表的 UPDATE 权限。
    if db.scalar(select(SysUser.id).where(SysUser.id == user_id).with_for_update()) is None:
        raise HTTPException(401, "登录状态已失效，请重新登录")


@router.post("/login-notice/ack", status_code=204, response_model=None,
             dependencies=[Depends(_no_notice_parameters)])
def confirm_login_notice(request: Request, ident: dict = Depends(auth.session_identity),
                         creds: HTTPAuthorizationCredentials = Depends(auth._bearer),
                         db: Session = Depends(get_db)) -> None:
    cookie = request.cookies.get(identity.COOKIE)
    if not cookie:
        raise HTTPException(401, "登录凭证已失效，请重新登录")
    user_id = ident["modules"]["id"]
    _lock_account(db, user_id)
    fresh = auth.verify_token_db(creds.credentials, db, allow_shop_only=True, cookie=cookie)
    if fresh["modules"]["id"] != user_id:
        raise HTTPException(401, "登录状态已失效，请重新登录")
    login_transition.acknowledge(db, user_id)
    db.commit()


@router.post("/logout", status_code=204, response_model=None)
def logout(creds: HTTPAuthorizationCredentials | None = Depends(auth._bearer),
           db: Session = Depends(get_db)) -> None:
    # 仅撤销发起请求的 Bearer 对及其商城票据。旧请求返回时，另一个标签页
    # 可能已经换人登录，任何清 Cookie 的响应头都会误删新会话。
    if creds is None:
        raise HTTPException(401, "缺少凭证")
    ident = auth.verify_token_db(creds.credentials, db, allow_shop_only=True)
    _lock_account(db, ident["modules"]["id"])
    db.execute(text("DELETE FROM unified.sessions WHERE token_digest = :digest"),
               {"digest": identity.digest(creds.credentials)})
    db.commit()


@router.get("/people")
def people(db: Session = Depends(get_db), _: dict = Depends(_admin)) -> dict:
    return identity.directory(db)


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(strict=True, ge=0)
    itsp: StrictBool
    shop: StrictBool
    shop_user_id: UUID | None
    shop_role: Literal["user", "admin"]
    can_view_purchase: StrictBool
    confirm_inactive: StrictBool = False


@router.put("/people/{user_id}")
def update_person(user_id: int, body: MembershipUpdate, ident: dict = Depends(_admin),
                  creds: HTTPAuthorizationCredentials = Depends(auth._bearer),
                  db: Session = Depends(get_db)) -> dict:
    if not (body.itsp or body.shop):
        raise HTTPException(422, "至少保留一个模块，停用整个人员请使用账号管理")
    if body.can_view_purchase and (not body.shop or body.shop_role == "admin"):
        raise HTTPException(422, "采购价只能单独授权给启用的商城普通成员")

    # 与账号批量管理按同一顺序取锁。锁后复核实名、版本和有效的管理员名额。
    actor_id = ident["modules"]["id"]
    users = db.scalars(select(SysUser).where(SysUser.id.in_([actor_id, user_id]))
                       .order_by(SysUser.username).with_for_update()
                       .execution_options(populate_existing=True))
    locked = {user.id: user for user in users}
    identity.lock_shop_admins(db)
    fresh = auth.verify_token_db(creds.credentials, db)
    if not fresh["modules"]["manage"]:
        raise HTTPException(403, "需要实名主站管理员权限")
    before = identity.person(db, user_id)
    if body.version != before["version"]:
        raise HTTPException(409, "账号权限已变更，请刷新后重试")
    target = locked[user_id]
    if not identity.is_personal_account(target.username):
        raise HTTPException(403, "保留账号不可关联商城人员")
    if before["pending"]:
        raise HTTPException(409, "待激活关联尚未生效，请先启用主站账号再调整商城权限")
    stage_existing = (not target.is_active and not before["shop_user"]
                      and body.shop and body.shop_user_id is not None)
    if body.can_view_purchase and not target.is_active and not stage_existing:
        raise HTTPException(422, "停用账号不能授予采购价，请先启用")
    bridge = get_settings().nocodb_bridge_actor_id
    if bridge is not None and body.shop_user_id == bridge:
        raise HTTPException(409, "协作桥接账号不可绑定")
    if target.role == "admin" and not body.itsp:
        raise HTTPException(409, "主站管理员须保留主站权限")
    previous = before["shop_user"]
    if previous is not None and str(body.shop_user_id) != previous["id"]:
        raise HTTPException(409, "已绑定的商城账号不可更换，可单独停用商城权限")
    if body.confirm_inactive:
        if previous or body.shop or body.shop_user_id is None:
            raise HTTPException(422, "历史停用账号须先绑定，再单独启用")
    elif not previous and not body.shop:
        if body.shop_user_id is not None:
            raise HTTPException(422, "首次绑定请启用商城模块")
        return before
    if previous and (not body.shop or body.shop_role != "admin"):
        identity.guard_shop_admin_removal(db, user_id)

    try:
        updated = db.scalar(text("""
            SELECT unified.set_membership(
                :digest, :uid, :shop_user_id, :itsp, :shop, :shop_role, :can_view_purchase,
                :confirm_inactive, CAST(:bridge AS uuid)
            )
        """), {
            **body.model_dump(), "uid": user_id, "digest": identity.digest(creds.credentials),
            "bridge": bridge,
        })
        if not updated:
            if stage_existing:
                raise HTTPException(409, "请保留原商城角色和采购价权限，启用主站账号后再调整")
            raise HTTPException(409, "商城账号不可用或存在同名账号，请刷新后明确选择")
        target.token_version += 1
        db.flush()
        after = identity.person(db, user_id)
        db.add(SysAuditLog(
            entity_type="sys_user", entity_id=user_id, action="unified_membership",
            before_json=before, after_json=after, operated_by=fresh["sub"],
            reason="调整模块成员资格与商城权限",
        ))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "商城账号已存在或已绑定，请刷新后重试") from None
    return after
