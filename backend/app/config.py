"""集中配置。

分两类：
1. Settings —— 运行环境配置（数据库连接、上传目录、登录密钥等），由环境变量驱动。
2. 业务规则开关（§8）—— 待客户确认的口径集中在此，确认后改这里即可，不动逻辑。
"""

import hashlib
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# DeepSeek v4 为混合思考模型；默认开思考（reasoning_content 流式回前端，灰色可折叠展示）。
# 要关思考省 token：在 .env 设 LLM_EXTRA_BODY='{"thinking": {"type": "disabled"}}'。
_DEFAULT_LLM_EXTRA_BODY = '{"thinking": {"type": "enabled"}}'
_DEFAULT_MANIFEST_KEY_ID = "dev-v1"
_DEFAULT_MANIFEST_KEY = "change-me-maintenance-manifest-key-dev-v1"


class Settings(BaseSettings):
    unified_mode: bool = False
    unified_return_handoffs_enabled: bool = False
    nocodb_bridge_actor_id: UUID | None = None

    @field_validator("nocodb_bridge_actor_id", mode="before")
    @classmethod
    def _empty_bridge_actor(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    app_name: str = "IT 备件智能管理系统"
    api_prefix: str = "/api"
    app_port: int = 8000
    environment: str = "dev"  # dev | prod；prod 下禁止使用默认口令/密钥

    # 数据库：默认指向 docker-compose 中的 db 服务；本地裸跑可用 .env 覆盖
    database_url: str = "postgresql+psycopg://spareparts:spareparts@db:5432/spareparts"

    # 原始上传文件归档目录
    raw_file_dir: str = "./data/raw"

    # 最小登录（§0/§15）
    admin_password: str = "admin"  # 初始化管理员口令，部署时用 .env 覆盖
    secret_key: str = "change-me-in-env"  # token 签名密钥
    token_ttl_hours: int = 12

    # CORS 允许来源（前端开发服务器）
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # Dedicated, default-off server-to-server export for the independent resale app.
    resale_export_token_sha256: SecretStr = SecretStr("")
    resale_catalog_token_sha256: SecretStr = SecretStr("")
    # 机型备件池。目录只读凭据与 Shop 库存凭据独立。
    model_parts_catalog_token_sha256: SecretStr = SecretStr("")
    model_parts_shop_stock_url: str = ""
    model_parts_shop_stock_token: SecretStr = SecretStr("")
    # shop → itsp PN 主数据写接口的服务密钥（只存 SHA-256）；为空时整组接口 503。
    pn_master_integration_token_sha256: SecretStr = SecretStr("")
    # itsp → shop 图库服务（图库归 shop 所有）。服务密钥只留在后端，绝不下发浏览器；
    # 两个字段任一为空时图库代理接口整组 503。
    shop_gallery_base_url: str = ""
    shop_gallery_token: SecretStr = SecretStr("")
    # PN 创建通知独立凭据；未启用时只保留 durable outbox，不发网络请求。
    shop_catalog_sync_enabled: bool = False
    shop_catalog_sync_url: str = ""
    shop_catalog_sync_token: SecretStr = SecretStr("")

    @field_validator("shop_catalog_sync_url")
    @classmethod
    def validate_shop_catalog_sync_url(cls, value: str) -> str:
        if not value:
            return ""
        if value != value.strip() or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
            raise ValueError("SHOP_CATALOG_SYNC_URL 格式无效")
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("SHOP_CATALOG_SYNC_URL 端口无效") from None
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or "?" in value or "#" in value
                or "\\" in value or (port is not None and not 1 <= port <= 65535)
                or parsed.path not in {"/api/integrations/catalog/parts/sync",
                                       "/shop/api/integrations/catalog/parts/sync"}):
            raise ValueError("SHOP_CATALOG_SYNC_URL 必须是无凭据、无查询串的目录通知地址")
        return value

    @field_validator("shop_catalog_sync_token")
    @classmethod
    def validate_shop_catalog_sync_token(cls, value: SecretStr) -> SecretStr:
        token = value.get_secret_value()
        if token and (not 32 <= len(token) <= 256
                      or any(not 0x21 <= ord(c) <= 0x7E for c in token)):
            raise ValueError("SHOP_CATALOG_SYNC_TOKEN 必须为32至256位无空白ASCII")
        return value

    @model_validator(mode="after")
    def validate_catalog_sync_configuration(self):
        if self.shop_catalog_sync_url:
            parsed = urlsplit(self.shop_catalog_sync_url)
            if parsed.scheme != "https" and (
                self.environment == "prod" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            ):
                raise ValueError("目录通知必须使用 HTTPS（开发环境仅允许回环 HTTP）")
        if self.shop_catalog_sync_enabled and (
            not self.shop_catalog_sync_url or not self.shop_catalog_sync_token.get_secret_value()
        ):
            raise ValueError("启用目录通知需要独立地址和服务凭据")
        if (self.shop_catalog_sync_token.get_secret_value()
                and self.shop_catalog_sync_token.get_secret_value() == self.shop_gallery_token.get_secret_value()):
            raise ValueError("目录通知凭据不能复用图库凭据")
        return self

    # itsp → 商城 循环可售意图专用凭据（D-0057 T4）：默认关闭；未启用只保留 durable
    # outbox（意图保持 pending）。与目录通知、图库凭据分离，不得复用。
    shop_cycle_sell_enabled: bool = False
    shop_cycle_sell_url: str = ""
    shop_cycle_sell_token: SecretStr = SecretStr("")

    @field_validator("shop_cycle_sell_url")
    @classmethod
    def validate_shop_cycle_sell_url(cls, value: str) -> str:
        if not value:
            return ""
        if value != value.strip() or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
            raise ValueError("SHOP_CYCLE_SELL_URL 格式无效")
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("SHOP_CYCLE_SELL_URL 端口无效") from None
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or "?" in value or "#" in value
                or "\\" in value or (port is not None and not 1 <= port <= 65535)
                or parsed.path not in {"/api/integrations/cycle/sell-intents",
                                       "/shop/api/integrations/cycle/sell-intents"}):
            raise ValueError("SHOP_CYCLE_SELL_URL 必须是无凭据、无查询串的循环可售意图地址")
        return value

    @field_validator("shop_cycle_sell_token")
    @classmethod
    def validate_shop_cycle_sell_token(cls, value: SecretStr) -> SecretStr:
        token = value.get_secret_value()
        if token and (not 32 <= len(token) <= 256
                      or any(not 0x21 <= ord(c) <= 0x7E for c in token)):
            raise ValueError("SHOP_CYCLE_SELL_TOKEN 必须为32至256位无空白ASCII")
        return value

    @model_validator(mode="after")
    def validate_cycle_sell_configuration(self):
        if self.shop_cycle_sell_url:
            parsed = urlsplit(self.shop_cycle_sell_url)
            if parsed.scheme != "https" and (
                self.environment == "prod" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            ):
                raise ValueError("循环可售意图通知必须使用 HTTPS（开发环境仅允许回环 HTTP）")
        if self.shop_cycle_sell_enabled and (
            not self.shop_cycle_sell_url or not self.shop_cycle_sell_token.get_secret_value()
        ):
            raise ValueError("启用循环可售意图通知需要独立地址和服务凭据")
        token = self.shop_cycle_sell_token.get_secret_value()
        if token and token in {
            self.shop_catalog_sync_token.get_secret_value(),
            self.shop_gallery_token.get_secret_value(),
        }:
            raise ValueError("循环可售意图凭据不能复用目录通知或图库凭据")
        callback_hash = self.cycle_sell_callback_token_sha256.get_secret_value()
        if token and callback_hash and hashlib.sha256(token.encode("utf-8")).hexdigest() == callback_hash:
            raise ValueError("循环回调凭据不能复用出站凭据")
        return self

    # 商城 → itsp 回调。商城保存原始 token，这里只存 SHA-256。空 = 入站 404。
    cycle_sell_callback_token_sha256: SecretStr = SecretStr("")
    # M1 资料召回在分档、字段打分前截断；PN/别名和报价加权候选另走车道。
    part_search_candidate_limit: int = Field(default=300, ge=1)

    # ---- 商城销售参考价（2026-10-19 金臣口径：30 天窗口 + 时间衰减）----
    # 只作用于新 GET /integrations/resale/parts/price-reference，不改变任何既有分析口径。
    resale_price_reference_window_days: int = 30
    resale_price_reference_half_life_days: Decimal = Decimal("7")
    resale_price_reference_order_statuses: list[str] = ["已生效"]
    resale_price_reference_counts_revenue_only: bool = True
    resale_price_reference_include_zero_prices: bool = False
    resale_price_reference_weighting: Literal["qty_weighted", "line_mean"] = (
        "qty_weighted"
    )
    resale_price_reference_exclude_confirmed_source_error: bool = True

    @field_validator(
        "resale_export_token_sha256",
        "resale_catalog_token_sha256",
        "pn_master_integration_token_sha256",
        "model_parts_catalog_token_sha256",
        "cycle_sell_callback_token_sha256",
    )
    @classmethod
    def validate_resale_export_hash(
        cls, value: SecretStr, info: ValidationInfo
    ) -> SecretStr:
        digest = value.get_secret_value().strip()
        if digest and (
            len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            raise ValueError(
                f"{info.field_name.upper()} 必须是 64 位小写十六进制 SHA256 摘要"
            )
        return SecretStr(digest)

    @model_validator(mode="after")
    def separate_model_parts_credentials(self):
        digest = self.model_parts_catalog_token_sha256.get_secret_value()
        token = self.model_parts_shop_stock_token.get_secret_value()
        stock_digest = hashlib.sha256(token.encode()).hexdigest() if token else ""
        existing = {
            secret.get_secret_value() for secret in (
                self.resale_export_token_sha256, self.resale_catalog_token_sha256,
                self.pn_master_integration_token_sha256, self.cycle_sell_callback_token_sha256,
            ) if secret.get_secret_value()
        }
        existing.update(
            hashlib.sha256(secret.get_secret_value().encode()).hexdigest() for secret in (
                self.shop_gallery_token, self.shop_catalog_sync_token, self.shop_cycle_sell_token,
            ) if secret.get_secret_value()
        )
        if (digest and digest in existing) or (stock_digest and stock_digest in existing | {digest}):
            raise ValueError("机型目录与商城库存须各自使用独立凭据")
        return self

    @field_validator("shop_gallery_base_url")
    @classmethod
    def validate_shop_gallery_base_url(cls, value: str) -> str:
        """只接受 http(s) 基地址；空 = 未配置（整组代理 503）。"""
        base_url = value.strip().rstrip("/")
        if not base_url:
            return ""
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("SHOP_GALLERY_BASE_URL 必须是 http(s) 基地址")
        if parsed.username or parsed.password:
            raise ValueError("SHOP_GALLERY_BASE_URL 不能包含账号密码")
        if parsed.query or parsed.fragment:
            raise ValueError("SHOP_GALLERY_BASE_URL 不能包含查询串或锚点")
        return base_url

    @field_validator("shop_gallery_token")
    @classmethod
    def validate_shop_gallery_token(cls, value: SecretStr) -> SecretStr:
        # Bearer 明文令牌只允许可打印 ASCII、不含空白：既防复制配置带入的首尾空白，
        # 也避免非法头部字符拖到运行期才变成「图库服务不可用」。
        token = value.get_secret_value().strip()
        if token and any(not 0x21 <= ord(char) <= 0x7E for char in token):
            raise ValueError("SHOP_GALLERY_TOKEN 必须是可打印 ASCII 且不含空白")
        return SecretStr(token)

    @field_validator("resale_price_reference_window_days")
    @classmethod
    def validate_price_reference_window_days(cls, value: int) -> int:
        if not 1 <= value <= 366:
            raise ValueError("RESALE_PRICE_REFERENCE_WINDOW_DAYS 必须是 1..366 的整数")
        return value

    @field_validator("resale_price_reference_half_life_days")
    @classmethod
    def validate_price_reference_half_life_days(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= 0 or value > 3650:
            raise ValueError(
                "RESALE_PRICE_REFERENCE_HALF_LIFE_DAYS 必须是 (0, 3650] 内的有限数值"
            )
        return value

    @field_validator("resale_price_reference_order_statuses")
    @classmethod
    def validate_price_reference_order_statuses(cls, value: list[str]) -> list[str]:
        allowed = ("已生效", "已取消", "草稿", "进行中")
        deduped: list[str] = []
        for status in value:
            if status not in allowed:
                raise ValueError(
                    "RESALE_PRICE_REFERENCE_ORDER_STATUSES 含未知订单状态: "
                    f"{status!r}"
                )
            if status not in deduped:
                deduped.append(status)
        if not deduped:
            raise ValueError("RESALE_PRICE_REFERENCE_ORDER_STATUSES 不能为空")
        return deduped

    # ---- 二期 AI 定价助手（LLM）----
    # provider 抽象：openai_compatible 可对接 DeepSeek/Qwen/Kimi/GLM 等一切 OpenAI 兼容端点，
    # 换厂商只改 base_url+model+key；将来要接 Anthropic 在 provider.py 加分支即可
    llm_provider: str = "openai_compatible"
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-v4-flash"
    llm_api_key: str = ""  # 空 = 未配置，chat 接口返回降级提示
    # 随请求透传的额外参数(JSON)。换 Qwen 等端点时改成对应参数(如 {"enable_thinking": false})；
    # 设 {} = 明确不传；留空/不设 = 用默认(开思考)
    llm_extra_body: str = _DEFAULT_LLM_EXTRA_BODY
    llm_max_tool_iters: int = 8  # 一次问答最多工具往返轮数（文件流程需 4-6 轮）
    llm_timeout_seconds: int = 60
    llm_max_tokens: int | None = (
        None  # 单次生成长度上限；None=不传（用端点默认）。防长答滚雪球/控成本
    )
    llm_max_retries: int = 2
    # AI 兜底列映射是否允许把表头+脱敏样本发给外部 LLM；默认关闭（需显式开通）
    llm_mapping_external_enabled: bool = (
        False  # 显式化 openai SDK 对 429/5xx 的指数退避重试次数（便于审计调参）
    )
    enable_agent: bool = True

    # 成本/库存切换是独立生产闸门；代码、迁移与审批 manifest 都不会自动启用新口径。
    maintenance_cutover_enabled: bool = False
    maintenance_migration_max_body_bytes: int = 2_000_000
    maintenance_manifest_active_key_id: str = _DEFAULT_MANIFEST_KEY_ID
    maintenance_manifest_active_hmac_key: SecretStr = SecretStr(_DEFAULT_MANIFEST_KEY)
    maintenance_manifest_previous_hmac_keys_json: SecretStr = SecretStr("none")

    # 维保新工作台 Beta 服务端总闸。默认关闭；打开后仍要求账号同时持有
    # page_maintenance 与 page_maintenance_beta，稳定版接口不经过此闸。
    maintenance_beta_enabled: bool = False

    # 回款计划导入的生产总闸（XLS 合同未晋级前默认关闭）。preview 在 false 时
    # 仍可用；apply 在 false 时必须 fail-closed。canary 项目 ID 非空时，
    # follow-up 的节点项目以及 apply 整批 bindings 中任何项目不等于该 ID，
    # 都返回 HTTP 403 / canary_scope_denied 且零写入。
    maintenance_collection_plan_apply_enabled: bool = False
    maintenance_collection_canary_project_id: str | None = None

    # 销售经理补库购物车 Beta 服务端总闸。关闭时只保留能力探测，全部业务读写和导出
    # 失败关闭；既有 Beta 数据与表结构原样保留，重新开启后可继续使用。
    replenishment_beta_enabled: bool = False

    # 维保项目看板（plan v1.3）服务端总闸：WBDD 专用上传 + boss-board 端点整组受控。
    # 看板已是正式功能（2026-08-17 去 Beta）：默认开启；本闸保留为紧急回滚开关——
    # 回滚=关本闸（整组 404），不做 schema downgrade（铁律 7）。
    maintenance_boss_dashboard_enabled: bool = True

    # Rollout switches; neither is a navigation/Beta permission gate.
    maintenance_project_master_v2_enabled: bool = False
    replenishment_auto_review_enabled: bool = False

    # ---- 三期 视觉识别（图片/扫描件 → 文本）----
    # 独立 key/端点，默认 通义 Qwen-VL（DashScope OpenAI 兼容）。空 = 未配置，图片走降级
    vision_api_key: str = ""
    vision_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    vision_model: str = "qwen-vl-max"
    vision_max_pages: int = 8  # 单次最多送几页图（扫描件 PDF / 多图）
    vision_timeout_seconds: int = 90

    @field_validator("llm_extra_body", mode="before")
    @classmethod
    def _extra_body_default(cls, v):
        # docker-compose 透传空字符串时回退到默认，避免悄悄打开思考模式
        return _DEFAULT_LLM_EXTRA_BODY if v is None or str(v).strip() == "" else v

    @field_validator("llm_extra_body", mode="after")
    @classmethod
    def _extra_body_valid_json(cls, v: str) -> str:
        # 启动期就校验合法性：非法 JSON 直接拒启（loud），不再每请求解析失败静默回退成
        # None——那会悄悄丢掉关思考标志、变慢变贵，与本配置反复声明的意图相悖（RUNTIME-6）。
        import json

        try:
            parsed = json.loads(v)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"LLM_EXTRA_BODY 不是合法 JSON：{exc}；设为 '{{}}' 表示不传额外参数"
            ) from exc
        if not isinstance(parsed, dict):
            raise ValueError(
                'LLM_EXTRA_BODY 必须是 JSON 对象，如 \'{"thinking": {"type": "disabled"}}\''
            )
        return v

    def llm_extra_body_dict(self) -> dict | None:
        """解析 LLM_EXTRA_BODY（构造期已校验合法）→ dict；空对象 {} 返回 None（不透传）。"""
        import json

        return json.loads(self.llm_extra_body) or None

    @model_validator(mode="after")
    def _manifest_keyring_is_valid(self):
        key_id = self.maintenance_manifest_active_key_id.strip()
        if not key_id or len(key_id) > 64:
            raise ValueError("MAINTENANCE_MANIFEST_ACTIVE_KEY_ID 无效")
        active_secret = self.maintenance_manifest_active_hmac_key.get_secret_value()
        if len(active_secret.encode("utf-8")) < 32:
            raise ValueError("maintenance manifest HMAC 密钥至少需要 32 字节")
        if active_secret == self.secret_key:
            raise ValueError("maintenance manifest HMAC 密钥必须独立于 SECRET_KEY")
        previous_keys = self._maintenance_manifest_previous_keys()
        if key_id in previous_keys:
            raise ValueError("active manifest key_id 不能同时出现在 previous keyring")
        for candidate_id, secret in previous_keys.items():
            if not candidate_id.strip() or len(candidate_id) > 64:
                raise ValueError(
                    "MAINTENANCE_MANIFEST_PREVIOUS_HMAC_KEYS 包含无效 key_id"
                )
            if len(secret.encode("utf-8")) < 32:
                raise ValueError("maintenance manifest HMAC 密钥至少需要 32 字节")
            if secret == self.secret_key:
                raise ValueError("maintenance manifest 历史密钥必须独立于 SECRET_KEY")
        return self

    def _maintenance_manifest_previous_keys(self) -> dict[str, str]:
        import json

        raw = (
            self.maintenance_manifest_previous_hmac_keys_json.get_secret_value().strip()
        )
        if not raw or raw.lower() == "none":
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "MAINTENANCE_MANIFEST_PREVIOUS_HMAC_KEYS_JSON 不是合法 JSON"
            ) from exc
        if not isinstance(parsed, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in parsed.items()
        ):
            raise ValueError(
                "MAINTENANCE_MANIFEST_PREVIOUS_HMAC_KEYS_JSON 必须是字符串映射"
            )
        return parsed

    def maintenance_manifest_signing_material(self) -> tuple[str, bytes]:
        key_id = self.maintenance_manifest_active_key_id.strip()
        secret = self.maintenance_manifest_active_hmac_key.get_secret_value()
        return key_id, secret.encode("utf-8")

    def maintenance_manifest_verification_keys(self) -> dict[str, bytes]:
        previous = {
            key_id: secret.encode("utf-8")
            for key_id, secret in self._maintenance_manifest_previous_keys().items()
        }
        active_id, active_key = self.maintenance_manifest_signing_material()
        return {**previous, active_id: active_key}


