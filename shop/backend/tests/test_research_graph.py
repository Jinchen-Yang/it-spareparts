"""纯节点与完整 LangGraph 在离线录制响应下保持相同判定。"""

import asyncio

import pytest
from pydantic import ValidationError

from app.agents.contracts import (
    AnalysisResult,
    Evidence,
    FieldProposal,
    ImageProposal,
    ResearchError,
    SearchResult,
)
from app.agents.graph import ResearchNodes, build_graph

SOURCE = "https://example.com/products/PN-123"


class RecordedResearch:
    async def search(self, pn):
        return SearchResult(evidence=[Evidence(title=pn, url=SOURCE)], tokens=5)

    async def analyze(self, pn, evidence):
        return AnalysisResult(
            fields=[
                FieldProposal(
                    field="brand", value="样例品牌", confidence=0.71, source_urls=[SOURCE]
                ),
                FieldProposal(
                    field="summary", value="临界值待确认", confidence=0.7, source_urls=[SOURCE]
                ),
                FieldProposal(field="good_title", value="无来源不能生效", confidence=0.99),
            ],
            images=[
                ImageProposal(
                    url="https://example.com/photo.jpg", source_url=SOURCE, confidence=0.9
                )
            ],
            tokens=8,
        )


class RecordedDiscovery:
    async def discover_images(self, source_url):
        return ["https://example.com/photo.jpg"]


@pytest.mark.parametrize("threshold", [0.7, 0.1])
def test_compiled_graph_records_nodes_and_strict_threshold(threshold):
    result = asyncio.run(
        build_graph(RecordedResearch(), RecordedDiscovery()).ainvoke(
            {"pn": "PN-123", "threshold": threshold}
        )
    )
    assert [field["eligible"] for field in result["fields"]] == [True, False, False]
    assert result["images"][0]["eligible"] is True
    assert result["tokens"] == 13
    assert [step["node"] for step in result["steps"]] == [
        "search",
        "discover_images",
        "classify",
        "reference",
        "summarize",
        "find_images",
        "score",
    ]


def test_no_search_evidence_does_not_trigger_hallucinated_analysis():
    class Empty(RecordedResearch):
        async def search(self, pn):
            return SearchResult()

        async def analyze(self, pn, evidence):
            raise AssertionError("空证据不能触发资料生成")

    with pytest.raises(ResearchError, match="未包含可追溯"):
        asyncio.run(build_graph(Empty()).ainvoke({"pn": "PN-123", "threshold": 0.7}))


def test_fabricated_citation_and_foreign_watermark_cannot_auto_apply():
    nodes = ResearchNodes(RecordedResearch())
    result = nodes.score(
        {
            "threshold": 0.7,
            "search": {"evidence": [{"url": SOURCE}]},
            "fields": [
                {
                    "field": "brand",
                    "value": "品牌",
                    "confidence": 0.99,
                    "source_urls": ["https://invented.example/"],
                }
            ],
            "images": [
                {
                    "url": "https://example.com/a.jpg",
                    "source_url": SOURCE,
                    "confidence": 0.99,
                    "has_foreign_watermark": True,
                }
            ],
        }
    )
    assert result["fields"][0]["eligible"] is False
    assert result["images"][0]["eligible"] is False


@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), -0.1, 1.1, True, False, "0.99"])
def test_unbounded_confidence_rejected(confidence):
    with pytest.raises(ValidationError):
        FieldProposal(field="brand", value="品牌", confidence=confidence)


def test_model_cannot_emit_database_columns_or_duplicate_fields():
    with pytest.raises(ValidationError):
        FieldProposal(field="qty_on_hand", value="999", confidence=0.9)
    entry = FieldProposal(field="brand", value="品牌", confidence=0.9)
    with pytest.raises(ValidationError):
        AnalysisResult(fields=[entry, entry])


def test_reference_hostname_is_exact_not_substring():
    result = ResearchNodes(RecordedResearch()).reference(
        {
            "search": {
                "evidence": [
                    {"url": "https://goofish.com.evil.example/", "title": "不是真正来源"},
                    {"url": "https://www.goofish.com/item?id=1", "title": "可选参考"},
                ]
            }
        }
    )
    assert len(result["references"]) == 1
    assert result["references"][0]["title"] == "可选参考"


def test_model_invented_image_url_is_not_requested_without_html_evidence():
    result = asyncio.run(
        build_graph(RecordedResearch()).ainvoke({"pn": "PN-123", "threshold": 0.7})
    )
    assert result["images"] == []
    assert result["discovery"][0]["error"]
    assert result["fields"][0]["eligible"] is True


def test_discovery_failure_does_not_abort_text_fields():
    class FailedDiscovery:
        async def discover_images(self, url):
            raise ValueError("private-url-not-for-log")

    result = asyncio.run(
        build_graph(RecordedResearch(), FailedDiscovery()).ainvoke(
            {"pn": "PN-123", "threshold": 0.7}
        )
    )
    assert result["fields"][0]["eligible"] is True
    assert "private-url-not-for-log" not in str(result["discovery"])
    assert result["images"] == []


