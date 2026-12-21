"""库存预览、入账、整批撤销、盘点与导出；响应不包含 SN 明细。"""

import csv
import io
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.orm import load_only, selectinload, sessionmaker

from app.auth import AdminDep, AuthDep, SessionDep, can_view_purchase_prices
from app.inventory_models import WorkbookArchive, WorkbookArchiveRow
from app.inventory_schemas import (
    MAX_FILE_BYTES,
    ArchivePage,
    ArchiveRowPage,
    ImportBatchResponse,
    ImportConfiguration,
    ImportPage,
    PriceReferenceResponse,
    RevertInput,
    SkippedImportPage,
    StockAdjust,
    StockLedgerPage,
)
from app.models import PN, SKU, Image, ImportBatch, StockTxn
from app.schemas import SkuResponse
from app.services.gallery import StorageDep
from app.services.import_adapter import (
    ImportAdapter,
    ImportNotConfigured,
    InvalidImportFile,
    get_import_adapter,
)
from app.services.inventory import adjust_stock, confirm_import, preview_import, revert_import
from app.services.price_reference import (
    PriceReferenceAmbiguous,
    PriceReferenceProvider,
    PriceReferenceUnavailable,
    get_price_provider,
)
from app.stock_guard import LEGACY_DISABLED, accepts_unbound, require_unbound

