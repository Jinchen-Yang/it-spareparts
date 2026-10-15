"""库存预览、入账、整批撤销、盘点与导出；响应不包含 SN 明细。"""

import csv
import io
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy import func, select, true
from sqlalchemy.orm import selectinload

from app.auth import AdminDep, AuthDep, SessionDep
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
    PriceReferenceProvider,
    PriceReferenceUnavailable,
    get_price_provider,
)

router = APIRouter(tags=["库存"])
AdapterDep = Annotated[ImportAdapter, Depends(get_import_adapter)]
PriceDep = Annotated[PriceReferenceProvider, Depends(get_price_provider)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/imports/config", response_model=ImportConfiguration)
def import_configuration(auth: AuthDep, adapter: AdapterDep):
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


def _cell(value) -> str:
    text = str(value)
    # 防 Excel 把商品描述/PN 解释为公式；制表和回车也会触发电子表格公式解析。
    return (
        "'" + text
        if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n"))
        else text
    )


@router.get("/exports/{kind}.csv")
def export_csv(
    kind: Literal["stock", "products", "pending-pn"],
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    statement = (
        select(PN)
        .where(PN.merged_into_id.is_(None), PN.catalog_active.is_(True))
        .options(selectinload(PN.skus))
        .order_by(PN.pn_norm)
    )
    # 有界导出防止全库意外占满内存；后续大批量可改后台导出，不静默截断。
    products = database.scalars(statement.limit(10001)).all()
    if len(products) > 10000:
        raise HTTPException(413, "导出超过 10000 个 PN，请联系管理员分批导出")
    if kind == "pending-pn":
        from app.services.catalog_tasks import completeness

        products = [pn for pn in products if not completeness(pn)["complete"]]
    main_by_pn = {}
    if kind == "products" and products:
        # 数据库窗口函数每个 PN 最多返回一张通用主图，库存导出不读取图库。
        ranked = (
            select(
                Image.id,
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
            )
            .subquery()
        )
        main_by_pn = {
            image.pn_id: image
            for image in database.scalars(
                select(Image).join(ranked, ranked.c.id == Image.id).where(ranked.c.position == 1)
            ).all()
        }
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
    for pn in products:
        main = main_by_pn.get(pn.id)
        image_url = storage.signed_get(main.oss_key) if main else ""
        for sku in pn.skus:
            writer.writerow(
                [
                    _cell(value)
                    for value in [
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
                ]
            )
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{kind}.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/pn/{pn_id}/price-ref", response_model=PriceReferenceResponse)
def price_ref(pn_id: UUID, database: SessionDep, auth: AuthDep, provider: PriceDep):
    pn = database.get(PN, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    pn_norm = pn.pn_norm
    # 当前只有 admin/user，无独立采购价授权；在 rollback 使 ORM 过期前读取权限。
    purchase_restricted = auth.user.role != "admin"
    database.rollback()
    try:
        result = provider.get_prices(pn_norm)
    except PriceReferenceUnavailable:
        raise HTTPException(503, "参考价只读数据源未配置或暂不可用；参考价不等于定价") from None
    return PriceReferenceResponse(
        pn=result.pn,
        prices=[
            price for price in result.prices if not purchase_restricted or price.kind == "sale"
        ],
        reference_only=result.reference_only,
        purchase_restricted=purchase_restricted,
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