def test_discovery_budget_keeps_finished_pages_and_cancels_pending_calls(monkeypatch):
    monkeypatch.setattr("app.agents.graph.DISCOVERY_BUDGET_SECONDS", 0.02)
    pages = [f"https://example.com/product/{index}" for index in range(6)]
    called, cancelled = [], []

    class PartialDiscovery:
        async def discover_images(self, url):
            called.append(url)
            if url == pages[0]:
                return ["https://example.com/finished.jpg"]
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(url)

    async def exercise():
        nodes = ResearchNodes(RecordedResearch(), PartialDiscovery())
        result = await nodes.discover_images({"search": {"evidence": [{"url": p} for p in pages]}})
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        return result

    result = asyncio.run(exercise())
    assert called == pages[:4]  # 一个立即完成，三个等待；剩余页面从未进入调用。
    assert set(cancelled) == set(pages[1:4])
    assert result["discovery"][0] == {
        "source_url": pages[0],
        "images": ["https://example.com/finished.jpg"],
    }
    assert all(
        item["error_code"] == "discovery_budget_exhausted" and not item["images"]
        for item in result["discovery"][1:]
    )
    assert result["search"]["evidence"][0]["image_urls"] == ["https://example.com/finished.jpg"]
    assert all(not item["image_urls"] for item in result["search"]["evidence"][1:])


def test_discovery_budget_allows_text_classification_to_continue(monkeypatch):
    monkeypatch.setattr("app.agents.graph.DISCOVERY_BUDGET_SECONDS", 0.02)

    class WaitingDiscovery:
        async def discover_images(self, url):
            await asyncio.Event().wait()

    result = asyncio.run(
        build_graph(RecordedResearch(), WaitingDiscovery()).ainvoke(
            {"pn": "PN-123", "threshold": 0.7}
        )
    )
    assert result["fields"][0]["eligible"] is True
    assert result["fields"][0]["value"] == "样例品牌"
    assert result["images"] == []
    assert result["discovery"][0]["error_code"] == "discovery_budget_exhausted"
    assert "classify" in [step["node"] for step in result["steps"]]