_DEFAULT_ADMIN_PW = "admin"
_DEFAULT_SECRET = "change-me-in-env"
# PostgreSQL 事务级 advisory lock：导入/成本重算取独占锁，导出取共享锁，
# 保证资源预检与后续 ORM 物化看到同一批业务数据。
IMPORT_SOURCE_GC_LOCK_KEY = 0x584C_4743  # "XLGC" concurrent uploads vs archive GC
DATA_CHANGE_ADVISORY_LOCK_KEY = 0x5350_4152  # "SPAR"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def check_security(settings: "Settings") -> list[str]:
    """返回默认弱口令/密钥的告警列表。prod 环境下由 main 启动时拒绝启动。"""
    warns = []
    if settings.admin_password == _DEFAULT_ADMIN_PW:
        warns.append("ADMIN_PASSWORD 仍为默认值 'admin'")
    if settings.secret_key == _DEFAULT_SECRET:
        warns.append("SECRET_KEY 仍为默认值（token 可被离线伪造）")
    if (
        settings.maintenance_manifest_active_hmac_key.get_secret_value()
        == _DEFAULT_MANIFEST_KEY
    ):
        warns.append("维保 manifest 仍使用默认开发签名密钥")
    if "spareparts:spareparts" in settings.database_url:
        warns.append("数据库使用默认弱口令 spareparts:spareparts")
    return warns


