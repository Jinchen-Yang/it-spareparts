"""贴码识别品类口径：把库里杂乱品类归并为少量规范大类，模型与匹配比对共用。

规范大类词表是代码固定口径（值不来自数据库），但“哪些大类出现在库里、
按数量排序的完整列表”来自数据库实际数据并可缓存；未命中任何规则的
原始品类（含“服务器配件”这类混合兜底）不进入模型列表，比对时按品类
未知处理，不冒充实证一致或不符。
"""

import re
import unicodedata
from threading import Lock
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import PN


def _token(pattern: str) -> str:
    """英文整词匹配：前后不与 ASCII 字母相邻才算命中，数字可邻接。

    不能用 \\b：Python 正则把 CJK 也算 \\w，「内存RAM」在 \\bRAM\\b 下会因
    存/R 都是词字符而不命中；这里把边界限定为 ASCII 字母（第四轮评审从
    字母数字收紧为仅字母），「16GRAM」「RAM16G」这类数字粘连写法仍可命中，
    PROGRAM／Frame 这类英文长词内部出现时依旧不误触；纯字母粘连
    （HDDTray、32GBRAM）由词表里的显式组合式另行覆盖。
    """
    return rf"(?<![A-Za-z]){pattern}(?![A-Za-z])"


# Riser 只在有服务器语境时归板卡：Riser Card/Board、PCIe/PCI-E/PCI 前缀、
# 或整串裸 Riser/Risers（本库为服务器备件，单独成串按转接卡理解）。
# 「handlebar riser」这类非服务器零件不带上述语境，不归板卡、按品类未知
# 处理——未知只影响近似剔除与一致性展示，比误归安全；与 Memory/SSD 等核心
# 部件组合的 Riser 由更早的内存/硬盘规则按前置部件归类，到不了这里。
_RISER = (
    f"{_token(r'Risers?[- ]+(?:Cards?|Boards?)')}"
    f"|{_token(r'PCI(?:-?E)?[- ]*Risers?')}"
    # 裸 Riser 仍须整串相等；短语的两端不能粘连其他英文单词。
    r"|^[^A-Za-z0-9]*Risers?[^A-Za-z0-9]*$"
)


