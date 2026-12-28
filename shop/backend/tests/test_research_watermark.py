"""云端处理图的短时 URL 供视觉检查，应用不接收照片字节。"""

import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from app.agents.contracts import ResearchError
from app.agents.images import (
    HTTPWatermarkInspector,
    WatermarkRegion,
    WatermarkResult,
    can_auto_publish,
    safe_cleanup_regions,
)
from app.config import Settings

URL = "https://private-bucket.example/vision/hash.jpg?signature=temporary-secret"


@pytest.mark.parametrize("observed_pn", ["PN-1", None])
@pytest.mark.parametrize("provider", ["glm", "qwen", "deepseek"])
def test_watermark_inspector_sends_url_without_base64_and_provider_specific_json(
    provider, observed_pn
):
    def handler(request):
        body = json.loads(request.content)
        parts = body["messages"][0]["content"]
        assert parts[1] == {"type": "image_url", "image_url": {"url": URL}}
        assert "data:image" not in request.content.decode()
        if provider == "glm":
            assert "response_format" not in body and body["thinking"] == {"type": "disabled"}
        else:
            assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(
                                        {
                                            "has_foreign_watermark": False,
                                            "confidence": 0.95,
                                            "matches_product": True,
                                            "match_confidence": 0.95,
                                            "quality_ok": True,
                                            "quality_confidence": 0.95,
                                            "observed_pn": observed_pn,
                                            "identity_conflict": False,
                                        }
                                    ),
                                },
                            }
                        ],
                        "usage": {"total_tokens": 12},
                    }
                ).encode()
            ),
        )

    settings = Settings(
        vision_model_provider=provider, vision_model_name="vision", vision_model_api_key="key"
    )
    result = asyncio.run(
        HTTPWatermarkInspector(settings, transport=httpx.MockTransport(handler)).inspect(
            URL, pn="PN-1", reference={"brand": "品牌"}
        )
    )
    assert result.has_foreign_watermark is False and result.confidence == 0.95
    assert result.matches_product is True and result.match_confidence == 0.95
    assert result.tokens == 12 and URL not in repr(result)
    assert result.observed_pn == observed_pn
    assert can_auto_publish({"eligible": True, "confidence": 0.95}, result, 0.7, pn="PN-1") is (
        observed_pn is not None
    )


@pytest.mark.parametrize(
    "content",
    [
        '{"has_foreign_watermark":"false","confidence":0.9}',
        '{"has_foreign_watermark":false,"confidence":NaN}',
        '{"has_foreign_watermark":false,"confidence":1.5}',
        '{"has_foreign_watermark":false,"confidence":0.95,"delete_image":true}',
    ],
)
def test_invalid_visual_result_cannot_be_treated_as_clean(content):
    def handler(request):
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": content},
                            }
                        ]
                    }
                ).encode()
            ),
        )

    settings = Settings(
        vision_model_provider="qwen", vision_model_name="vision", vision_model_api_key="key"
    )
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPWatermarkInspector(settings, transport=httpx.MockTransport(handler)).inspect(
                URL, pn="PN-1", reference={"brand": "品牌"}
            )
        )


@pytest.mark.parametrize(
    "visual,expected",
    [
        (
            WatermarkResult(
                False,
                0.9,
                matches_product=True,
                match_confidence=0.9,
                quality_ok=True,
                quality_confidence=0.9,
                observed_pn="PN-1",
                identity_conflict=False,
            ),
            True,
        ),
        (
            WatermarkResult(
                False,
                0.7,
                matches_product=True,
                match_confidence=0.9,
                quality_ok=True,
                quality_confidence=0.9,
                observed_pn="PN-1",
                identity_conflict=False,
            ),
            False,
        ),
        (WatermarkResult(False, 0.9, matches_product=True, match_confidence=0.7), False),
        (
            WatermarkResult(
                True,
                0.9,
                matches_product=True,
                match_confidence=0.9,
                quality_ok=True,
                quality_confidence=0.9,
                observed_pn="PN-1",
                identity_conflict=False,
            ),
            False,
        ),
        (WatermarkResult(False, 0.9, matches_product=False, match_confidence=0.9), False),
        (WatermarkResult(False, 0.9, matches_product=None, match_confidence=0.9), False),
        (
            WatermarkResult(
                None,
                0.9,
                matches_product=True,
                match_confidence=0.9,
                quality_ok=True,
                quality_confidence=0.9,
                observed_pn="PN-1",
                identity_conflict=False,
            ),
            False,
        ),
    ],
)
def test_gallery_requires_product_match_and_clean_watermark_above_threshold(visual, expected):
    assert (
        can_auto_publish({"eligible": True, "confidence": 0.95}, visual, 0.7, pn="PN-1") is expected
    )
    assert can_auto_publish({"eligible": False}, visual, 0.7, pn="PN-1") is False
    assert (
        can_auto_publish(
            {"eligible": True, "confidence": 0.95, "has_foreign_watermark": True},
            visual,
            0.7,
            pn="PN-1",
        )
        is False
    )


