"""主站运行配置与业务规则的统一读取入口。

环境字段和验证器见 runtime_settings。各业务域默认值见 config_rules。
调用方按本模块当前值取用，避免脱敏、导入和审计开关出现多个来源。
"""

from datetime import date as date
from decimal import Decimal as Decimal
from functools import lru_cache

from app.config_rules import (
    catalog as _catalog,
    field_groups as _field_groups,
    imports as _imports,
    maintenance as _maintenance,
    pricing as _pricing,
    purchasing as _purchasing,
)
from app.runtime_settings import (
    Settings,
    _DEFAULT_LLM_EXTRA_BODY as _DEFAULT_LLM_EXTRA_BODY,
    _DEFAULT_MANIFEST_KEY,
    _DEFAULT_MANIFEST_KEY_ID as _DEFAULT_MANIFEST_KEY_ID,
)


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


# 定价与维保口径
COST_METHOD = _pricing.COST_METHOD
FIFO_SCOPE = _pricing.FIFO_SCOPE
OPENING_COST_POLICY = _pricing.OPENING_COST_POLICY
COST_PURCHASE_TYPES = _pricing.COST_PURCHASE_TYPES
REVENUE_BUSINESS_TYPES = _pricing.REVENUE_BUSINESS_TYPES
TAX_BASIS = _pricing.TAX_BASIS
PROFIT_VAT_RATE = _pricing.PROFIT_VAT_RATE
MAINT_COST_START_DATE = _maintenance.MAINT_COST_START_DATE
MAINT_TRACE_MAX_MONTHS = _maintenance.MAINT_TRACE_MAX_MONTHS
MAINT_SALES_REF_BUSINESS_TYPES = _maintenance.MAINT_SALES_REF_BUSINESS_TYPES
MAINT_POOL_EXCLUDE_PNS = _maintenance.MAINT_POOL_EXCLUDE_PNS
MAINT_TAX_PREFERENCE = _maintenance.MAINT_TAX_PREFERENCE
MAINT_PRICE_WINDOW_DAYS = _maintenance.MAINT_PRICE_WINDOW_DAYS
MAINT_BUDGET_WARN_PCT = _maintenance.MAINT_BUDGET_WARN_PCT
MAINT_EXPENSE_ACTIVE_STATUS = _maintenance.MAINT_EXPENSE_ACTIVE_STATUS
RKD_RETURN_TEST_RESULTS = _maintenance.RKD_RETURN_TEST_RESULTS
RKD_RETURN_CATEGORIES = _maintenance.RKD_RETURN_CATEGORIES
EXPENSE_RECONCILE_FORMAL_BASIS = _maintenance.EXPENSE_RECONCILE_FORMAL_BASIS
MAINTENANCE_WAREHOUSE_APPROVED_HEADER_CONTRACTS: dict[
    str, tuple[tuple[tuple[str, str], ...], ...]
] = _maintenance.MAINTENANCE_WAREHOUSE_APPROVED_HEADER_CONTRACTS
MAINTENANCE_WAREHOUSE_APPROVED_CONTRACT_METADATA: dict[
    str, dict[str, dict[str, object]]
] = _maintenance.MAINTENANCE_WAREHOUSE_APPROVED_CONTRACT_METADATA
TARGET_MARGIN = _pricing.TARGET_MARGIN
POOL_POLICY_VAT_RATE = _pricing.POOL_POLICY_VAT_RATE
POOL_OVERSIZE_MEMBERS = _pricing.POOL_OVERSIZE_MEMBERS
POOL_PREMIUM_WARN_PCT = _pricing.POOL_PREMIUM_WARN_PCT
POOL_SUPPLY_MIN_ORDERS = _pricing.POOL_SUPPLY_MIN_ORDERS
POOL_SUPPLY_MIN_SUPPLIERS = _pricing.POOL_SUPPLY_MIN_SUPPLIERS
POOL_SUPPLY_RECENT_DAYS = _pricing.POOL_SUPPLY_RECENT_DAYS
POOL_RANK_ANALYZE_CAP = _pricing.POOL_RANK_ANALYZE_CAP
RECENT_PURCHASE_DAYS = _pricing.RECENT_PURCHASE_DAYS
REF_PRICE_DAYS = _pricing.REF_PRICE_DAYS
REF_PRICE_MAX_N = _pricing.REF_PRICE_MAX_N

