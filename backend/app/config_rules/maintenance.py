"""维保成本、返还、报销和仓库模板审核规则。"""

from datetime import date
from decimal import Decimal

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
