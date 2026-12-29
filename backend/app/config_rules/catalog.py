"""备件型号检索、别名与治理候选规则。"""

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