# ============================================================
# §8 业务规则开关 —— 待客户确认项集中于此
# ============================================================

# 成本法（甲方确认：移动加权 + FIFO，均为时间序列法，引擎两种都算）
# active 法写入 f_sales_line.matched_cost 等字段，供三维度聚合默认口径
COST_METHOD = "moving_avg"  # moving_avg | fifo

# FIFO/移动加权 排队范围
FIFO_SCOPE = "global"  # global（按型号全局，默认；采购无仓库字段）| warehouse

# 期初库存成本口径（7w 库存快照无历史成本/批次）
# none：销售早于任何采购批次 → no_cost；fallback_recent：用该型号最近采购价兜底
OPENING_COST_POLICY = "fallback_recent"  # none | fallback_recent

# 计入成本的采购类型（真实导出值：销售订单/维保需求/指定采购）
# 决定哪些采购构成成本批次层。
COST_PURCHASE_TYPES = [
    "销售订单",
    "指定采购",
    "维保需求",
]  # 甲方确认：维保采购价计入成本(影响均价)

# 计入营收的销售业务类型（实测：备件销售/销售换货/整机销售）
# 甲方确认(v1)：仅"备件销售"计营收；维保/换货/整机销售不计——维保营收以后单独开模块再算
REVENUE_BUSINESS_TYPES = ["备件销售"]

