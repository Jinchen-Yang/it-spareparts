"""应用配置只从环境变量读取，不读取仓库内的密钥文件。"""

from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def validate_price_reference_endpoint(value: AnyHttpUrl) -> AnyHttpUrl:
    if (
        value.scheme != "https"
        or value.username is not None
        or value.password is not None
        or value.query is not None
        or value.fragment is not None
    ):
        raise ValueError("PRICE_REFERENCE_URL 必须为 HTTPS，且不能包含凭据、查询串或片段")
    return value


class Settings(BaseSettings):
    unified_mode: bool = False
    unified_return_handoffs_enabled: bool = False

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: SecretStr = SecretStr("postgresql+psycopg://shop:shop@localhost:5432/shop")
    session_ttl_seconds: int = Field(default=28800, ge=300, le=2592000)

    # 凭据在对应能力使用时才要求提供，启动和健康检查不访问外部服务。
    oss_endpoint: str = ""
    oss_bucket: str = ""
    oss_region: str = ""
    cloud_images_url: str = ""
    cloud_images_secret: SecretStr = SecretStr("")
    cloud_images_timeout_seconds: float = Field(default=60, ge=1, le=90)
    cloud_bundle_timeout_seconds: float = Field(default=300, ge=30, le=900)
    cloud_bundle_font_path: str = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    watermark_text: str = Field(default="", max_length=100)
    bundle_job_timeout_seconds: int = Field(default=900, ge=60, le=1800)
    oss_access_key_id: SecretStr = SecretStr("")
    oss_access_key_secret: SecretStr = SecretStr("")

    text_model_provider: str = ""
    text_model_name: str = ""
    text_model_api_key: SecretStr = SecretStr("")
    text_model_base_url: str = ""
    vision_model_provider: str = ""
    vision_model_name: str = ""
    vision_model_api_key: SecretStr = SecretStr("")
    vision_model_base_url: str = ""
    vision_model_timeout_seconds: float = Field(default=45, ge=1, le=45)
    search_model_provider: str = ""
    search_model_name: str = ""
    search_model_api_key: SecretStr = SecretStr("")
    search_model_base_url: str = ""
    research_timeout_seconds: float = Field(default=60, ge=1, le=120)
    # 金臣 2026-10-15 17:47Z 裁定默认值；新人工请求保存创建时的服务端额度。
    research_budget_tokens: int = Field(default=24000, ge=1, le=2147483647)
    # GLM/未知模型无确定视觉计费上界；保守逐图预留，只允许上调。
    research_unknown_image_tokens: int = Field(default=16386, ge=16386, le=2147483647)
    price_reference_url: AnyHttpUrl | None = None
    price_reference_token: SecretStr = SecretStr("")

    itsp_catalog_url: AnyHttpUrl | None = None
    itsp_catalog_token: SecretStr = SecretStr("")
    # 双向只读服务分别配置。前端跳转地址独立于服务容器地址。
    model_parts_itsp_catalog_url: AnyHttpUrl | None = None
    model_parts_itsp_catalog_token: SecretStr = SecretStr("")
    model_parts_stock_token_sha256: SecretStr = SecretStr("")
    model_parts_itsp_web_origin: AnyHttpUrl | None = None
    itsp_catalog_refresh_hours: int = Field(default=24, ge=1, le=168)
    # 主数据接口根地址可显式配置（演练库是 http://127.0.0.1）；未配置时沿用
    # ITSP_CATALOG_URL 同源推导，生产无需新增配置。
    itsp_base_url: AnyHttpUrl | None = None
    # 人工资料写穿主数据库：默认关闭；关闭时不构造客户端、不改变 PATCH 行为。
    pn_master_write_through: bool = False
    # itsp 已合并的墓碑是否跟随到 shop 合并；默认关闭时只计数。
    pn_master_follow_merges: bool = False
    # shop 是调用方，持有明文服务密钥；itsp 只保存其 SHA-256。
    itsp_pn_master_token: SecretStr = SecretStr("")
    # /changes 游标回退重叠窗口；重复行再按 version 去重。
    pn_master_sync_overlap_seconds: int = Field(default=600, ge=0, le=86400)
    # itsp 调用 shop 图库的服务密钥 SHA-256；为空时整组接口 503（默认关闭）。
    gallery_integration_token_sha256: SecretStr = SecretStr("")
    # 即时单身份目录通知独立凭据；不接受图库服务密钥或员工登录态。
    catalog_sync_enabled: bool = False
    catalog_sync_token_sha256: SecretStr = SecretStr("")
    # 维修循环投递凭据的 SHA-256。空则接口 404。默认不连接闲管家。
    cycle_sell_token_sha256: SecretStr = SecretStr("")
    # 默认用现有商城库。仅原先已经接入独立仓的环境显式使用 external。
    inventree_enabled: bool = False
    inventree_backend: Literal["shop", "external"] = "shop"
    inventree_url: AnyHttpUrl = AnyHttpUrl("http://inventree:8000")
    inventree_token: SecretStr = SecretStr("")
    inventree_timeout_seconds: float = Field(default=12, ge=1, le=60)
    inventree_reconcile_seconds: int = Field(default=30, ge=5, le=3600)
    # 闲管家订单、只读和刊登均由独立开关控制。
    xgj_order_sync_enabled: bool = False
    xgj_order_sync_since: int = Field(default=0, ge=0)
    xgj_worker_poll_seconds: float = Field(default=5, ge=1, le=300)
    xgj_open_api_read_enabled: bool = False
    xgj_open_api_enabled: bool = False
    # 默认关闭卖超拦截、自动降量与自动下架；所有上下架与改量由人工确认触发。
    xgj_auto_stock_cap_enabled: bool = False
    xgj_open_api_app_key: SecretStr = SecretStr("")
    xgj_open_api_app_secret: SecretStr = SecretStr("")
    xgj_open_api_shop: str = ""
    xgj_open_api_shop_name: str = ""
    xgj_open_api_province: int = Field(default=0, ge=0, le=999999)
    xgj_open_api_city: int = Field(default=0, ge=0, le=999999)
    xgj_open_api_district: int = Field(default=0, ge=0, le=999999)
    xgj_listing_media_enabled: bool = False
    xgj_open_api_image_base: str = ""
    xgj_open_api_express_fee_cents: int = Field(default=-1, ge=-1)
    xgj_open_api_timeout_seconds: float = Field(default=10, ge=1, le=30)
    # D-36 目录导入：消费 resale v1 /list，默认关闭；契约见 docs/integrations/ 下文档。
    catalog_import_enabled: bool = False
    catalog_import_page_size: int = Field(default=200, ge=1, le=500)
    catalog_import_max_bytes: int = Field(
        default=8 * 1024 * 1024, ge=1024 * 1024, le=64 * 1024 * 1024
    )
    catalog_import_interval_seconds: int = Field(default=300, ge=30, le=86400)
    catalog_import_pages_per_tick: int = Field(default=2, ge=1, le=50)
    catalog_import_incremental_pages_per_tick: int = Field(default=2, ge=1, le=50)
    catalog_import_lane_seconds: float = Field(default=10, ge=1, le=60)
    catalog_import_full_rescan_hours: int = Field(default=24, ge=1, le=24 * 30)
    ai_paused: bool = False
    # 每个研究任务的模型请求串行执行；同库只允许一个 research worker。
    ai_worker_concurrency: int = Field(default=2, ge=1, le=10)

    # 仅独立 Noco 桥接进程持有 owner DSN；Noco editor 凭据不进入 Shop。
    nocodb_projection_database_url: SecretStr = SecretStr("")
    nocodb_bridge_actor_id: UUID | None = None
    nocodb_native_users: str = ""

    @field_validator("nocodb_native_users")
    @classmethod
    def validate_native_users(cls, value: str) -> str:
        """每个商城 UUID 与原生用户 ID 只能登记一次。"""
        if not value.strip():
            return ""
        bindings: dict[UUID, str] = {}
        for item in value.split(","):
            left, _, right = item.partition("=")
            member = UUID(left.strip())
            native = right.strip()
            if not native or "=" in native or member in bindings or native in bindings.values():
                raise ValueError("原生协作身份必须按 UUID 和用户 ID 一对一登记")
            bindings[member] = native
        return ",".join(f"{key}={user}" for key, user in bindings.items())

    def native_user_for(self, member: UUID) -> str | None:
        prefix = f"{member}="
        for item in self.nocodb_native_users.split(","):
            if item.startswith(prefix):
                return item[len(prefix):]
        return None
    nocodb_shop_origin: AnyHttpUrl | None = None
    nocodb_bridge_poll_seconds: float = Field(default=2, ge=0.2, le=60)

    ai_confidence_threshold: float = Field(default=0.7, ge=0.7, le=1)

    @property
    def xgj_open_api_ready(self) -> bool:
        return self.xgj_open_api_enabled and all(
            (
                self.xgj_open_api_app_key.get_secret_value().strip(),
                self.xgj_open_api_app_secret.get_secret_value().strip(),
                self.xgj_open_api_shop.strip(),
                self.xgj_open_api_province,
                self.xgj_open_api_city,
                self.xgj_open_api_district,
                self.xgj_open_api_image_base,
                self.xgj_open_api_express_fee_cents >= 0,
            )
        )

    @field_validator("inventree_url")
    @classmethod
    def validate_inventree_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if (
            value.username
            or value.password
            or value.query
            or value.fragment
            or value.path not in (None, "/")
            or (
                value.scheme != "https"
                and value.host not in {"inventree", "127.0.0.1", "localhost", "[::1]"}
            )
        ):
            raise ValueError("库存服务须使用 HTTPS 或本机、容器内 HTTP 根地址")
        return value

    @field_validator("xgj_open_api_image_base")
    @classmethod
    def validate_xgj_image_base(cls, value: str) -> str:
        if not value.strip():
            return ""
        url = AnyHttpUrl(value)
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or url.query is not None
            or url.fragment is not None
        ):
            raise ValueError(
                "XGJ_OPEN_API_IMAGE_BASE 须使用不含凭据、查询串或片段的公网 HTTPS 地址"
            )
        return str(url).rstrip("/")

    @field_validator("nocodb_bridge_actor_id", "nocodb_shop_origin", mode="before")
    @classmethod
    def empty_nocodb_optional(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("nocodb_shop_origin")
    @classmethod
    def validate_nocodb_origin(cls, value):
        if value is not None and (
            value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
            or value.path not in (None, "/")
        ):
            raise ValueError("NOCODB_SHOP_ORIGIN 仅填写同源网站 origin，不含路径或凭据")
        return value

    @field_validator(
        "price_reference_url",
        "itsp_catalog_url",
        "itsp_base_url",
        "model_parts_itsp_catalog_url",
        "model_parts_itsp_web_origin",
        mode="before",
    )
    @classmethod
    def empty_price_url(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("price_reference_url", "itsp_catalog_url")
    @classmethod
    def validate_price_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        return validate_price_reference_endpoint(value) if value is not None else None

    @field_validator("model_parts_itsp_catalog_url", "model_parts_itsp_web_origin")
    @classmethod
    def validate_model_parts_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value and (
            (value.scheme != "https" and value.host not in {"127.0.0.1", "localhost", "[::1]"})
            or value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
        ):
            raise ValueError("机型备件池地址需要 HTTPS 或本机 HTTP，不能携带凭据或查询串")
        return value

    @field_validator("model_parts_itsp_web_origin")
    @classmethod
    def validate_model_parts_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value and value.path not in (None, "/"):
            raise ValueError("主库网页地址只填写 origin")
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except ArgumentError:
            raise ValueError("DATABASE_URL 必须是有效的 PostgreSQL 连接串") from None
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("DATABASE_URL 必须使用 postgresql+psycopg 并指定数据库名")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