def test_cleanup_only_small_edge_overlays_and_never_product_labels():
    def region(x=0.01, y=0.01, width=0.1, height=0.1, kind="overlay_watermark"):
        return WatermarkRegion(x=x, y=y, width=width, height=height, kind=kind)

    def result(*regions):
        return WatermarkResult(
            True,
            0.9,
            matches_product=True,
            match_confidence=0.9,
            quality_ok=True,
            quality_confidence=0.9,
            observed_pn="PN-1",
            identity_conflict=False,
            regions=regions,
        )

    assert len(safe_cleanup_regions(result(region()), 0.7, pn="PN-1")) == 1
    assert safe_cleanup_regions(result(region(kind="product_label")), 0.7, pn="PN-1") == []
    assert (
        safe_cleanup_regions(result(region(), region(kind="product_label")), 0.7, pn="PN-1") == []
    )
    assert safe_cleanup_regions(result(region(x=0.4, y=0.4)), 0.7, pn="PN-1") == []
    assert safe_cleanup_regions(result(region(width=0.3, height=0.2)), 0.7, pn="PN-1") == []
    assert safe_cleanup_regions(
        result(region(), region(x=0.7, y=0.7, kind="product_label")), 0.7, pn="PN-1"
    )


@pytest.mark.parametrize("field", ["confidence", "match_confidence", "quality_confidence"])
@pytest.mark.parametrize("invalid", [True, False, "0.99"])
def test_visual_confidence_rejects_boolean_and_string(field, invalid):
    content = dict(
        has_foreign_watermark=False,
        confidence=0.95,
        matches_product=True,
        match_confidence=0.95,
        quality_ok=True,
        quality_confidence=0.95,
        observed_pn="PN-1",
        identity_conflict=False,
    )
    content[field] = invalid
    test_invalid_visual_result_cannot_be_treated_as_clean(json.dumps(content))


@pytest.mark.parametrize(
    "observed_pn",
    [
        None,
        "",
        " ",
        "DEMO512A",
        "DEMO512A-ACAT.2",
        "XX-DEMO512A-ACAT",
        "DEMO516A-ACAT",
        "DEMO512A-ACAT and DEMO516A-ACAT",
    ],
)
def test_high_scores_cannot_override_unreadable_partial_or_other_pn(observed_pn):
    visual = WatermarkResult(
        False,
        0.99,
        matches_product=True,
        match_confidence=0.99,
        quality_ok=True,
        quality_confidence=0.99,
        observed_pn=observed_pn,
        identity_conflict=False,
    )
    assert not can_auto_publish(
        {"eligible": True, "confidence": 0.95}, visual, 0.7, pn="DEMO512A-ACAT"
    )


def test_readable_full_pn_still_requires_no_visible_structure_conflict():
    visual = WatermarkResult(
        False,
        0.99,
        matches_product=True,
        match_confidence=0.99,
        quality_ok=True,
        quality_confidence=0.99,
        observed_pn=" demo512a-acat ",
        identity_conflict=False,
    )
    assert can_auto_publish({"eligible": True, "confidence": 0.95}, visual, 0.7, pn="DEMO512A-ACAT")
    for conflict in (True, None):
        assert not can_auto_publish(
            {"eligible": True, "confidence": 0.95},
            replace(visual, identity_conflict=conflict),
            0.7,
            pn="DEMO512A-ACAT",
        )


def test_unknown_original_identity_never_gets_cleanup_that_could_invent_a_label():
    visual = WatermarkResult(
        True,
        0.99,
        matches_product=True,
        match_confidence=0.99,
        quality_ok=True,
        quality_confidence=0.99,
        observed_pn=None,
        identity_conflict=False,
        regions=(WatermarkRegion(x=0.01, y=0.01, width=0.1, height=0.1, kind="overlay_watermark"),),
    )
    assert safe_cleanup_regions(visual, 0.7, pn="PN-1") == []


@pytest.mark.parametrize(
    "candidate",
    [
        {"eligible": True},
        *[
            {"eligible": True, "confidence": value}
            for value in (
                None,
                False,
                True,
                "0.95",
                float("nan"),
                float("inf"),
                1.1,
                0.7,
            )
        ],
    ],
)
def test_missing_invalid_or_threshold_only_candidate_confidence_never_publishes(candidate):
    visual = WatermarkResult(
        False,
        0.99,
        matches_product=True,
        match_confidence=0.99,
        quality_ok=True,
        quality_confidence=0.99,
        observed_pn="PN-1",
        identity_conflict=False,
    )
    assert can_auto_publish(candidate, visual, 0.7, pn="PN-1") is False