# 历史兼容配置：正式业务计算已固定双口径 + 13%，不再允许此项改变计算事实。
TAX_BASIS = "ex_tax"

# 正式利润统一税率（甲方 2026-07-11：采购与销售统一按 13% 做业务计算口径，
# 与 2026 年施行的《增值税法》一般货物 13% 一致）。
# 含税÷1.13 → 未税；未税×1.13 → 含税。
# 原则：**不覆盖原始单据的 tax_rate / 0% / 空税率**（保留可追溯），仅用于生成"未税计算字段"。
# 销售 unit_price 恒含税 → 一律 ÷1.13；采购 unit_price 口径跟随头表 is_tax_inclusive：
# 只有明确含税单才 ÷1.13；明确不含税或口径未知均按未税原值。旧的"逐单 tax_rate 换算"
# 因大量 0%/空税率会静默虚高未税额，已弃用，统一到此常量。
PROFIT_VAT_RATE = Decimal("0.13")

# ---- 维保出库成本（客户 2026-07 确认口径，docs/维保出库成本核算-开发方案.md §0）----
# 注意：与销售毛利的 ex_tax/移动加权是"刻意不同"的两套口径（客户拍板），不是疏漏。
MAINT_COST_START_DATE = date(
    2024, 1, 1
)  # 项目成本起算日；此前出库行不计价（cost_source=NULL）
MAINT_TRACE_MAX_MONTHS = 3  # 均价追溯上限（月）；≥1 个月前端必须标注追溯月数
MAINT_SALES_REF_BUSINESS_TYPES = [
    "备件销售"
]  # "没有采购有销售"参考池的业务类型（维保类销售单是一口价占位，无真实单价）
MAINT_POOL_EXCLUDE_PNS = [
    "一批备件"
]  # 打包采购占位 PN（实测 13 行 2,333 万），不进任何价格池
MAINT_TAX_PREFERENCE = (
    "inc_first"  # 同一取价层含税/不含税并存时优先含税（inc_first | ex_first）
)
# ---- v2（§16，1633 行财务手工价黄金样本校准）----
MAINT_PRICE_WINDOW_DAYS = (
    7  # ±窗口天数：出库日 ±7 天内最近采购价优先于当月均价（同距取更早、同日加权）
)
MAINT_BUDGET_WARN_PCT = Decimal(
    "0.20"
)  # 盈亏看板黄灯阈值：剩余预算占比 ≤20% 报警（用户口径"只剩 20% 就报警"）
MAINT_EXPENSE_ACTIVE_STATUS = "已结束"  # 报销单生效口径（其余枚举待全量数据确认）

# ---- F3 返还率分子口径（RKD 收货入库单）----
# 测试结果枚举（真实样例实测：成品/坏品/废品；兼容历史写法 坏件/故障）
RKD_RETURN_TEST_RESULTS = ("坏品", "坏件", "故障", "废品")
# 计入坏件返还分子的入库类别。业务 2026-08-16 确认：只有现场返件类
# （维保拆旧返件/旧库退返）计入返还分子；采购入库/销售退货/其他入库
# 的坏品是采购质量/渠道问题，不入分子。
RKD_RETURN_CATEGORIES = ("维保拆旧返件", "旧库退返")
# C4 报销对账正式金额列。业务 2026-08-16 确认：amount_inc_tax（含税计算值）
# 与台账含税归集、氚云原值对账；amount 仅作审计原值。
EXPENSE_RECONCILE_FORMAL_BASIS = "amount_inc_tax"

# 仓库导出模板的完整双表头合同。键是 adapter version，值是一个或多个
# 已经人工复核的 ordered ((internal_code, business_label), ...) 元组。
# 当前仓库与 Issue #209 没有四类正式文件的权威双表头，故生产默认必须为空；
# 未命中合同的文件只能零写入预览，不能 apply。不得把合成 fixture 的 hash 填到这里。
MAINTENANCE_WAREHOUSE_APPROVED_HEADER_CONTRACTS: dict[
    str, tuple[tuple[tuple[str, str], ...], ...]
] = {}

