"""只用脱敏录制的搜索噪声与图标地址验证完整商品身份。"""

import asyncio

import pytest

from app.agents.contracts import Evidence, ResearchError
from app.agents.graph import ResearchNodes
from app.agents.relevance import mentions_pn, partition_evidence, product_page, relevant_evidence


def evidence(title, url="https://vendor.example/parts/detail", snippet=""):
    return Evidence(title=title, url=url, snippet=snippet)


def test_full_pn_does_not_match_a_different_suffix_or_containing_identifier():
    assert mentions_pn("Samsung DEMO5273CH0 - YH9 memory", "DEMO5273CH0-YH9")
    assert not mentions_pn("DEMO5273CH0-YH90", "DEMO5273CH0-YH9")
    assert not mentions_pn("DEMO5273CH0-YH9-R2", "DEMO5273CH0-YH9")
    assert not mentions_pn("DEMO5273CH0-YH8", "DEMO5273CH0-YH9")
    assert not mentions_pn("XXDEMO5273CH0-YH9", "DEMO5273CH0-YH9")
    assert not mentions_pn("XX-DEMO5273CH0-YH9", "DEMO5273CH0-YH9")
    assert not mentions_pn("DEMO5273CH0-YH9.2", "DEMO5273CH0-YH9")
    assert not mentions_pn("DEMO5273CH0-YH9.html", "DEMO5273CH0-YH9")


def test_search_noise_is_removed_without_rewriting_product_urls():
    exact = evidence("DEMO5273CH0-YH9 4GB memory", "https://vendor.example/item?id=123&lang=en")
    other = evidence("Other product", snippet="Compatible with DEMO5273CH0-YH9")
    rows = [
        evidence("闲鱼 App", "https://apps.example/"),
        evidence("许闲教授", "https://university.example/"),
        evidence("DEMO5273CH0-YH8 8GB memory"),
        other,
        exact,
    ]
    result = relevant_evidence(rows, "DEMO5273CH0-YH9", {})
    assert result == [exact]
    assert str(result[0].url) == "https://vendor.example/item?id=123&lang=en"


def test_compatible_product_snippet_cannot_supply_another_models_specs():
    other = evidence(
        "DEMO5273CH0-YH8",
        "https://vendor.example/DEMO5273CH0-YH8.html",
        "8GB replacement compatible with DEMO5273CH0-YH9",
    )
    accepted, rejected = partition_evidence([other], "DEMO5273CH0-YH9", {})
    assert accepted == [] and rejected[0]["reason"] == "pn_not_matched"
    with pytest.raises(ResearchError, match="未包含可追溯"):
        asyncio.run(
            ResearchNodes(None).classify(
                {
                    "search": {"evidence": accepted, "rejected_evidence": rejected},
                }
            )
        )


@pytest.mark.parametrize(
    "title",
    [
        "OTHER RAM 16GB Replacement for Samsung DEMO5273CH0-YH9 DDR4 ECC RDIMM",
        "16GB memory compatible with Samsung DEMO5273CH0-YH9",
        "替代三星 DEMO5273CH0-YH9 服务器内存",
        "兼容 DEMO5273CH0-YH9 内存替代件",
    ],
)
def test_title_replacement_reference_is_not_the_target_product(title):
    row = evidence(title, "https://vendor.example/parts/DEMO5273CH0-YH9.html")
    accepted, rejected = partition_evidence([row], "DEMO5273CH0-YH9", {})
    assert not accepted
    assert rejected[0]["reason"] == "compatibility_reference"


@pytest.mark.parametrize(
    "title",
    [
        "Samsung DEMO5273CH0-YH9 memory compatible with server A",
        "三星 DEMO5273CH0-YH9 内存 适用于服务器 A",
        "Samsung DEMO5273CH0-YH9 replacement for old server memory",
    ],
)
def test_target_identity_before_compatibility_context_remains_accepted(title):
    row = evidence(title)
    assert relevant_evidence([row], "DEMO5273CH0-YH9", {}) == [row]


def test_url_html_suffix_is_distinct_from_pn_revision_and_prefix():
    exact = evidence("Product", "https://vendor.example/DEMO5273CH0-YH9.html")
    htm = evidence("Product", "https://vendor.example/DEMO5273CH0-YH9.htm")
    query = evidence("Product", "https://vendor.example/product?sku=DEMO5273CH0-YH9")
    rows = [
        exact,
        htm,
        query,
        evidence("Product", "https://vendor.example/DEMO5273CH0-YH9.2.html"),
        evidence("Product", "https://vendor.example/XX-DEMO5273CH0-YH9.html"),
    ]
    assert relevant_evidence(rows, "DEMO5273CH0-YH9", {}) == [exact, htm, query]


@pytest.mark.parametrize(
    "path", ["search", "search.html", "catalog", "listing", "en/search", "catalog/demo"]
)
def test_search_and_listing_paths_cannot_become_product_pages_from_sku_query(path):
    url = f"https://vendor.example/{path}?sku=DEMO5273CH0-YH9"
    assert not product_page(url)
    assert relevant_evidence([evidence("DEMO5273CH0-YH9", url)], "DEMO5273CH0-YH9", {}) == []