# 只统计已生效（入库不过滤，业务查询过滤）
ACTIVE_STATUS_ONLY = True
ACTIVE_STATUS = "已生效"  # "生效"状态字面量单一真值源（曾在 5 个 service 各定义一遍）

# 导入、检索与采购分析
DEFAULT_IMPORT_MODE = _imports.DEFAULT_IMPORT_MODE
INVENTORY_EXCLUDED_WAREHOUSES = _imports.INVENTORY_EXCLUDED_WAREHOUSES
MAX_UPLOAD_MB = _imports.MAX_UPLOAD_MB
MAX_IMPORT_FILES = _imports.MAX_IMPORT_FILES
IMPORT_XLSX_MAX_WORKSHEETS = _imports.IMPORT_XLSX_MAX_WORKSHEETS
IMPORT_XLSX_MAX_MEMBERS = _imports.IMPORT_XLSX_MAX_MEMBERS
IMPORT_XLSX_MAX_UNCOMPRESSED_BYTES = _imports.IMPORT_XLSX_MAX_UNCOMPRESSED_BYTES
IMPORT_XLSX_MAX_COMPRESSION_RATIO = _imports.IMPORT_XLSX_MAX_COMPRESSION_RATIO
IMPORT_XLSX_MAX_COLUMNS = _imports.IMPORT_XLSX_MAX_COLUMNS
IMPORT_XLSX_MAX_DECLARED_CELLS = _imports.IMPORT_XLSX_MAX_DECLARED_CELLS
IMPORT_MAX_ROWS = _imports.IMPORT_MAX_ROWS

BRAND_SYNONYMS: list[list[str]] = _catalog.BRAND_SYNONYMS
SEARCH_MISS_LOG = _catalog.SEARCH_MISS_LOG
RESOLVE_LOW_CONFIDENCE = _catalog.RESOLVE_LOW_CONFIDENCE
CANDIDATE_MIN_SCORE = _catalog.CANDIDATE_MIN_SCORE
CANDIDATE_TOP_N = _catalog.CANDIDATE_TOP_N
DUP_COMPACT_MIN_LEN = _catalog.DUP_COMPACT_MIN_LEN
BRAND_PLACEHOLDERS = _catalog.BRAND_PLACEHOLDERS
CANDIDATE_STALE_DAYS = _catalog.CANDIDATE_STALE_DAYS

ANALYSIS_FREQ_THRESHOLD = _purchasing.ANALYSIS_FREQ_THRESHOLD
ANALYSIS_DEFAULT_DAYS = _purchasing.ANALYSIS_DEFAULT_DAYS
ANALYSIS_DAILY_MAX_DAYS = _purchasing.ANALYSIS_DAILY_MAX_DAYS
ANALYSIS_TOP_N = _purchasing.ANALYSIS_TOP_N
ANALYSIS_MAX_DAYS = _purchasing.ANALYSIS_MAX_DAYS
ANALYSIS_MAX_LINES = _purchasing.ANALYSIS_MAX_LINES
ANALYSIS_EXCLUDE_SOURCE_TYPES = _purchasing.ANALYSIS_EXCLUDE_SOURCE_TYPES
ANALYSIS_FALLBACK_VAT = _purchasing.ANALYSIS_FALLBACK_VAT
SOURCE_CHANNEL_NAME_KEYWORDS = _purchasing.SOURCE_CHANNEL_NAME_KEYWORDS
SOURCE_CHANNEL_COMPANY_WORDS = _purchasing.SOURCE_CHANNEL_COMPANY_WORDS
SOURCE_CHANNEL_COMPANY_WORDS_EN = _purchasing.SOURCE_CHANNEL_COMPANY_WORDS_EN
SOURCE_CHANNEL_PERSONAL = _purchasing.SOURCE_CHANNEL_PERSONAL
SOURCE_CHANNEL_DEFAULT = _purchasing.SOURCE_CHANNEL_DEFAULT
SOURCE_CHANNEL_UNKNOWN = _purchasing.SOURCE_CHANNEL_UNKNOWN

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

FIELD_GROUPS = _field_groups.FIELD_GROUPS