# 每个获批双表头还必须有同一批次人工复核的字段策略，键为 adapter version，
# 次级键为完整双表头 SHA-256。受控附件按获批列位置声明；状态映射和其他枚举
# 也只来自该正式版本，不能在 adapter 代码里猜。元数据缺失时即使表头被误填入
# 上方合同，服务端仍失败关闭。
#
# 单份元数据结构：
# {
#   "controlled_positions": (12,),
#   "status_values": {"正式来源状态": "confirmed|pending|void"},
#   "enum_values": {"内部字段编码": ("正式枚举值", ...)},
# }
MAINTENANCE_WAREHOUSE_APPROVED_CONTRACT_METADATA: dict[
    str, dict[str, dict[str, object]]
] = {}

# 目标毛利率（报价提示/低毛利标记用；整机拆解的"建议售价"=成本×1/(1-此值)）
TARGET_MARGIN = Decimal("0.20")

# ---- 互通 PN 池（人工池，2026-07-13 起唯一真值；互通PN池价格分析 §15/§21）----
# 池由人工在「互通PN池管理」页创建维护，替代关系变化不再自动改池（自动重算已停用）。
# 稳定 group_id 序列语义保留：单调递增、退役 ID 永不复用。
# 约束价（采购上限/销售下限）统一未税入库；含税录入按统一 13% 口径换算（含税÷1.13），
# 原始录入值与口径保留可追溯。只用于池约束价换算，不触碰利润引擎的 PROFIT_VAT_RATE 调用方。
POOL_POLICY_VAT_RATE = Decimal("0.13")
POOL_OVERSIZE_MEMBERS = 30  # 成员超此数 → oversized 标记，需人工确认（生产最大池 59）
POOL_PREMIUM_WARN_PCT = Decimal(
    "0.20"
)  # 采购/销售溢价率 ≥20% 视为"品牌溢价"候选（相对池基准）
# 标杆型号"供应可得"门槛（复审二轮 P1-5：原来只查"有采购单+有日期"太松，单样本/远古采购也算）：
# 必须 ≥N 张去重采购单（非单样本）、≥1 家供应商、且最近采购在 recent_days 窗口内。仍不代表可替换。
POOL_SUPPLY_MIN_ORDERS = 2  # 标杆型号至少 2 张去重采购单（排除单样本偶发）
POOL_SUPPLY_MIN_SUPPLIERS = 1  # 至少 1 家可识别供应商
POOL_SUPPLY_RECENT_DAYS = 365  # 最近采购须在此天数内（远古采购不算"供应可得"）
POOL_RANK_ANALYZE_CAP = (
    500  # 全局按节省额排名时最多分析多少个池（生产 ~40）；超限退回成员数排序
)

# 整机拆解/批量查价取"近 N 天采购价"窗口（客户要"最近15天采购价"）
RECENT_PURCHASE_DAYS = 15

# 成交价参考（销售出价用）：不给"建议售价"（销售自行把握加价），只给一个稳的成交价参考。
# 取近 REF_PRICE_MAX_N 条且 REF_PRICE_DAYS 天内的成交价，按名次线性加权平均：
# 最近一条权重最高、依次递减到 1（越近权重越高），弱化单笔异常价对参考的扰动。
# 均价/参考价只剔除 ¥0（赠送/换货/录入0价）；硬件成交价波动大，有真实售价即计入，不做离群裁剪。
REF_PRICE_DAYS = 30  # 取样时间窗（天）
REF_PRICE_MAX_N = 5  # 最多取最近几条

# 只统计已生效（入库不过滤，业务查询过滤）
ACTIVE_STATUS_ONLY = True
ACTIVE_STATUS = "已生效"  # "生效"状态字面量单一真值源（曾在 5 个 service 各定义一遍）

# 导入模式：skip（默认，重复行跳过）| upsert（重复行更新可修复字段）
DEFAULT_IMPORT_MODE = "skip"

# 库存导入排除仓（甲方 2026-07-03：坏品不进系统）——仓库名含任一关键词的行整行跳过，
# 计入导入报告 rows_excluded_warehouse，不算错误。注意「废品仓」甲方明确保留，勿加"废品"。
INVENTORY_EXCLUDED_WAREHOUSES = ("坏品",)

# 文件上传上限（MB）
MAX_UPLOAD_MB = 100
# 单次批量导入文件数上限
MAX_IMPORT_FILES = 20
# XLSX 本质是 ZIP。以下阈值在 openpyxl/pandas 之前只读中央目录校验，
# 防止超多成员、超大解压体积或异常压缩比消耗 worker 内存/CPU。
IMPORT_XLSX_MAX_WORKSHEETS = 100
IMPORT_XLSX_MAX_MEMBERS = 10_000
IMPORT_XLSX_MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
IMPORT_XLSX_MAX_COMPRESSION_RATIO = 200.0
IMPORT_XLSX_MAX_COLUMNS = 512
IMPORT_XLSX_MAX_DECLARED_CELLS = 5_000_000
# 单文件行数上限：超过则拒绝，避免 pandas 全量物化撑爆内存拖垮单 worker（审计 2026-06-28 I-2）。
# 取值兼顾 2G 容器内存与真实导出体量（中石化逐月导出单文件远低于此）。
IMPORT_MAX_ROWS = 300_000

# ============================================================
# §8.6 近似检索（二期）：PN 解析器口径（主数据治理候选发现的基础设施）
# ============================================================

# 品牌同义词组：查询命中组内任一写法时，整组其余写法都加入检索词
# （解决"super"找"超微/Supermicro"、"希捷"找 Seagate 描述等中英混写）
BRAND_SYNONYMS: list[list[str]] = [
    ["supermicro", "super", "超微"],
    ["seagate", "希捷"],
    ["western digital", "wd", "西数", "西部数据"],
    ["hpe", "hp", "惠普"],
    ["dell", "戴尔"],
    ["lenovo", "联想"],
    ["huawei", "华为"],
    ["h3c", "华三", "新华三"],
    ["cisco", "思科"],
    ["intel", "英特尔"],
    ["samsung", "三星"],
    ["hynix", "skhynix", "海力士"],
    ["micron", "镁光", "美光"],
    ["kingston", "金士顿"],
    ["toshiba", "东芝"],
    ["fujitsu", "富士通"],
    ["inspur", "浪潮"],
    ["sugon", "曙光"],
    ["ibm"],
    ["broadcom", "lsi", "avago", "emulex", "博通"],
    # 服务器备件常见跨标号召回（同一物理件不同 OEM/原厂标号），轻量 C 扩充
    ["marvell", "qlogic", "aquantia"],
    ["nvidia", "mellanox", "connectx", "英伟达"],
    ["microchip", "adaptec", "pmc", "pmc-sierra"],
    ["kioxia", "铠侠"],
    ["delta", "台达"],
    ["seagate", "希捷", "exos"],
]