def test_homepage_is_not_a_citable_product_source_and_keeps_rejection_reason():
    accepted, rejected = partition_evidence(
        [evidence("DEMO-123456 memory", "https://vendor.example/")], "DEMO-123456", {}
    )
    assert accepted == []
    assert rejected == [
        {
            "title": "DEMO-123456 memory",
            "url": "https://vendor.example/",
            "reason": "homepage_or_listing",
        }
    ]
    with pytest.raises(ResearchError, match="未包含可追溯"):
        asyncio.run(
            ResearchNodes(None).classify(
                {
                    "search": {
                        "evidence": [],
                        "rejected_evidence": rejected,
                    }
                }
            )
        )


def test_homepage_cannot_qualify_for_automatic_fields_even_if_returned_by_adapter():
    root = "https://vendor.example/"
    scored = ResearchNodes(None).score(
        {
            "search": {"evidence": [{"url": root}]},
            "threshold": 0.7,
            "images": [],
            "fields": [
                {"field": "summary", "value": "真实商品", "confidence": 0.99, "source_urls": [root]}
            ],
        }
    )
    assert not scored["fields"][0]["eligible"]


@pytest.mark.parametrize("copy", ["不提供保修或退换", "一年质保", "No refunds", "Returns accepted"])
def test_unauthorized_sales_policies_cannot_be_auto_applied(copy):
    source = "https://vendor.example/parts/DEMO-123456"
    scored = ResearchNodes(None).score(
        {
            "search": {"evidence": [{"url": source}]},
            "threshold": 0.7,
            "images": [],
            "fields": [
                {
                    "field": "bad_description",
                    "value": copy,
                    "confidence": 0.99,
                    "source_urls": [source],
                }
            ],
        }
    )
    assert not scored["fields"][0]["eligible"]
    assert "包含未授权售后政策" in scored["fields"][0]["adjustments"]


def test_short_numeric_pn_requires_product_context_not_dates_or_parameter_substrings():
    context = {"fields": {"category_major": "处理器", "manufacturer": "AMD"}}
    exact = evidence("AMD EPYC 7443 Processor")
    rows = [
        evidence("Order 7443"),
        evidence("AMD memory speed 7443MHz"),
        evidence("CPU 17443"),
        evidence("CPU E5-7443"),
        evidence("Generic processor", snippet="EPYC 7443"),
        exact,
    ]
    assert relevant_evidence(rows, "7443", context) == [exact]
    assert relevant_evidence([exact], "7443", {}) == []


def test_short_pn_accepts_upstream_category_vocabulary_without_a_brand():
    for pn, category, title in [
        ("7443", "CPU", "AMD EPYC 7443 Processor"),
        ("7W83", "CPU", "AMD EPYC 7W83 Processor"),
        ("8350C", "CPU", "Intel Xeon 8350C Processor"),
        ("1234", "四代内存-DDR4(PC4)", "DDR4 RDIMM 1234"),
        ("5678", "卡/网卡NIC", "Ethernet Adapter 5678"),
    ]:
        row = evidence(title)
        context = {"fields": {"brand": "", "manufacturer": "", "category_major": category}}
        assert relevant_evidence([row], pn, context) == [row]


def test_discovery_skips_homepages_and_decorative_assets():
    calls = []

    class Discovery:
        async def discover_images(self, url):
            calls.append(url)
            return [
                "https://img.example/logo-square.png",
                "https://img.example/header/menu.svg",
                "https://img.example/homepage/hero.jpg",
                "https://img.example/DEMO-123456.jpg",
            ]

    nodes = ResearchNodes(None, Discovery())
    result = asyncio.run(
        nodes.discover_images(
            {
                "search": {
                    "evidence": [
                        {"url": "https://vendor.example/"},
                        {"url": "https://vendor.example/products"},
                        {"url": "https://vendor.example/products/DEMO-123456"},
                    ]
                }
            }
        )
    )
    assert calls == ["https://vendor.example/products/DEMO-123456"]
    assert result["search"]["evidence"][-1]["image_urls"] == ["https://img.example/DEMO-123456.jpg"]


def test_unselected_images_do_not_fill_budget_and_model_selected_images_rank_first():
    source = "https://vendor.example/products/DEMO-123456"
    images = [f"https://img.example/photo-{i}.jpg" for i in range(30)]

    def choice(index, confidence):
        return {
            "url": images[index],
            "source_url": source,
            "confidence": confidence,
            "has_foreign_watermark": False,
        }

    state = {
        "search": {"evidence": [{"url": source, "image_urls": images}]},
        "analysis": {"images": [choice(0, 0), choice(1, 0.4), choice(29, 0.95)]},
    }
    result = ResearchNodes(None).find_images(state)
    assert result["images"] == [choice(29, 0.95), choice(1, 0.4)]
    state["analysis"]["images"] = []
    assert ResearchNodes(None).find_images(state)["images"] == []