def test_outer_cancellation_propagates_and_cleans_all_discovery_tasks():
    async def exercise():
        called, cancelled = [], []
        started = asyncio.Event()
        pages = [f"https://example.com/product/{index}" for index in range(6)]

        class WaitingDiscovery:
            async def discover_images(self, url):
                called.append(url)
                if len(called) == 3:
                    started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.append(url)

        node = ResearchNodes(RecordedResearch(), WaitingDiscovery())
        task = asyncio.create_task(
            node.discover_images({"search": {"evidence": [{"url": p} for p in pages]}})
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert called == pages[:3]
        assert set(cancelled) == set(called)
        assert not [
            pending for pending in asyncio.all_tasks() if pending is not asyncio.current_task()
        ]

    asyncio.run(exercise())


def test_marketplace_deduction_does_not_round_above_exact_threshold():
    source = "https://www.goofish.com/item?id=123"
    result = ResearchNodes(RecordedResearch()).score(
        {
            "threshold": 0.7,
            "search": {"evidence": [{"url": source}]},
            "fields": [
                {"field": "brand", "value": "品牌", "confidence": 0.8, "source_urls": [source]}
            ],
            "images": [],
        }
    )
    assert result["fields"][0]["confidence"] == 0.7
    assert result["fields"][0]["eligible"] is False


def test_empty_high_confidence_values_cannot_erase_product_information():
    result = ResearchNodes(RecordedResearch()).score(
        {
            "threshold": 0.7,
            "search": {"evidence": [{"url": SOURCE}]},
            "fields": [
                {"field": "summary", "value": "", "confidence": 0.99, "source_urls": [SOURCE]},
                {"field": "specs", "value": {}, "confidence": 0.99, "source_urls": [SOURCE]},
            ],
            "images": [],
        }
    )
    assert all(not field["eligible"] for field in result["fields"])


def test_unrelated_official_result_does_not_remove_marketplace_field_penalty():
    market = "https://www.goofish.com/item?id=123"
    official = "https://vendor.example/specs"
    result = ResearchNodes(RecordedResearch()).score(
        {
            "threshold": 0.7,
            "search": {"evidence": [{"url": market}, {"url": official}]},
            "fields": [
                {"field": "brand", "value": "品牌", "confidence": 0.8, "source_urls": [market]},
                {
                    "field": "summary",
                    "value": "官方说明",
                    "confidence": 0.8,
                    "source_urls": [official],
                },
            ],
            "images": [],
        }
    )
    assert result["fields"][0]["confidence"] == 0.7
    assert result["fields"][0]["eligible"] is False
    assert result["fields"][1]["confidence"] == 0.8
    assert result["fields"][1]["eligible"] is True


@pytest.mark.parametrize("confidence", [True, False, "0.99"])
def test_image_score_requires_numeric_json_value(confidence):
    with pytest.raises(ValidationError):
        ImageProposal(url="https://example.com/a.jpg", source_url=SOURCE, confidence=confidence)


def score_copy(field, value):
    return ResearchNodes(RecordedResearch()).score(
        {
            "threshold": 0.7,
            "search": {"evidence": [{"url": SOURCE}]},
            "fields": [
                {"field": field, "value": value, "confidence": 0.99, "source_urls": [SOURCE]}
            ],
            "images": [],
        }
    )["fields"][0]


@pytest.mark.parametrize(
    "field", ["good_title", "good_description", "bad_title", "bad_description"]
)
@pytest.mark.parametrize(
    "value",
    [
        "231125-001 HP原装备件，好件。",
        "447331-001，HP 原装，功能状态以实物为准。",
        "正品备件",
        "全新备件",
        "九成新",
        "9.5成新",
        "检测通过",
        "检测合格",
        "已测试通过",
        "功能正常",
        "功能完全正常",
        "运行正常",
        "功能完好",
        "完好无损",
        "无故障",
        "Genuine HP part",
        "Brand-new part",
        "Tested working",
        "非原装",
        "不是正品",
        "未检测通过",
        "非全新，具体成色待核实。",
        "通过检测",
        "通过测试",
        "检测结果合格",
        "测试结果正常",
        "测试结果为合格",
        "HP原厂件",
        "原厂正品",
        "成色95新",
        "HP original part",
    ],
)
def test_verified_product_source_cannot_authorize_physical_item_promises(field, value):
    result = score_copy(field, value)
    assert result["confidence"] == 0.99
    assert result["eligible"] is False
    assert result["adjustments"] == ["包含未经实物核验的真伪、成色或检测承诺"]


@pytest.mark.parametrize(
    "value",
    [
        "好件，功能状态以实物为准。",
        "坏件，具体故障与配件情况待核实。",
        "DDR5新代际内存，功能状态以实物为准。",
        "是否原装待核实，成色以实物为准。",
        "原装待确认。",
        "不保证功能正常，需实物核实。",
        "功能正常与否待确认。",
    ],
)
def test_old_grade_copy_and_disclaimers_remain_candidates_only(value):
    result = score_copy("bad_description" if "坏件" in value else "good_description", value)
    assert result["eligible"] is False
    assert result["adjustments"] == ["商品文案只写型号与规格"]


@pytest.mark.parametrize(
    "value",
    [
        "DDR4-2666P-R，16GB ECC 内存。",
        "PCIe x4 接口，端口数待确认。",
        "原厂料号 231125-001，原厂编号仅用于型号识别。",
        "00WG691 IBM 机械硬盘 1.2TB SAS，细节详聊。",
    ],
)
def test_neutral_specs_still_apply(value):
    result = score_copy("good_description", value)
    assert result["eligible"] is True
    assert result["adjustments"] == []


def test_disclaimer_cannot_hide_later_physical_promise():
    assert score_copy("good_description", "不保证原装，功能正常。 ")["eligible"] is False


@pytest.mark.parametrize("field", ["brand", "manufacturer", "category_minor", "summary", "specs"])
def test_physical_item_guard_is_limited_to_sku_copy(field):
    # 本守卫只裁决库存实物的销售文案，不改普通型号资料的判定口径。
    value = {"型号标准": "原装接口规范"} if field == "specs" else "原装接口规范"
    assert score_copy(field, value)["eligible"] is True


def test_compiled_graph_rejects_observed_authenticity_copy_and_keeps_product_specs():
    class ObservedCopy(RecordedResearch):
        async def analyze(self, pn, evidence):
            return AnalysisResult(
                fields=[
                    FieldProposal(
                        field="good_description",
                        value=f"{pn}，HP原装备件，好件。",
                        confidence=0.99,
                        source_urls=[SOURCE],
                    ),
                    FieldProposal(
                        field="specs",
                        value={"接口": "PCIe x4"},
                        confidence=0.99,
                        source_urls=[SOURCE],
                    ),
                ]
            )

    result = asyncio.run(
        build_graph(ObservedCopy()).ainvoke({"pn": "231125-001", "threshold": 0.7})
    )
    assert [item["eligible"] for item in result["fields"]] == [False, True]
    assert result["fields"][1]["value"] == {"接口": "PCIe x4"}


@pytest.mark.parametrize("grade,opposite", [("good", "坏件"), ("bad", "好件")])
@pytest.mark.parametrize("field", ["title", "description"])
def test_opposite_grade_copy_requires_review(grade, opposite, field):
    proposal = score_copy(f"{grade}_{field}", f"DDR4 16GB {opposite}，状态以实物为准")
    assert not proposal["eligible"]
    assert proposal["adjustments"] == ["文案件况与目标 SKU 不符"]
