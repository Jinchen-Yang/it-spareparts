"""itsp 图库集成的鉴权、part 映射、幂等与外部操作人留档。"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.integration_models import IntegrationRequestLog
from app.models import PN, CatalogPartLink, Image, UploadSession, User, now_utc
from app.services.alias_guard import assert_pn_writable

ACTOR_SYSTEM = "itsp"
INTEGRATION_USERNAME = "itsp-gallery-integration"
_REQUEST_ID_HEADER = "X-Request-Id"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# URL 编码最坏情况：64 个 4 字节字符各编码为 12 个字符。
_MAX_ENCODED_ACTOR_USER = 768


@dataclass(frozen=True)
class IntegrationContext:
    actor_system: str
    actor_user: str
    request_id: UUID | None
    method: str
    path: str

    @property
    def actor_label(self) -> str:
        return f"{self.actor_system}:{self.actor_user}"


def _unauthorized() -> HTTPException:
    return HTTPException(401, "服务密钥无效")


def _bad_header(message: str) -> HTTPException:
    return HTTPException(400, message)


def _configured_hash(request: Request) -> str:
    settings = request.app.state.settings
    configured = settings.gallery_integration_token_sha256.get_secret_value().strip().lower()
    # 未配置或误填非 SHA-256 时整组关闭，避免把明文密钥当成合法配置。
    if not _SHA256_HEX.fullmatch(configured):
        raise HTTPException(503, "图库集成接口未配置")
    return configured


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not token or " " in token:
        raise _unauthorized()
    return token


def _actor_system(request: Request) -> str:
    value = request.headers.get("X-Actor-System")
    if value is None or not value.strip():
        raise _bad_header("缺少 X-Actor-System 请求头")
    value = value.strip()
    if value != ACTOR_SYSTEM:
        raise _bad_header("X-Actor-System 只允许 itsp")
    return value


def _actor_user(request: Request) -> str:
    raw = request.headers.get("X-Actor-User")
    if raw is None or not raw:
        raise _bad_header("缺少 X-Actor-User 请求头")
    if len(raw) > _MAX_ENCODED_ACTOR_USER:
        raise _bad_header("X-Actor-User 编码后过长")
    try:
        value = unquote(raw, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise _bad_header("X-Actor-User 不是有效的 URL 编码") from None
    if not 1 <= len(value) <= 64 or value != value.strip():
        raise _bad_header("X-Actor-User 解码后必须为 1–64 个字符")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise _bad_header("X-Actor-User 不能包含控制字符")
    return value


def _request_id(request: Request) -> UUID | None:
    raw = request.headers.get(_REQUEST_ID_HEADER)
    if raw is None:
        if request.method not in _SAFE_METHODS:
            raise _bad_header("写请求缺少 X-Request-Id 请求头")
        return None
    try:
        return UUID(raw.strip())
    except (ValueError, AttributeError):
        raise _bad_header("X-Request-Id 必须是 UUID") from None


def require_gallery_integration(request: Request) -> IntegrationContext:
    """先确认能力已配置，再校验服务密钥与转交身份；GET 不要求幂等键。"""
    configured = _configured_hash(request)
    token = _bearer_token(request)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(configured, digest):
        raise _unauthorized()
    return IntegrationContext(
        actor_system=_actor_system(request),
        actor_user=_actor_user(request),
        request_id=_request_id(request),
        method=request.method,
        path=request.url.path,
    )


IntegrationDep = Annotated[IntegrationContext, Depends(require_gallery_integration)]


def _service_account_id(user: User | None) -> UUID | None:
    # 同名真实账号绝不能被当作集成票据所有者；只接受明确停用的普通用户。
    if user is None or user.active or user.role != "user":
        return None
    return user.id


def integration_actor_id(database: Session) -> UUID:
    """图库集成只借这个服务账号承担上传会话外键；审计和图片归属始终留空。"""
    user = database.scalar(select(User).where(User.username == INTEGRATION_USERNAME))
    if user is not None:
        user_id = _service_account_id(user)
        if user_id is None:
            raise HTTPException(503, "图库集成服务账号状态异常")
        return user_id
    statement = (
        pg_insert(User)
        .values(
            id=uuid4(),
            username=INTEGRATION_USERNAME,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            display_name="itsp 图库集成（系统）",
            role="user",
            active=False,
            can_view_purchase=False,
            created_at=now_utc(),
        )
        .on_conflict_do_nothing(index_elements=[User.username])
        .returning(User.id)
    )
    user_id = database.scalar(statement)
    if user_id is None:
        user = database.scalar(select(User).where(User.username == INTEGRATION_USERNAME))
        user_id = _service_account_id(user)
    if user_id is None:
        raise HTTPException(503, "图库集成服务账号初始化失败")
    return user_id


def existing_integration_actor_id(database: Session) -> UUID | None:
    user = database.scalar(select(User).where(User.username == INTEGRATION_USERNAME))
    return _service_account_id(user)


def _part_statement(part_id: int, *, lock: bool):
    statement = (
        select(PN)
        .join(CatalogPartLink, CatalogPartLink.pn_id == PN.id)
        .where(
            CatalogPartLink.source_namespace == ACTOR_SYSTEM,
            CatalogPartLink.part_id == part_id,
            CatalogPartLink.status == "active",
            PN.merged_into_id.is_(None),
            PN.catalog_active.is_(True),
        )
    )
    if lock:
        statement = statement.with_for_update(of=PN).execution_options(populate_existing=True)
    return statement


def resolve_part_pn(database: Session, part_id: int) -> PN:
    pn = database.scalar(_part_statement(part_id, lock=False))
    if pn is None:
        raise HTTPException(404, "商品不存在")
    return pn


def lock_part_pn(database: Session, part_id: int) -> PN:
    pn = database.scalar(_part_statement(part_id, lock=True))
    if pn is None:
        raise HTTPException(404, "商品不存在")
    assert_pn_writable(database, pn)
    return pn


def _image_product_statement(pn_id, *, lock: bool):
    statement = (
        select(PN)
        .join(CatalogPartLink, CatalogPartLink.pn_id == PN.id)
        .where(
            PN.id == pn_id,
            CatalogPartLink.source_namespace == ACTOR_SYSTEM,
            CatalogPartLink.status == "active",
            PN.merged_into_id.is_(None),
            PN.catalog_active.is_(True),
        )
    )
    if lock:
        statement = statement.with_for_update(of=PN).execution_options(populate_existing=True)
    return statement


def lock_linked_image(database: Session, image_id: UUID) -> tuple[PN, Image]:
    """图片必须属于一个在 catalog_part_link 中有 active 映射的有效商品。"""
    image = database.get(Image, image_id)
    if image is None:
        raise HTTPException(404, "图片不存在")
    pn = database.scalar(_image_product_statement(image.pn_id, lock=True))
    if pn is None:
        raise HTTPException(404, "图片不存在")
    assert_pn_writable(database, pn)
    database.refresh(image)
    if image.status in {"deleted", "processing"}:
        raise HTTPException(404, "图片不存在")
    return pn, image


def replay_if_recorded(database: Session, context: IntegrationContext) -> Response | None:
    if context.request_id is None:
        return None
    row = database.get(IntegrationRequestLog, context.request_id)
    if row is None:
        return None
    if (
        row.actor_system != context.actor_system
        or row.actor_user != context.actor_user
        or row.method != context.method
        or row.path != context.path
    ):
        raise HTTPException(409, "请求编号已用于其他请求")
    return _replay_response(row)


def _replay_response(row: IntegrationRequestLog) -> Response:
    headers = {}
    if isinstance(row.response_json, dict):
        revision = row.response_json.get("gallery_revision")
        if isinstance(revision, int):
            headers["ETag"] = f'"{revision}"'
    if row.status_code == 204:
        return Response(status_code=204, headers=headers)
    return JSONResponse(status_code=row.status_code, content=row.response_json, headers=headers)


def record_request(
    database: Session, context: IntegrationContext, status_code: int, body: dict
) -> None:
    if context.request_id is None:
        raise ValueError("写请求缺少幂等键")
    database.add(
        IntegrationRequestLog(
            request_id=context.request_id,
            actor_system=context.actor_system,
            actor_user=context.actor_user,
            method=context.method,
            path=context.path,
            status_code=status_code,
            response_json=body,
        )
    )


def commit_or_replay(database: Session, context: IntegrationContext) -> Response | None:
    """提交业务写入与留档；并发同号请求由唯一键收敛到首次成功结果。"""
    try:
        database.commit()
    except IntegrityError:
        database.rollback()
        replay = replay_if_recorded(database, context)
        if replay is None:
            raise
        return replay
    return None


def external_audit_detail(context: IntegrationContext, **extra) -> dict:
    return {
        "actor": context.actor_label,
        "request_id": str(context.request_id) if context.request_id is not None else None,
        **extra,
    }


def require_upload_part(
    database: Session, upload_id: UUID, pn: PN, actor_id: UUID | None
) -> None:
    ticket = database.get(UploadSession, upload_id)
    if ticket is None or actor_id is None or ticket.user_id != actor_id:
        raise HTTPException(404, "上传会话不存在")
    if ticket.target_pn_id is not None and ticket.target_pn_id != pn.id:
        raise HTTPException(404, "上传会话不属于该商品")


