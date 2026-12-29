"""主站运行时配置。字段与验证器声明顺序决定配置的校验顺序。"""

import hashlib
from decimal import Decimal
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

    # 两条读路径可独立回退到逐单核对实收归属、按工作表末行定位全局备件表隐藏列。
    maintenance_batch_receipt_conflicts: bool = True
    maintenance_workbook_row_counter: bool = True
    maintenance_board_precompute: bool = False
    maintenance_board_refresh_seconds: float = Field(default=5.0, ge=1.0, le=3600.0)
    maintenance_read_acceleration: bool = False
    maintenance_read_concurrency: int = Field(default=2, ge=1, le=8)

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
