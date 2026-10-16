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
