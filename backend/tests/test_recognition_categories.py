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
        session.add(PN(pn_display="DISK-1", pn_norm="DISK-1", created_by=owner, category_major="硬盘"))
        session.flush()
        first = recognition_category_options(session)
        assert first == ("硬盘",)
        session.add(PN(pn_display="CPU-1", pn_norm="CPU-1", created_by=owner, category_major="处理器"))
        session.flush()
        # TTL 内继续使用同一列表，不逐次识别查询。
        assert recognition_category_options(session) == ("硬盘",)
        reset_recognition_category_cache()
        # 数量并列时按名称稳定排序（Unicode 序），不依赖插入顺序。
        assert recognition_category_options(session) == ("处理器", "硬盘")
        assert recognition_categories._cached is not None
