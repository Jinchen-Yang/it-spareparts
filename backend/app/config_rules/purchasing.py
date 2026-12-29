"""采购分析窗口与来源渠道分类规则。"""

from decimal import Decimal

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
