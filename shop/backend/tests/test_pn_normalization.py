"""无需数据库或外网的 PN 归一规则测试。"""

import pytest

from app.services.pn import normalize_pn


@pytest.mark.parametrize("hyphen", list("‐‑‒–—―−﹘﹣－"))
def test_unicode_hyphens_share_the_same_normalized_key(hyphen):
    assert normalize_pn(f" ab{hyphen}12 ") == "AB-12"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ab12", "AB12"),
        ("ab\u00a0\t12", "AB 12"),
        ("  ab   12  ", "AB 12"),
        ("ab-12-a", "AB-12-A"),
        ("ab/12", "AB/12"),
    ],
)
def test_normalization_preserves_model_suffix_and_internal_space(raw, expected):
    assert normalize_pn(raw) == expected


def test_space_and_complete_value_are_part_of_product_identity():
    assert normalize_pn("AB 12") != normalize_pn("AB12")
    assert normalize_pn("AB12") != normalize_pn("AB123")
