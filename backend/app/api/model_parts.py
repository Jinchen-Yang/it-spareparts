"""员工查看统一机型目录，itsp 只能读取其 part_id 对应的商城在手数。"""

import hmac
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from app.auth import AuthDep, SessionDep
from app.models import now_utc
from app.services.model_parts import (
    DTO,
    CatalogUnavailable,
    MasterCatalog,
    MasterCatalogV2,
    MasterCatalogV3,
    StockItem,
    StockQuery,
    dedicated_credentials,
    fetch_master_catalog,
    hash_token,
    read_stock,
)

router = APIRouter(tags=["机型备件池"])
NO_STORE = {"Cache-Control": "no-store"}
MAX_BODY = 64 * 1024


class CatalogView(DTO):
    catalog: MasterCatalog | MasterCatalogV2 | MasterCatalogV3
    canMaintain: Literal[False]
    maintenanceUrl: str | None
    stockStatus: Literal["live", "unavailable"]
    stockAsOf: datetime | None


class StockReply(DTO):
    items: list[StockItem]
    asOf: datetime


def require_stock_token(request: Request) -> None:
    _, expected = dedicated_credentials(request.app.state.settings)
    if not expected:
        raise HTTPException(503, "机型库存接口未启用", headers=NO_STORE)
    scheme, separator, token = request.headers.get("authorization", "").partition(" ")
    if (
        not separator
        or scheme.lower() != "bearer"
        or not 32 <= len(token) <= 256
        or not all(0x21 <= ord(c) <= 0x7E for c in token)
        or not hmac.compare_digest(hash_token(token), expected)
    ):
        raise HTTPException(
            401,
            "机型库存读取凭据无效",
            headers={**NO_STORE, "WWW-Authenticate": "Bearer"},
        )


async def stock_query(
    request: Request, _: Annotated[None, Depends(require_stock_token)]
) -> StockQuery:
    try:
        length = request.headers.get("content-length")
        if length is not None and not 0 <= int(length) <= MAX_BODY:
            raise HTTPException(413, "库存批次内容过大", headers=NO_STORE)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise HTTPException(413, "库存批次内容过大", headers=NO_STORE)
            body.extend(chunk)
        return StockQuery.model_validate_json(body)
    except ValueError:
        raise HTTPException(
            422, "请提供最多 1000 个十进制备件身份字符串", headers=NO_STORE
        ) from None


@router.post(
    "/integrations/model-parts/v1/stock",
    response_model=StockReply,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": StockQuery.model_json_schema()},
            },
        }
    },
)
def integration_stock(
    query: Annotated[StockQuery, Depends(stock_query)], database: SessionDep, response: Response
):
    response.headers.update(NO_STORE)
    stamp = now_utc()
    try:
        quantities = read_stock(database, query.partIds)
    except SQLAlchemyError:
        raise HTTPException(503, "商城库存暂不可用", headers=NO_STORE) from None
    return StockReply(
        asOf=stamp,
        items=[StockItem(partId=pid, good=g, bad=b) for pid, (g, b) in quantities.items()],
    )


def _read_catalog(
    request: Request, response: Response, database, version: int, *, groups: bool = False
):
    settings = request.app.state.settings
    response.headers.update(NO_STORE)
    # 完成账号校验后释放连接，再等待主库目录。
    database.close()
    try:
        result = fetch_master_catalog(settings, version=version, groups=groups)
    except CatalogUnavailable as exc:
        raise HTTPException(503, str(exc), headers=NO_STORE) from None
    origin = settings.model_parts_itsp_web_origin
    return result, str(origin).rstrip("/") + "/model-parts" if origin else None


@router.get("/model-parts/master-catalog")
def master_catalog(
    request: Request, response: Response, auth: AuthDep, database: SessionDep
) -> dict:
    result, maintenance_url = _read_catalog(request, response, database, 3, groups=True)
    return {
        "catalog": result.model_dump(
            exclude_unset=True, exclude={"parts": {"__all__": {"good", "bad"}}}
        ),
        "canMaintain": False,
        "maintenanceUrl": maintenance_url,
    }


@router.get("/model-parts/catalog", response_model=CatalogView)
def catalog(
    request: Request,
    response: Response,
    auth: AuthDep,
    database: SessionDep,
    v: Annotated[int, Query(ge=1, le=3)] = 1,
):
    result, maintenance_url = _read_catalog(request, response, database, v)
    ids = [part.id for part in result.parts]
    stamp = now_utc()
    status = "live"
    try:
        quantities = read_stock(database, ids)
    except SQLAlchemyError:
        database.rollback()
        status, stamp = "unavailable", None
        quantities = dict.fromkeys(ids, (None, None))
    for part in result.parts:
        part.good, part.bad = quantities[part.id]
    return CatalogView(
        catalog=result,
        canMaintain=False,
        maintenanceUrl=maintenance_url,
        stockStatus=status,
        stockAsOf=stamp,
    )
