"""FastAPI 应用入口。"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.agents import router as agents_router
from app.api.aliases import router as aliases_router
from app.api.auth import router as auth_router
from app.api.bundles import router as bundles_router
from app.api.catalog_tasks import router as catalog_tasks_router
from app.api.collaboration import router as collaboration_router
from app.api.cycle_sell_admin import router as cycle_sell_admin_router
from app.api.health import router as health_router
from app.api.images import router as images_router
from app.api.inbox import router as inbox_router
from app.api.integrations_catalog import router as integrations_catalog_router
from app.api.integrations_cycle import router as integrations_cycle_router
from app.api.integrations_gallery import router as integrations_gallery_router
from app.api.inventory import router as inventory_router
from app.api.model_parts import router as model_parts_router
from app.api.model_parts_files import router as model_parts_files_router
from app.api.model_parts_images import router as model_parts_images_router
from app.api.nocodb_access import router as nocodb_access_router
from app.api.pn import router as pn_router
from app.api.pn_master import router as pn_master_router
from app.api.recognize import router as recognize_router
from app.api.return_handoffs import router as return_handoffs_router
from app.api.system import router as system_router
from app.api.uploads import router as uploads_router
from app.api.users import router as users_router
from app.api.warehouse import router as warehouse_router
from app.api.xgj_inventory import router as xgj_inventory_router
from app.api.xgj_orders import exclude_order_callback
from app.api.xgj_orders import router as xgj_orders_router
from app.config import Settings, get_settings
from app.db import Database
from app.http_access import HttpAccessMiddleware
from app.services.cloud_images import CloudImages, create_cloud_images
from app.services.cloud_service import CloudPaused
from app.services.import_adapter import ImportAdapter
from app.services.project_ledger import ProjectLedgerImportAdapter
from app.services.storage import (
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    Storage,
    StorageError,
    create_storage,
)
from app.services.vision import (
    VisionAdapter,
    VisionAuthenticationFailed,
    VisionBalanceInsufficient,
    VisionBusy,
    VisionError,
    VisionInvalidResponse,
    VisionNotConfigured,
    VisionTimeout,
    create_vision,
)
from app.services.warehouse import WarehouseError
from app.services.xianguanjia import HeldPublisher
from app.xgj.store import StoreListings


@asynccontextmanager
async def _store_warmup(listings: StoreListings) -> AsyncIterator[None]:
    listings.start_background_warmup()
    yield


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    storage: Storage | None = None,
    vision: VisionAdapter | None = None,
    cloud_images: CloudImages | None = None,
    import_adapter: ImportAdapter | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    logging.getLogger("uvicorn.access").addFilter(exclude_order_callback)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=settings.log_level)
        application.state.settings = settings
        application.state.xgj_store_listings = StoreListings(settings)
        warmup = _store_warmup(application.state.xgj_store_listings)
        if settings.unified_mode and settings.app_env == "production":
            # 与独立任务进程共用统一生产模板只读挂载的放行模块。
            from worker_gate import gated_tasks

            warmup = gated_tasks(warmup)
        application.state.database = database or Database(settings)
        application.state.database.configure_inventory(settings)
        application.state.storage = storage if storage is not None else create_storage(settings)
        application.state.cloud_images = (
            cloud_images
            if cloud_images is not None
            else create_cloud_images(
                settings, application.state.storage, sessions=application.state.database.sessions
            )
        )
        application.state.vision = vision if vision is not None else create_vision(settings)
        try:
            async with warmup:
                yield
        finally:
            if database is None:
                application.state.database.dispose()

    application = FastAPI(
        title="PN 图库与库存 API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    )
    application.add_middleware(HttpAccessMiddleware, service="shop")
    application.state.listing_publisher = HeldPublisher()
    application.state.import_adapter = (
        import_adapter if import_adapter is not None else ProjectLedgerImportAdapter()
    )

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_request, error: RequestValidationError):
        # 默认 422 的 input/ctx 可能包含密码；保留前端定位字段所需的错误结构。
        details = [
            {"loc": item["loc"], "msg": item["msg"], "type": item["type"]}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    @application.exception_handler(WarehouseError)
    async def warehouse_failure(_request, error: WarehouseError):
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": error.detail, "code": error.code},
            headers={"Cache-Control": "no-store"},
        )

    @application.exception_handler(StorageError)
    async def storage_failure(_request, error: StorageError):
        code = (
            413
            if isinstance(error, ObjectTooLarge)
            else 409
            if isinstance(error, ObjectConflict)
            else 404
            if isinstance(error, ObjectNotFound)
            else 503
        )
        return JSONResponse(
            status_code=code,
            content={
                "detail": str(error) or "图片存储暂不可用，请稍后重试",
                **(
                    {"code": "cloud_paused", "reason_code": error.reason_code}
                    if isinstance(error, CloudPaused)
                    else {}
                ),
            },
        )

    @application.exception_handler(VisionError)
    async def vision_failure(_request, error: VisionError):
        # 上游错误、密钥、图片和模型原文不能进入响应，包括测试或后续适配器的异常参数。
        code, detail = (
            (503, "视觉识别尚未配置，请手动输入 PN 或联系管理员")
            if isinstance(error, VisionNotConfigured)
            else (503, VisionAuthenticationFailed.message)
            if isinstance(error, VisionAuthenticationFailed)
            else (503, VisionBalanceInsufficient.message)
            if isinstance(error, VisionBalanceInsufficient)
            else (429, "识别请求较多，请稍后重试")
            if isinstance(error, VisionBusy)
            else (504, "视觉识别超时，请重试或手动输入 PN")
            if isinstance(error, VisionTimeout)
            else (502, "视觉识别结果无效，请重试或手动输入 PN")
            if isinstance(error, VisionInvalidResponse)
            else (503, "视觉识别暂不可用，请重试或手动输入 PN")
        )
        return JSONResponse(
            status_code=code,
            content={"detail": detail},
            headers={"Retry-After": "1"} if code == 429 else None,
        )

    application.include_router(health_router, prefix="/api")
    application.include_router(system_router, prefix="/api")
    application.include_router(auth_router, prefix="/api")
    application.include_router(users_router, prefix="/api")
    application.include_router(pn_router, prefix="/api")
    application.include_router(pn_master_router, prefix="/api")
    application.include_router(agents_router, prefix="/api")
    application.include_router(uploads_router, prefix="/api")
    application.include_router(images_router, prefix="/api")
    application.include_router(inbox_router, prefix="/api")
    application.include_router(catalog_tasks_router, prefix="/api")
    application.include_router(bundles_router, prefix="/api")
    application.include_router(recognize_router, prefix="/api")
    application.include_router(inventory_router, prefix="/api")
    application.include_router(model_parts_router, prefix="/api")
    application.include_router(model_parts_files_router, prefix="/api")
    application.include_router(model_parts_images_router, prefix="/api")
    application.include_router(integrations_gallery_router, prefix="/api")
    application.include_router(integrations_catalog_router, prefix="/api")
    application.include_router(integrations_cycle_router, prefix="/api")
    application.include_router(cycle_sell_admin_router, prefix="/api")
    application.include_router(warehouse_router, prefix="/api")
    application.include_router(return_handoffs_router, prefix="/api")
    application.include_router(xgj_orders_router, prefix="/api")
    application.include_router(xgj_inventory_router, prefix="/api")
    application.include_router(collaboration_router, prefix="/api")
    application.include_router(nocodb_access_router, prefix="/api")
    application.include_router(aliases_router, prefix="/api")
    return application


app = create_app()