# 顺序即规则优先级。中文品类复合词中心词在后（硬盘背板是背板、CPU散热器
# 是散热器、RAID卡电池是电池），所以托架/散热/电池/背板这类「依附于核心
# 部件的附件」大类必须先判，否则前置的核心词（硬盘、CPU、内存）会抢先把
# 复合词误归并；硬盘、处理器等核心部件随后；最泛的板卡（含单字「卡」与
# 适配器）仍放最后，避免「电源适配器」被误归板卡。「机箱」虽属结构件，
# 但常作前置容器词（机箱风扇、机箱电源、机箱背板），单独排在核心部件之
# 后，裸「机箱」与「服务器机箱」仍归配件结构件。结构件词表另含卡托/挡片/
# 卡扣与英文整词 Tray/Caddy/Cage/Blank/Blanking/Filler/Bracket/Rail/Bezel：
# 单字「卡」泛词仍居板卡末位，但卡托、卡扣已被结构件先行接管，「硬盘卡托」
# 不再误归硬盘、「卡扣」不再误归板卡、「Hard Drive Blank」「Memory Blank」
# 「DIMM Blank」按 Blank 归结构件（与「内存挡片」同口径）；「Fan Tray」
# 「Hard Drive Tray」按 Tray 归结构件，与「硬盘笼」同口径；HDD/SSD/HD 与
# Tray/Caddy 的纯字母粘连式（HDDTray、SSDCaddy）由显式组合覆盖。英文品类
# 按整词（_token）纳入，大小写不敏感：Fan/Heat sink 归风扇散热、Backplane
# 归主板（同「硬盘背板」）、Hard Drive（含 Hard-Drive/HardDrive）归硬盘、
# Memory 归内存、Power Supply（含 PowerSupply）归电源、Battery/BBU 归电池
# 电容（同「RAID卡电池」，RAID 前缀不抢走）；Riser 按服务器语境归板卡
# （见 _RISER）；RAM 族（RAM/DRAM/SDRAM/NVRAM）按整词边界命中，数字可
# 邻接（16GRAM、RAM16G），32GBRAM 式纯字母粘连由 \dGB?RAM 显式覆盖，
# Frame/Program/PARAMETER 不再误触内存，NVRAM=非易失内存（多为 RAID 卡
# 缓存模块）也归内存；DDR\d、DIMM、HDD、SSD、PSU 维持原有子串命中。
# 比对和模型列表都用归并后的值。已知取舍：「SSD扩展卡」「内存转接卡」
# 仍按前置核心词归类（板卡泛词居末的代价），「SFP网卡」按 SFP 归线缆
# （线缆在板卡前，沿旧序），「Tray 光驱」这类英文前置词会被 Tray 先归结
# 构件（与「硬盘笼」同一依附词优先的代价），「Riser Assembly」「2U Riser」
# 这类无语境词的 Riser 组合按品类未知处理（宁可未知不可误归）。
CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "配件结构件",
            f"导轨|挡板|挡片|托架|面板|支架|滑轨|托盘|笼|卡托|卡扣"
            f"|{_token(r'Trays?')}|{_token(r'Cadd(?:y|ies)')}"
            f"|{_token(r'Cages?')}|{_token(r'Blanks?')}|{_token(r'Blankings?')}"
            f"|{_token(r'Fillers?')}|{_token(r'Brackets?')}|{_token(r'Rails?')}"
            f"|{_token(r'Bezels?')}|(?:HDD|SSD|HD)(?:Trays?|Cadd(?:y|ies))",
        ),
        ("风扇散热", rf"风扇|散热|{_token(r'Fans?')}|{_token(r'Heat[- ]?Sinks?')}"),
        (
            "电池电容",
            rf"电池|电容|{_token(r'Batter(?:y|ies)')}|BBU",
        ),
        ("主板", rf"主板|背板|底板|{_token(r'Backplanes?')}"),
        ("硬盘", rf"硬盘|HDD|SSD|固态|NAS 盘|磁带|{_token(r'Hard[- ]?Drives?')}"),
        ("处理器", r"处理器|CPU"),
        (
            "内存",
            rf"内存|DDR\d|DIMM|{_token(r'(?:NVRAM|SDRAM|DRAM|RAM)')}"
            rf"|\dGB?RAM(?![A-Za-z])|{_token(r'Memory')}",
        ),
        ("电源", rf"电源|PSU|{_token(r'Power[- ]?Suppl(?:y|ies)')}"),
        ("配件结构件", r"机箱"),
        ("网络设备", r"交换机|路由器|防火墙|网络设备"),
        ("光模块线缆", r"光模块|线缆|光缆|跳线|TRANSCEIVER|SFP|AOC|DAC"),
        ("光驱", r"光驱|光盘驱动|DVD|CD-ROM"),
        ("板卡", rf"网卡|适配器|显卡|RAID|HBA|控制器|扩展卡|EXPANDER|GPU|板卡|插卡|卡|{_RISER}"),
    )
)
UNKNOWN_CATEGORY = "unknown"
# 品类列表只在提示词里出现规范词表原文，数据库原始串不进提示词。
_MAX_CATEGORY_LENGTH = 24
_CACHE_TTL_SECONDS = 600
_lock = Lock()
_cached: tuple[float, tuple[str, ...]] | None = None


def canonical_category(category_major: str | None, category_minor: str | None) -> str | None:
    """minor 更具体先判，major 兜底；两者都无法归并时返回 None 表示品类未知。

    归并前先做 NFKC 规范化：全角字母/数字（ＲＡＭ、ＨＤＤ、Ｆａｎ）折成
    半角再比对；NFKC 不改动常规中文用字，中文品类不受影响。长度上限在
    规范化之后判定，避免全角折半后越界的串漏判。
    """
    for value in (category_minor, category_major):
        if not value:
            continue
        text = unicodedata.normalize("NFKC", value.strip())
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
