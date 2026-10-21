"""品类归并与模型列表：词表固定、列表来自库内实际数据并可缓存。"""

import pytest
from sqlalchemy import select

from app.models import PN, User
from app.services.recognition_categories import (
    UNKNOWN_CATEGORY,
    canonical_category,
    recognition_category_options,
    reset_recognition_category_cache,
    sanitize_category_option,
)

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        ("硬盘", "", "硬盘"),
        ("服务器配件", "SAS 硬盘", "硬盘"),
        ("处理器", "", "处理器"),
        ("CPU", "", "处理器"),
        ("内存条 DDR4", "", "内存"),
        ("网络设备", "", "网络设备"),
        ("服务器配件", "系统主板", "主板"),
        ("服务器配件", "", None),
        ("", "", None),
        (None, None, None),
        ("导轨套件", "", "配件结构件"),
        ("万兆网卡", "", "板卡"),
        ("光盘驱动器", "", "光驱"),
    ],
)
def test_canonical_category_prefers_minor_over_major(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 「X+Y」复合词按词尾中心词归类：背板/托架/散热/电池等依附大类
        # 先于硬盘/CPU/内存等核心部件判定，否则「硬盘背板」会被归成硬盘。
        ("服务器配件", "硬盘背板", "主板"),
        ("服务器配件", "硬盘底板", "主板"),
        ("服务器配件", "电源背板", "主板"),
        ("服务器配件", "硬盘托架", "配件结构件"),
        ("服务器配件", "硬盘支架", "配件结构件"),
        ("服务器配件", "硬盘笼", "配件结构件"),
        ("服务器配件", "RAID卡电池", "电池电容"),
        ("服务器配件", "主板电池", "电池电容"),
        ("服务器配件", "主板电容", "电池电容"),
        ("服务器配件", "CPU散热器", "风扇散热"),
        ("服务器配件", "内存散热片", "风扇散热"),
        ("服务器配件", "电源风扇", "风扇散热"),
        # 「机箱」常作前置容器词：按词尾中心词归风扇/电源/背板，
        # 不能因属结构件就抢先；裸「机箱」仍归配件结构件。
        ("服务器配件", "机箱风扇", "风扇散热"),
        ("服务器配件", "机箱散热风扇", "风扇散热"),
        ("服务器配件", "机箱电源", "电源"),
        ("服务器配件", "机箱背板", "主板"),
        ("机箱", "", "配件结构件"),
        ("服务器机箱", "", "配件结构件"),
        # 核心部件与泛词不受复合词优先级影响：泛「卡/适配器」仍居末。
        ("硬盘", "", "硬盘"),
        ("服务器配件", "SAS 硬盘", "硬盘"),
        ("万兆网卡", "", "板卡"),
        ("服务器配件", "电源适配器", "电源"),
        ("光盘驱动器", "", "光驱"),
        ("服务器配件", "系统主板", "主板"),
    ],
)
def test_canonical_category_compound_words_follow_head_word(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 结构件接管复合词与托架/挡片类：不被前置核心词或泛词「卡」抢走。
        ("服务器配件", "硬盘卡托", "配件结构件"),
        ("内存挡片", "", "配件结构件"),
        ("服务器配件", "内存挡板", "配件结构件"),
        ("卡扣", "", "配件结构件"),
        ("硬盘卡扣", "", "配件结构件"),
        ("Tray", "", "配件结构件"),
        ("Hard Drive Tray", "", "配件结构件"),
        ("Caddy", "", "配件结构件"),
        ("Fan Tray", "", "配件结构件"),
        # 英文整词：Fan/Heatsink 归风扇散热，结构件词（Tray）除外。
        ("Fan", "", "风扇散热"),
        ("Fans", "", "风扇散热"),
        ("CPU Fan", "", "风扇散热"),
        ("Heatsink", "", "风扇散热"),
        ("Heatsinks", "", "风扇散热"),
        # Backplane 与「硬盘背板」同归主板；Hard Drive 归硬盘。
        ("Backplane", "", "主板"),
        ("Backplanes", "", "主板"),
        ("Hard Drive Backplane", "", "主板"),
        ("Hard Drive", "", "硬盘"),
        ("Hard Drives", "", "硬盘"),
        # RAM 族与 Memory 按整词归内存（NVRAM=非易失内存也归内存）；
        # DDR4/DIMM 维持原命中（含复数子串）。
        ("RAM", "", "内存"),
        ("ram", "", "内存"),
        ("DRAM", "", "内存"),
        ("SDRAM", "", "内存"),
        ("NVRAM", "", "内存"),
        ("nvram", "", "内存"),
        ("8GB RAM", "", "内存"),
        ("内存RAM", "", "内存"),
        ("Memory", "", "内存"),
        ("MEMORY", "", "内存"),
        ("DDR4", "", "内存"),
        ("DIMMs", "", "内存"),
        # RAM 出现在英文长词内部时不得命中（整词边界）。
        ("Frame", "", None),
        ("Program", "", None),
        ("PROGRAM", "", None),
        ("PARAMETER", "", None),
        ("Parameters", "", None),
        ("Ramsey", "", None),
        ("Fancy", "", None),
        # 电源与板卡的英文整词。
        ("Power Supply", "", "电源"),
        ("POWER SUPPLIES", "", "电源"),
        ("800W Power Supply", "", "电源"),
        ("Riser", "", "板卡"),
        ("Riser Card", "", "板卡"),
        ("Risers", "", "板卡"),
    ],
)
def test_canonical_category_structural_and_english_tokens(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 钉住 Riser 组合的归并现状：与核心部件组合时按前置部件归类
        # （内存/硬盘规则在板卡之前），只有服务器语境的 Riser 才落板卡。
        ("Memory Riser", "内存"),
        ("Riser for memory", "内存"),
        ("SSD Riser", "硬盘"),
        ("PCIe Riser Card", "板卡"),
    ],
)
def test_canonical_category_riser_combinations_follow_component(text, expected):
    assert canonical_category(text, "") == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # Riser 归板卡需要服务器语境：Card/Board、PCIe/PCI-E/PCI 前缀或
        # 整串裸 Riser；「handlebar riser」（车把增高件）不带语境，按
        # 品类未知处理，不误归板卡。
        ("Handlebar Riser", "", None),
        ("handlebar riser", "", None),
        ("Bicycle Riser", "", None),
        ("Riser Assembly", "", None),
        ("Riser Cardboard", "", None),
        ("Surpriser Board", "", None),
        ("Surpriser Card", "", None),
        ("PCIe Riserside", "", None),
        ("SuperPCIe Riser", "", None),
        ("2U Riser", "", None),
        ("Riser Board", "", "板卡"),
        ("PCIe Riser", "", "板卡"),
        ("PCI-E Riser", "", "板卡"),
        ("PCI Riser", "", "板卡"),
    ],
)
def test_canonical_category_riser_requires_server_context(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 数字粘连的 RAM 写法仍归内存：边界只挡字母不挡数字。
        ("16GRAM", "", "内存"),
        ("RAM16G", "", "内存"),
        ("32GBRAM", "", "内存"),
        ("16GB RAM", "", "内存"),
        ("8Gbram", "", "内存"),
        ("DDR4 3200 RAM", "", "内存"),
        # 字母粘连的英文长词依旧不得命中（整词边界 + 显式 GB 式）。
        ("Frame", "", None),
        ("Program", "", None),
        ("PARAMETER", "", None),
        ("Tram", "", None),
        ("5Grams", "", None),
    ],
)
def test_canonical_category_digit_glued_ram_hits_memory(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 结构件英文词补齐：Blank/Blanking/Filler/Bracket/Rail/Bezel/Cage，
        # 「Hard Drive Blank」「Memory Blank」「DIMM Blank」与「内存挡片」
        # 同口径归结构件，不被前置核心词（硬盘/内存）抢先。
        ("Hard Drive Blank", "", "配件结构件"),
        ("HDD Blank", "", "配件结构件"),
        ("Memory Blank", "", "配件结构件"),
        ("DIMM Blank", "", "配件结构件"),
        ("Blanking Panel", "", "配件结构件"),
        ("Filler Panel", "", "配件结构件"),
        ("Fan Bracket", "", "配件结构件"),
        ("Server Rail", "", "配件结构件"),
        ("Rails", "", "配件结构件"),
        ("Front Bezel", "", "配件结构件"),
        ("Hard Drive Cage", "", "配件结构件"),
        # HDD/SSD/HD 与 Tray/Caddy 的纯字母粘连式由显式组合覆盖。
        ("HDDTray", "", "配件结构件"),
        ("SSDCaddy", "", "配件结构件"),
        # Battery/BBU 归电池电容；RAID 前缀不抢走（同「RAID卡电池」）。
        ("Battery", "", "电池电容"),
        ("RAID Battery", "", "电池电容"),
        ("BBU", "", "电池电容"),
        ("RAID BBU", "", "电池电容"),
    ],
)
def test_canonical_category_structural_english_words(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 分隔符变体：连字符/零分隔的英文复合词仍按原口径归类。
        ("Hard-Drive", "", "硬盘"),
        ("HardDrive", "", "硬盘"),
        ("Heat sink", "", "风扇散热"),
        ("Heat-Sink", "", "风扇散热"),
        ("PowerSupply", "", "电源"),
        ("Power-Supply", "", "电源"),
    ],
)
def test_canonical_category_separator_variants(major, minor, expected):
    assert canonical_category(major, minor) == expected