router = APIRouter(tags=["库存"])
AdapterDep = Annotated[ImportAdapter, Depends(get_import_adapter)]
PriceDep = Annotated[PriceReferenceProvider, Depends(get_price_provider)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/imports/config", response_model=ImportConfiguration)
def import_configuration(auth: AuthDep, adapter: AdapterDep, database: SessionDep):
    if not accepts_unbound(database):
        return ImportConfiguration(configured=False, adapter_version=None, message=LEGACY_DISABLED)
    return ImportConfiguration(
        configured=adapter.configured,
        adapter_version=adapter.version if adapter.configured else None,
        message=getattr(adapter, "message", "模板已配置，可先预览再确认入库")
        if adapter.configured
        else "等待业务方 Excel 样例确认列映射，当前不能入账",
    )


@router.post("/imports/preview", response_model=ImportBatchResponse, status_code=201)
async def preview(
    request: Request,
    database: SessionDep,
    auth: AuthDep,
    adapter: AdapterDep,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
):
    require_unbound(database)
    if not adapter.configured:
        raise HTTPException(503, "等待业务方 Excel 样例确认列映射，当前不能入账")
    if "/" in filename or "\\" in filename or any(ord(c) < 32 for c in filename):
        raise HTTPException(422, "文件名无效")
    actor_id = auth.user.id
    database.rollback()
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(413, "导入文件不能超过 10 MiB")
    if not content:
        raise HTTPException(422, "导入文件不能为空")
    try:
        return await run_in_threadpool(
            preview_import,
            database,
            content=bytes(content),
            filename=filename,
            actor_id=actor_id,
            adapter=adapter,
        )
    except ImportNotConfigured:
        raise HTTPException(503, "等待业务方 Excel 样例确认列映射，当前不能入账") from None
    except InvalidImportFile as error:
        raise HTTPException(422, str(error)) from None


@router.get("/imports", response_model=ImportPage)
def list_imports(database: SessionDep, auth: AuthDep, page: Page = 1, page_size: PageSize = 20):
    return ImportPage(
        items=database.scalars(
            select(ImportBatch)
            .order_by(ImportBatch.created_at.desc(), ImportBatch.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all(),
        total=database.scalar(select(func.count()).select_from(ImportBatch)),
        page=page,
        page_size=page_size,
    )


@router.get("/imports/{batch_id}", response_model=ImportBatchResponse)
def get_import(batch_id: UUID, database: SessionDep, auth: AuthDep):
    batch = database.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "导入批次不存在")
    return batch


@router.get("/imports/{batch_id}/skipped-rows", response_model=SkippedImportPage)
def get_skipped_import_rows(
    batch_id: UUID,
    database: SessionDep,
    auth: AuthDep,
    page: Page = 1,
    page_size: PageSize = 20,
):
    total = database.scalar(select(ImportBatch.skipped_count).where(ImportBatch.id == batch_id))
    if total is None:
        raise HTTPException(404, "导入批次不存在")
    entries = (
        func.jsonb_array_elements(ImportBatch.skipped_rows)
        .table_valued("value", with_ordinality="position")
        .render_derived()
    )
    items = (
        database.scalars(
            select(entries.c.value)
            .select_from(ImportBatch)
            .join(entries, true())
            .where(ImportBatch.id == batch_id)
            .order_by(entries.c.position)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        if total
        else []
    )
    return SkippedImportPage(items=items, total=total, page=page, page_size=page_size)


@router.post("/imports/{batch_id}/confirm", response_model=ImportBatchResponse)
def confirm(batch_id: UUID, database: SessionDep, auth: AuthDep):
    return confirm_import(
        database,
        batch_id=batch_id,
        actor_id=auth.user.id,
    )


@router.post("/imports/{batch_id}/revert", response_model=ImportBatchResponse)
def revert(batch_id: UUID, payload: RevertInput, database: SessionDep, auth: AuthDep):
    return revert_import(database, batch_id=batch_id, actor_id=auth.user.id, reason=payload.reason)


@router.post("/sku/{sku_id}/adjust", response_model=SkuResponse)
def adjust(sku_id: UUID, payload: StockAdjust, database: SessionDep, auth: AuthDep):
    return adjust_stock(database, sku_id=sku_id, actor_id=auth.user.id, **payload.model_dump())


@router.get("/sku/{sku_id}/ledger", response_model=StockLedgerPage)
def ledger(
    sku_id: UUID, database: SessionDep, auth: AuthDep, page: Page = 1, page_size: PageSize = 20
):
    if database.get(SKU, sku_id) is None:
        raise HTTPException(404, "商品不存在")
    return StockLedgerPage(
        items=database.scalars(
            select(StockTxn)
            .where(StockTxn.sku_id == sku_id)
            .order_by(StockTxn.created_at.desc(), StockTxn.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all(),
        total=database.scalar(
            select(func.count()).select_from(StockTxn).where(StockTxn.sku_id == sku_id)
        ),
        page=page,
        page_size=page_size,
    )


def _cell(value, *, pn=False) -> str:
    text = str(value)
    stripped = text.lstrip()
    # 正负电压及普通短横线PN保留；仅转义函数、引用或运算等公式样式。
    signed_formula = (
        len(stripped) > 1
        and stripped[0] in "+-"
        and not (pn and stripped[0] == "-")
        and not stripped[1].isdecimal()
        and not stripped[1].isspace()
        and (
            any(character in stripped[1:] for character in "()[]=|!*/^&<>\"'")
            or re.search(r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]*[+-]", stripped[1:])
        )
    )
    # 外沿空格不绕过公式检查；原值及前导tab/CR/LF防护继续保留。
    return (
        "'" + text
        if stripped.startswith(("=", "@")) or signed_formula or text.startswith(("\t", "\r", "\n"))
        else text
    )


@router.get("/exports/{kind}.csv")
def export_csv(
    kind: Literal["stock", "products", "pending-pn"],
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    # 流开始后请求会话可能已关闭，使用独立快照；每批只保留200个PN。
    sessions = sessionmaker(bind=database.get_bind(), expire_on_commit=False)

    def stream():
        from app.services.catalog_tasks import completeness_conditions

        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(
            [
                "PN",
                "好坏件",
                "在库数量",
                "品牌",
                "品类",
                "标题",
                "描述",
                "补全状态",
                "主图链接（临时有效）",
            ]
        )
        yield "\ufeff" + output.getvalue()
        output.seek(0)
        output.truncate(0)
        with sessions() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            pn_order = PN.pn_norm.collate("C")
            statement = (
                select(PN)
                .where(PN.merged_into_id.is_(None), PN.catalog_active.is_(True))
                .options(
                    load_only(PN.pn_norm, PN.brand, PN.category_major, PN.fill_status),
                    selectinload(PN.skus).load_only(
                        SKU.grade, SKU.qty_on_hand, SKU.title, SKU.description
                    ),
                )
                .order_by(pn_order, PN.id)
            )
            if kind == "pending-pn":
                missing, conflict = completeness_conditions()
                statement = statement.where(missing | conflict)
            cursor = None
            while True:
                page = statement
                if cursor:
                    page = page.where(
                        or_(pn_order > cursor[0], and_(pn_order == cursor[0], PN.id > cursor[1]))
                    )
                products = session.scalars(page.limit(200)).all()
                if not products:
                    break
                main_by_pn = {}
                if kind == "products":
                    # 每批每PN最多一张通用主图；库存/待填导出不读取图库。
                    ranked = (
                        select(
                            Image.pn_id,
                            Image.oss_key,
                            func.row_number()
                            .over(
                                partition_by=Image.pn_id,
                                order_by=(Image.sort_order, Image.created_at, Image.id),
                            )
                            .label("position"),
                        )
                        .where(
                            Image.pn_id.in_([pn.id for pn in products]),
                            Image.status == "gallery",
                            Image.is_defect.is_(False),
                            Image.deleted_at.is_(None),
                        )
                        .subquery()
                    )
                    main_by_pn = dict(
                        session.execute(
                            select(ranked.c.pn_id, ranked.c.oss_key).where(ranked.c.position == 1)
                        ).all()
                    )
                for pn in products:
                    main_key = main_by_pn.get(pn.id)
                    image_url = storage.signed_get(main_key) if main_key else ""
                    for sku in pn.skus:
                        writer.writerow(
                            [
                                _cell(value, pn=index == 0)
                                for index, value in enumerate(
                                    [
                                        pn.pn_norm,
                                        "好件" if sku.grade == "good" else "坏件",
                                        sku.qty_on_hand,
                                        pn.brand,
                                        pn.category_major,
                                        sku.title,
                                        sku.description,
                                        pn.fill_status,
                                        image_url,
                                    ]
                                )
                            ]
                        )
                    yield output.getvalue()
                    output.seek(0)
                    output.truncate(0)
                cursor = (products[-1].pn_norm, products[-1].id)
                session.expunge_all()

    return StreamingResponse(
        stream(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{kind}.csv"',
            "Cache-Control": "no-store",
        },
    )


# 采购价按人可见且授权随请求即时变化（含从可见变为不可见），任何中间缓存
# 不得存储该接口的响应；与 CSV 导出同为 no-store，再加 private 禁止共享缓存。
PRICE_REF_NO_STORE_HEADERS = {"Cache-Control": "no-store, private"}


@router.get("/pn/{pn_id}/price-ref", response_model=PriceReferenceResponse)
def price_ref(
    pn_id: UUID, database: SessionDep, auth: AuthDep, provider: PriceDep, response: Response
):
    response.headers["Cache-Control"] = "no-store, private"
    pn = database.get(PN, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在", headers=PRICE_REF_NO_STORE_HEADERS)
    pn_norm = pn.pn_norm
    # 管理员或被授权员工可见采购价；在 rollback 使 ORM 过期前读取权限。
    purchase_restricted = not can_view_purchase_prices(auth.user)
    database.rollback()
    try:
        result = provider.get_prices(pn_norm)
    except PriceReferenceAmbiguous:
        raise HTTPException(
            409,
            "该 PN 在主数据库中对应多个型号，无法给出参考价",
            headers=PRICE_REF_NO_STORE_HEADERS,
        ) from None
    except PriceReferenceUnavailable:
        raise HTTPException(
            503,
            "参考价只读数据源未配置或暂不可用；参考价不等于定价",
            headers=PRICE_REF_NO_STORE_HEADERS,
        ) from None
    return PriceReferenceResponse(
        pn=result.pn,
        prices=[
            price for price in result.prices if not purchase_restricted or price.kind == "sale"
        ],
        reference_only=result.reference_only,
        purchase_restricted=purchase_restricted,
        calculation=result.calculation,
    )


@router.get("/import-archives", response_model=ArchivePage)
def list_archives(database: SessionDep, auth: AdminDep, page: Page = 1, page_size: PageSize = 20):
    return ArchivePage(
        items=database.scalars(
            select(WorkbookArchive)
            .order_by(WorkbookArchive.created_at.desc(), WorkbookArchive.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all(),
        total=database.scalar(select(func.count()).select_from(WorkbookArchive)),
        page=page,
        page_size=page_size,
    )


def _archive_page(database, archive, sheet_name, page, page_size):
    statement = select(WorkbookArchiveRow).where(WorkbookArchiveRow.archive_id == archive.id)
    if sheet_name is not None:
        statement = statement.where(WorkbookArchiveRow.sheet_name == sheet_name)
    return ArchiveRowPage(
        archive=archive,
        items=database.scalars(
            statement.order_by(WorkbookArchiveRow.sheet_name, WorkbookArchiveRow.row_number)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all(),
        total=database.scalar(select(func.count()).select_from(statement.subquery())),
        page=page,
        page_size=page_size,
    )


@router.get("/import-archives/{archive_id}/raw-rows", response_model=ArchiveRowPage)
def archived_rows(
    archive_id: UUID,
    database: SessionDep,
    auth: AdminDep,
    sheet_name: str | None = None,
    page: Page = 1,
    page_size: PageSize = 20,
):
    archive = database.get(WorkbookArchive, archive_id)
    if archive is None:
        raise HTTPException(404, "原始工作簿档案不存在")
    return _archive_page(database, archive, sheet_name, page, page_size)


@router.get("/imports/{batch_id}/raw-rows", response_model=ArchiveRowPage)
def batch_archived_rows(
    batch_id: UUID,
    database: SessionDep,
    auth: AdminDep,
    sheet_name: str | None = None,
    page: Page = 1,
    page_size: PageSize = 20,
):
    archive = database.scalar(select(WorkbookArchive).where(WorkbookArchive.batch_id == batch_id))
    if archive is None:
        raise HTTPException(404, "原始工作簿尚未留档")
    return _archive_page(database, archive, sheet_name, page, page_size)