# 搜索零命中时落 sys_audit_log（action=search_miss）——数据治理工单来源：缺别名/缺型号
SEARCH_MISS_LOG = True

# 解析结果置信度阈值：top1 低于该分视为"低置信"，前端/智能体应引导消歧而非直接采用
RESOLVE_LOW_CONFIDENCE = 0.35


# ============================================================
# §8.7 PN 主数据治理口径（整改）
# ============================================================

# 合并候选门槛（审核说明 §7.6）：resolver 得分低于此不入候选队列；
# 任何分数都不自动合并，一律人工审核
CANDIDATE_MIN_SCORE = 0.70

# 每个待审型号最多生成几条合并候选
CANDIDATE_TOP_N = 3

# 疑似重复组的垃圾 compact 过滤：pn_compact 短于此长度或纯数字（如 '3'/'CPU'/'15M'）
# 属于偶然碰撞而非真实重复，不进合并候选队列，按非标型号治理
DUP_COMPACT_MIN_LEN = 5

# 品牌占位符黑名单（命中者不入品牌字典、brand_id 置空并记质量问题）
BRAND_PLACEHOLDERS = ["待定", "无", "N/A", "NA", "其他", "其它", "暂无", "未知"]

# 审核积压提醒阈值（天）：候选超过 N 天未审核进入提醒（审核说明 §7.7）
CANDIDATE_STALE_DAYS = 7


# ============================================================
# §8.8 采购分析面板（早会/周会：识别频发应急采购→转批量；按来源拆分）
# ============================================================

# "频发"判定的默认采购次数阈值（窗口内某型号采购次数 ≥ 此值 → 高亮/计入"待计划"）。
# 阈值只影响标记与计数，不裁剪数据；用户可在面板上自行调整再判断。
ANALYSIS_FREQ_THRESHOLD = 3
ANALYSIS_DEFAULT_DAYS = 7  # 面板默认时间窗（天）
ANALYSIS_DAILY_MAX_DAYS = (
    31  # 逐日 sparkline 仅在窗口 ≤ 此天数时返回（更长窗只给次数/区间）
)
ANALYSIS_TOP_N = 100  # 主排行默认最多返回型号数（早会聚焦头部，超出在 KPI 提示）
# days 参数上限：聚合需整窗数据进内存，故上限收到约一年（前端最大也只到 30/365）。
ANALYSIS_MAX_DAYS = 366
# 取数硬上限：超过则截断并在 KPI 回 over_limit=True（防超大窗口拉爆内存）
ANALYSIS_MAX_LINES = 50000
# 默认排除的采购类型（指定采购=大额批量补库，库里一定有，不是要分析的应急采购）
ANALYSIS_EXCLUDE_SOURCE_TYPES = ["指定采购"]
# 含税单缺失税率时的兜底增值税率（行业 13%）；仅用于把含税价换算未税
ANALYSIS_FALLBACK_VAT = Decimal("0.13")

# 采购来源渠道分类（命中靠前者优先）。维修/回收来自「供应商类型」，其余按供应商名关键词。
SOURCE_CHANNEL_NAME_KEYWORDS = [
    ("淘宝", ["淘宝"]),
    ("京东", ["京东"]),
    ("拼多多", ["拼多多", "拼夕夕"]),
    ("闲鱼", ["闲鱼", "咸鱼"]),
    ("个人", ["个人"]),
]
# 中文企业词按子串匹配（中文无词边界问题）
SOURCE_CHANNEL_COMPANY_WORDS = [
    "公司",
    "有限",
    "科技",
    "实业",
    "商贸",
    "网络",
    "中心",
    "集团",
    "电子",
    "数码",
    "技术",
    "贸易",
    "信息",
    "物资",
    "通信",
    "系统",
    "设备",
    "厂",
]
# 英文企业词按"整词"匹配（避免 'inc' 误命中 Prince/Vince、'co' 误命中 company 名内子串）
SOURCE_CHANNEL_COMPANY_WORDS_EN = ["store", "inc", "ltd", "co", "corp", "llc"]
SOURCE_CHANNEL_PERSONAL = "个人"
SOURCE_CHANNEL_DEFAULT = "正规供应商"
SOURCE_CHANNEL_UNKNOWN = "未分类"


# ============================================================
# §8.5 权限（三期启用：防恶性竞争）
# ============================================================
# 三期开启：销售只看"匿名行情 + 自己明细"，查不到同事的客户/报价；老板/管理员看全量。
# 防御在数据层（行级匿名化 + 禁用按客户/销售员排名），不靠提示词。
ENABLE_RBAC = True
ENABLE_ACCESS_LOG = True  # 记录谁查了什么型号/客户，便于审计

PHASE1_BYPASS_ROLE = "phase1_full_access"  # 第一期统一上下文，语义=临时全量
GUEST_ROLE = "guest"  # 认证失败兜底角色，绝不可是 admin
MASK_VALUE = None  # 脱敏字段统一置 null（保留字段名）
MASK_TEXT_FOR_EXPORT = "无权限查看"  # 导出场景占位文字

