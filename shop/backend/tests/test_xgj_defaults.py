"""仅在隔离库和模拟开放平台执行。"""

import pytest

from app.models import PN


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("SSD 固态硬盘", "电脑固态硬盘"),
        ("HDD", "机械硬盘"),
        ("硬盘", "其他存储设备"),
        ("GPU 显卡", "电脑显卡"),
        ("内存", "电脑内存"),
        ("硬盘盒", "硬盘盒"),
        ("未知", "其他3C数码配件"),
    ],
)
def test_category_uses_official_publishable_leaf(name, expected):
    from app.xgj.recommend import category_for

    choices = {
        x: x
        for x in (
            "电脑固态硬盘",
            "机械硬盘",
            "其他存储设备",
            "电脑内存",
            "电脑显卡",
            "硬盘盒",
            "其他3C数码配件",
        )
    }
    assert category_for(PN(category_minor=name, category_major="配件"), choices) == expected
    assert category_for(PN(category_minor=name, category_major="配件"), {}) is None
    assert (
        category_for(PN(category_minor=name, category_major="配件"), {"配件": "parent"}) == "parent"
    )
