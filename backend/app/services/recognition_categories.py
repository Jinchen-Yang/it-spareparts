"""贴码识别品类口径：把库里杂乱品类归并为少量规范大类，模型与匹配比对共用。

规范大类词表是代码固定口径（值不来自数据库），但“哪些大类出现在库里、
按数量排序的完整列表”来自数据库实际数据并可缓存；未命中任何规则的
原始品类（含“服务器配件”这类混合兜底）不进入模型列表，比对时按品类
未知处理，不冒充实证一致或不符。
"""

import re
from threading import Lock
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import PN

# 顺序即规则优先级。中文品类复合词中心词在后（硬盘背板是背板、CPU散热器
# 是散热器、RAID卡电池是电池），所以托架/散热/电池/背板这类「依附于核心
# 部件的附件」大类必须先判，否则前置的核心词（硬盘、CPU、内存）会抢先把
# 复合词误归并；硬盘、处理器等核心部件随后；最泛的板卡（含单字「卡」与
# 适配器）仍放最后，避免「电源适配器」被误归板卡。「机箱」虽属结构件，
# 但常作前置容器词（机箱风扇、机箱电源、机箱背板），单独排在核心部件之
# 后，裸「机箱」与「服务器机箱」仍归配件结构件。比对和模型列表都用归并
# 后的值。已知取舍：「SSD扩展卡」「内存转接卡」仍按前置核心词归类（板卡
# 泛词居末的代价），「SFP网卡」按 SFP 归线缆（线缆在板卡前，沿旧序）。
CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("配件结构件", r"导轨|挡板|托架|面板|支架|滑轨|托盘|笼"),
        ("风扇散热", r"风扇|散热"),
        ("电池电容", r"电池|电容"),
        ("主板", r"主板|背板|底板"),
        ("硬盘", r"硬盘|HDD|SSD|固态|NAS 盘|磁带"),
        ("处理器", r"处理器|CPU"),
        ("内存", r"内存|DDR\d|DIMM|RAM"),
        ("电源", r"电源|PSU"),
        ("配件结构件", r"机箱"),
        ("网络设备", r"交换机|路由器|防火墙|网络设备"),
        ("光模块线缆", r"光模块|线缆|光缆|跳线|TRANSCEIVER|SFP|AOC|DAC"),
        ("光驱", r"光驱|光盘驱动|DVD|CD-ROM"),
        ("板卡", r"网卡|适配器|显卡|RAID|HBA|控制器|扩展卡|EXPANDER|GPU|板卡|插卡|卡"),
    )
)
UNKNOWN_CATEGORY = "unknown"
# 品类列表只在提示词里出现规范词表原文，数据库原始串不进提示词。
_MAX_CATEGORY_LENGTH = 24
_CACHE_TTL_SECONDS = 600
_lock = Lock()
_cached: tuple[float, tuple[str, ...]] | None = None


def canonical_category(category_major: str | None, category_minor: str | None) -> str | None:
    """minor 更具体先判，major 兜底；两者都无法归并时返回 None 表示品类未知。"""
    for value in (category_minor, category_major):
        if not value:
            continue
        text = value.strip()
        if not 0 < len(text) <= 100:
            continue
        for name, pattern in CATEGORY_RULES:
            if pattern.search(text):
                return name
    return None


def sanitize_category_option(value: str) -> str | None:
    """进提示词的品类值只允许规范词表形态，超长或含异常字符按未知处理。"""
    text = (value or "").strip()
    if text == UNKNOWN_CATEGORY:
        return UNKNOWN_CATEGORY
    if not 0 < len(text) <= _MAX_CATEGORY_LENGTH or any(
        ord(char) < 32 or ord(char) == 127 for char in text
    ):
        return None
    return text


def reset_recognition_category_cache() -> None:
    global _cached
    with _lock:
        _cached = None


def recognition_category_options(database: Session) -> tuple[str, ...]:
    """库内实际出现的规范大类，按商品数量降序；进程内短缓存避免逐次识别查询。"""
    global _cached
    now = monotonic()
    with _lock:
        if _cached is not None and now - _cached[0] < _CACHE_TTL_SECONDS:
            return _cached[1]
    counts: dict[str, int] = {}
    for major, minor, total in database.execute(
        select(PN.category_major, PN.category_minor, func.count())
        .where(PN.catalog_active.is_(True), PN.merged_into_id.is_(None))
        .group_by(PN.category_major, PN.category_minor)
    ).all():
        canonical = canonical_category(major, minor)
        if canonical is not None:
            counts[canonical] = counts.get(canonical, 0) + total
    options = tuple(
        name for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    with _lock:
        _cached = (now, options)
    return options