@pytest.mark.parametrize(
    ("major", "minor", "expected"),
    [
        # 全角字母/数字先 NFKC 折半再比对；常规中文不受影响。
        ("ＲＡＭ", "", "内存"),
        ("ＨＤＤ", "", "硬盘"),
        ("Ｆａｎ", "", "风扇散热"),
        ("ＰｏｗｅｒＳｕｐｐｌｙ", "", "电源"),
        ("内存条 ＤＤＲ４", "", "内存"),
        ("硬盘", "", "硬盘"),
        ("服务器配件", "", None),
    ],
)
def test_canonical_category_nfkc_normalizes_fullwidth(major, minor, expected):
    assert canonical_category(major, minor) == expected


def test_sanitize_category_option_bounds():
    assert sanitize_category_option("硬盘") == "硬盘"
    assert sanitize_category_option(" unknown ") == UNKNOWN_CATEGORY
    assert sanitize_category_option("") is None
    assert sanitize_category_option("x" * 25) is None
    assert sanitize_category_option("硬盘\x00") is None


@pytest.mark.usefixtures("users")
def test_options_come_from_active_catalog_sorted_by_count(postgres_database):
    with postgres_database.sessions() as session:
        owner = session.scalar(select(User.id).limit(1))

        def add(display, **fields):
            session.add(PN(pn_display=display, pn_norm=display, created_by=owner, **fields))

        add("DISK-1", category_major="硬盘")
        add("DISK-2", category_major="服务器配件", category_minor="SAS 硬盘")
        add("DISK-3", category_major="硬盘")
        add("CPU-1", category_major="处理器")
        add("MERGED-1", category_major="硬盘", merged_into_id=None, catalog_active=False)
        session.flush()
        merged = session.scalar(select(PN).where(PN.pn_norm == "MERGED-1"))
        add("ALIAS-1", category_major="硬盘", merged_into_id=merged.id, catalog_active=False)
        add("MIXED-1", category_major="服务器配件")
        session.flush()
        options = recognition_category_options(session)
        # 只有主商品参与计数：硬盘 2、处理器 1；服务器配件无法归并不进列表。
        assert options == ("硬盘", "处理器")


@pytest.mark.usefixtures("users")
def test_options_cached_until_reset(postgres_database):
    from app.services import recognition_categories

    with postgres_database.sessions() as session:
        owner = session.scalar(select(User.id).limit(1))
        session.add(
            PN(pn_display="DISK-1", pn_norm="DISK-1", created_by=owner, category_major="硬盘")
        )
        session.flush()
        first = recognition_category_options(session)
        assert first == ("硬盘",)
        session.add(
            PN(pn_display="CPU-1", pn_norm="CPU-1", created_by=owner, category_major="处理器")
        )
        session.flush()
        # TTL 内继续使用同一列表，不逐次识别查询。
        assert recognition_category_options(session) == ("硬盘",)
        reset_recognition_category_cache()
        # 数量并列时按名称稳定排序（Unicode 序），不依赖插入顺序。
        assert recognition_category_options(session) == ("处理器", "硬盘")
        assert recognition_categories._cached is not None