# 字段组：权限按"组"控制，不按单字段，避免漏字段被反推
FIELD_GROUPS = {
    "supplier_info": [
        "supplier_id",
        "supplier_name",
        "supplier_code",
        "supplier_type",
        "supplier_contact",
        "supplier_phone",
        "supplier",
        # §8.8 采购来源渠道也属"从谁/从哪类进货"情报，随 data_supplier 一并遮
        "source_channel",
        "source_key",
        "channel",
    ],
    "customer_info": [
        "customer_id",
        "customer_name",
        "customer_city",
        "customer_contact",
        "customer_phone",
        "customer",
        "end_customer",
        # 客户类型 / 来源（DimCustomer 维度列，D-44 销售看板单头与分组用）：
        # 属客户画像情报，缺 data_customer 时随组遮；仅 ETL 内部同名 dict 键不受影响。
        "customer_type",
        "customer_source",
    ],
    # 注：unit_price 在采购行=成本、销售行=售价(营收)同名 → sales 关 data_purchase_cost 时
    # 逐行 unit_price 一并遮掉（个别成交价对销售也不外露）。销售要的是「聚合成交参考价」，
    # 由 avg_sale_price / avg_sale_price_90d / ref_sale_price 提供（不在本组，sales 可见）。
    # ⚠️ 脱敏靠精确 key 匹配：服务层产出的派生键名必须逐字登记，差一字即漏（见下面成组补登）。
    "purchase_cost": [
        "unit_price",
        "avg_cost",
        "latest_cost",
        "matched_cost",
        "weighted_avg_cost",
        "cost_moving_avg",
        "cost_fifo",
        "cost_moving_avg_ex",
        "cost_moving_avg_inc",
        "cost_fifo_ex",
        "cost_fifo_inc",
        "revenue_costed_ex",
        "revenue_costed_inc",
        "line_amount",
        "inventory_value",
        "unit_cost",
        "recent_purchase_price",
        "cost",
        "cost_amount",
        # part_overview._profit_summary 的聚合成本派生键
        "avg_purchase_cost",
        "avg_cost_moving",
        "avg_cost_fifo",
        # part_overview.quick_pricing 的近期采购价窗口键（AI 批量查价/整机拆解）
        "last_purchase_price",
        "recent_purchase_avg",
        "recent_purchase_min",
        "recent_purchase_max",
        # §8.8 采购分析面板派生价格/金额键（任何新派生键必须登记，否则对无
        # data_purchase_cost 角色静默泄漏成本——见 2026-06-15 销售越权教训）
        "total_amount",
        # 采购分析（D-39，Round1）三口径派生键：实付、名义占比（inc/ex 两侧）、
        # 名义侧标记、分类拆行后按单头税率规则换算的行级含税/不含税额——漏登记即
        # 绕过 data_purchase_cost 泄漏采购额（断言测试见 test_purchase_analytics_api.py）。
        "amount_paid",
        "tail_payments",
        "purchase_paid_tail_amount",
        "purchase_pending_tail_amount",
        "nominal_inc_share",
        "nominal_ex_share",
        "nominal_side",
        "line_amount_inc",
        "line_amount_ex",
        "total_amount_inc",
        "total_amount_ex",
        "amount",
        "amount_inc",
        "amount_ex",
        # 销售分析 KPI 合计键（D-41）：summary 的 amount_*_total 与订单行的
        # amount_ex_tax/amount_inc_tax 同口径同组——合计值也是采购/销售金额，
        # 漏登记会绕过 data_purchase_cost 泄漏（#397 (4)）。
        "amount_inc_tax_total",
        "amount_ex_tax_total",
        # 金额区间拖动条上限（D-44 §7 / Q-A-03 修订）：三口径 max 全走成本权限——
        # 营收口径的上限同样泄漏金额分布，无 data_purchase_cost 一并置 null
        # （api/sales_analytics.filter_options 的 amounts_visible 是第一道，此处
        # 登记是通用 apply_field_visibility 的双保险）。
        # 注：revenue_costed / cost_coverage 不登记——老板看板 /dashboard/sales 同名
        # 键对 boss 公开，全局登记会连带改变看板与 /api/profit 的既有契约；销售分析
        # 模块在 data_profit 不可见时做结构化置 null（先例：/api/profit 的
        # revenue_costed 模块级收敛，见 api/sales_analytics.py 模块 docstring）。
        "amount_ex_tax_max",
        "amount_inc_tax_max",
        "revenue_max",
        "price_ex",
        "price_inc",
        "price_ex_min",
        "price_ex_max",
        "price_ex_last",
        "price_ex_avg",
        "price_inc_min",
        "price_inc_max",
        "price_inc_last",
        "price_inc_avg",
        "price_last",
        # 维保项目成本派生键（maintenance_cost 聚合 cost_total/inc/ex + 明细行
        # unit_cost/cost_amount 已在上；成本来源/取价元信息同样可反推成本口径，一并登记）
        "cost_total",
        "cost_inc",
        "cost_ex",
        "actual_cost_inc",
        "actual_cost_ex",
        "estimated_cost_inc",
        "estimated_cost_ex",
        "known_cost_total",
        "actual_lines",
        "estimated_lines",
        "missing_cost_lines",
        "cost_quality",
        "cost_tier",
        "by_source",
        "coverage_pct",
        "cost_source",
        "cost_tax_basis",
        "price_month",
        "trace_months",
        "linked_purchase_order_no",
        # 维保双税成本底座与历史补价 provenance（均可反推采购/销售成本事实）
        "unit_cost_inc_tax",
        "unit_cost_ex_tax",
        "cost_amount_inc_tax",
        "cost_amount_ex_tax",
        "parts_cost_inc_tax",
        "parts_cost_ex_tax",
        "parts_cost_inc_tax_complete",
        "parts_cost_ex_tax_complete",
        "parts_cost_inc_tax_quality",
        "parts_cost_ex_tax_quality",
        "parts_cost_inc_tax_missing_lines",
        "parts_cost_ex_tax_missing_lines",
        "reference_side",
        "reference_pool_group_id",
        "reference_pool_version",
        "reference_sample_count",
        "reference_from_date",
        "reference_to_date",
        "reference_latest_date",
        # 稳定项目成本证据与销售回退估算（#203）。这些派生金额、行数、
        # 估算标记和展示口径均会暴露成本事实；逐字登记，保证未来任一响应
        # 复用时也由 apply_field_visibility 统一失败关闭。
        "site_requisition_priced_cost_ex_tax",
        "site_requisition_priced_cost_inc_tax",
        "sales_estimate_cost_ex_tax",
        "sales_estimate_cost_inc_tax",
        "sales_estimate_lines",
        "sales_estimate_count",
        "cost_progress_includes_sales_estimate",
        "cost_progress_label",
        "cost_evidence_kind",
        "cost_is_estimate",
        "cost_source_label",
        # 老板看板（dashboard/pool）派生成本键：采购额、采购价统计容器、
        # 未税单价、池标杆成本、双端溢价、两级节省——全部反推采购成本，随 data_purchase_cost 遮。
        # 容器级登记（purchase_price/benchmark/savings）避免与销售侧同名内层键(wavg/median)冲突。
        "purchase_ex_tax",
        "purchase_inc_tax",
        "purchase_price",
        "unit_price_ex_tax",
        "unit_price_inc_tax",
        "amount_ex_tax",
        "amount_inc_tax",
        "benchmark",
        "savings",
        "theoretical_saving",
        "supply_available_upper",
        "theoretical_max",
        "unit_saving",
        "cost_ex_tax",
        "purchase_premium_pct",
        # 订单拉通-采购侧一单一行的未税采购额（键名带 total_ 前缀，与上面容器键
        # purchase_ex_tax 不同名，复审 P0：漏登记会绕过 data_purchase_cost 泄漏采购额）
        "total_ex_tax",
        "total_inc_tax",
        # 池成员"采购溢价判定"布尔：反推该型号采购价高于标杆（采购成本比较信号）
        "brand_premium_purchase",
        # 维保 v2（§16）：盈亏看板与取价元信息派生键（budget=合同额亦可反推毛利）
        "spent",
        "spent_parts",
        "spent_expense",
        "budget",
        "remaining",
        "remaining_pct",
        "low_conf_pct",
        "price_distance_days",
        "confidence",
        # 看板 v2（订单嵌套 parts / 池窗口指标）：池采购均价、采购指标容器
        # （内含与销售侧同名的 total_amount/weighted_avg_unit_price 等，容器级遮，
        # 沿用 purchase_price 容器先例）。pool_avg_delta* 两侧同名——销售侧行价
        # 被本组遮（unit_price 同名先例）而池销售均价公开，差额不遮即可
        # "均价+差额"反推行价，故差额随本组一起遮。
        "pool_avg_purchase_price",
        "purchase_metrics",
        "pool_avg_delta",
        "pool_avg_delta_pct",
        # 数据治理汇总里的成本可追溯派生信号；数值虽非金额，仍会暴露
        # 成本是否匹配/估算，随采购成本权限一起隐藏。
        "sales_no_cost",
        "sales_fallback_cost",
        "traceable_pct",
        # 与人工约束价的差额：价-差=约束价、价-差=行价，两头都能反推 →
        # 双登记（本组 + pool_price_governance），任一组关闭即遮
        "manual_limit_delta",
        "manual_limit_delta_pct",
    ],
    # 毛利金额：能反推成本（profit.aggregate 两法派生键一并登记）
    # total_gross_profit = 订单拉通-销售侧一单一行毛利（键名带 total_ 前缀，与 gross_profit
    # 不同名，复审 P0：漏登记会绕过 data_profit 泄漏毛利）
    "profit_amount": [
        "gross_profit",
        "gross_profit_ex",
        "gross_profit_inc",
        "gross_profit_moving",
        "gross_profit_moving_ex",
        "gross_profit_moving_inc",
        "gross_profit_fifo",
        "gross_profit_fifo_ex",
        "gross_profit_fifo_inc",
        "total_gross_profit",
        "total_gross_profit_ex",
        "total_gross_profit_inc",
        # 维保合同毛利、费用门禁和状态；状态本身也会泄漏盈亏/证据结论，
        # 必须随 data_profit 一起递归遮蔽。不要登记通用 revenue_inc/ex：
        # 普通销售营收使用同名键且本来公开；维保服务在受限分支结构化清空收入。
        "parts_gross_profit_inc",
        "parts_gross_profit_ex",
        "parts_profit_status_inc",
        "parts_profit_status_ex",
        "expense_inc",
        "expense_ex",
        # 费用快照完整性与证据状态本身会泄漏逐合同财务数据覆盖情况。
        "expense_data_available",
        "expense_evidence_status",
        "contribution_profit_inc",
        "contribution_profit_ex",
        "contribution_status_inc",
        "contribution_status_ex",
        # 维保预算消耗参考决策；禁止登记通用 status（会误伤流程状态）
        "decision_status",
        "contract_amount",
        "contract_amount_inc_tax",
        "total_contract_amount",
        "budget",
        "remaining",
        "remaining_pct",
    ],
    # 毛利率：见反推警告（_profit_summary 与 profit.aggregate 的两法派生键一并登记）
    "profit_rate": [
        "gross_margin",
        "avg_margin",
        "margin_band",
        "avg_margin_moving",
        "avg_margin_fifo",
        "gross_margin_moving",
        "gross_margin_fifo",
        "parts_gross_margin_inc",
        "parts_gross_margin_ex",
        "contribution_margin_inc",
        "contribution_margin_ex",
        # 数据治理汇总/指标里的盈亏派生结论同样属于利润信息。
        "sales_neg_margin",
        "margin_computable_pct",
    ],
    # 互通池价格治理（data_pool_price_governance，§12）：人工约束价及其原始录入值。
    # 关掉后管理页/池详情的约束价全为 null；Slice 2 起的越线差额/越线标记派生键
    # （delta_amount/delta_pct/relation_to_constraint/violation_count 等）产出时必须补登记到本组。
    "pool_price_governance": [
        "purchase_ceiling_ex_tax",
        "sales_floor_ex_tax",
        "purchase_input_value",
        "sales_input_value",
        # 看板 v2：约束价的契约名（池列表/详情/订单行参考）与越线计数。
        # 越线计数随治理权限遮（防靠排序/颜色反推金额）；服务层另有
        # 结构性降级——reference_status 对治理关闭者只给池均价口径
        # （多行"可见价格×越线布尔"可二分逼出约束价原值）。
        "max_purchase_price",
        "min_sale_price",
        "purchase_violation_count",
        "sale_violation_count",
        # DEV-06 早会纪律摘要：实际价、约束价、逐件/合计差额与
        # 聚合次数/金额。API 另做结构性失败关闭，避免靠空值位置、
        # 人员排序或记录条数反推约束；字段组是第二道纵深防线。
        "actual_unit_ex_tax",
        "manual_limit_ex_tax",
        "unit_gap",
        "total_gap",
        "purchase_total_gap",
        "sales_total_gap",
        "violation_line_count",
        # DEV-09A price-map：用独有容器名做第二道递归脱敏，避免把
        # stats/value/relation 等全局通用键登记后误伤其它接口。
        # delta/price_ex_tax 同时登记，防未来调用方拆平容器时漏遮。
        "current_reference",
        "latest_raw_record",
        "quality_counts",
        "delta_amount",
        "delta_pct",
        "price_ex_tax",
        # 与约束价的差额（双登记，另见 purchase_cost 组注）
        "manual_limit_delta",
        "manual_limit_delta_pct",
    ],
    # 销售单对账快照（D-40 §6，data_reconciliation）：已对账/待对账/退货已对账、
    # 快照订单金额、数据截至与含退货展示值。全部用 reconciled_/pending_ 前缀的
    # 全局唯一键名——绝不能登记 as_of、order_amount 这类通用键，否则会把其他
    # 接口的同名字段一并误遮。新增派生键（如未来 KPI 对账合计）必须同步登记，
    # 并由 tests/test_sales_analytics_api.py::test_reconciliation_keys_registered 守望。
    "sales_reconciliation": [
        "reconciled_amount",
        "pending_amount",
        "return_reconciled_amount",
        "order_amount_at_snapshot",
        "reconciled_as_of",
        "reconciled_display",
        "sales_receivable_amount",
        "sales_receivable_total",
        "sales_receivable_missing",
    ],
}

# 字段级脱敏的唯一真值源是 app/permissions.py 的 ROLE_TEMPLATES（按 data_* 开关）。
# 旧的 ROLE_FIELD_VISIBILITY 表已于 2026-06-15 删除——它是 security._hidden_fields 的旧
# token 回退表，与 permissions 模板口径相反，导致"同一角色因 token 新旧而脱敏结果相反"。
# 现回退也走 permissions.template_for(role)，单一真值源。要改"某角色看不看成本/毛利"，
# 改 permissions.ROLE_TEMPLATES 即可；逐单销售成交明细的隐藏另在 security.anonymize_sales_rows。
