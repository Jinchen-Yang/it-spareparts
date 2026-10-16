import asyncio
import json
import time

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import price_reference
from app.services.price_reference import HttpPriceReferenceProvider, PriceReferenceUnavailable


def test_price_ref_filters_whole_purchase_records_for_staff_and_preserves_sales(
    login_client, test_app, client
):
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text
    pn_id = created.json()["id"]
    assert client.get(f"/api/pn/{pn_id}/price-ref").status_code == 401
    upstream = price_reference.PriceReferenceResult.model_validate(
        {
            "pn": "DEMO-PN",
            "prices": [
                {
                    "kind": "purchase",
                    "amount": "98765.4321",
                    "currency": "USD",
                    "occurred_at": "2025-01-02T03:04:05Z",
                    "source": "采购私有来源",
                },
                {
                    "kind": "sale",
                    "amount": "123.50",
                    "currency": "CNY",
                    "occurred_at": "2026-10-11T00:00:00Z",
                    "source": "销售历史",
                },
                {
                    "kind": "sale",
                    "amount": "0",
                    "currency": "CNY",
                    "occurred_at": "2026-10-12T00:00:00Z",
                    "source": "零价销售历史",
                },
            ],
        }
    )

    class Provider:
        def get_prices(self, pn):
            assert pn == "DEMO-PN"
            return upstream

    test_app.state.price_provider = Provider()
    expected = upstream.model_dump(mode="json")
    staff = login_client("staff")
    response = staff.get(f"/api/pn/{pn_id}/price-ref")
    assert response.status_code == 200, response.text
    assert response.json() == {
        **expected,
        "prices": expected["prices"][1:],
        "purchase_restricted": True,
    }
    for secret in ("98765.4321", "USD", "2025-01-02", "采购私有来源"):
        assert secret not in response.text
    admin_response = admin.get(f"/api/pn/{pn_id}/price-ref")
    assert admin_response.status_code == 200, admin_response.text
    assert admin_response.json() == {**expected, "purchase_restricted": False}
    assert upstream.model_dump(mode="json") == expected
    for caller in (admin, staff):
        missing = caller.get("/api/pn/00000000-0000-0000-0000-000000000000/price-ref")
        assert missing.status_code == 404
    test_app.state.price_provider = price_reference.UnconfiguredPriceReferenceProvider()
    for caller in (admin, staff):
        unavailable = caller.get(f"/api/pn/{pn_id}/price-ref")
        assert unavailable.status_code == 503
        assert "暂不可用" in unavailable.json()["detail"]


@pytest.mark.parametrize("kind", [None, "purchase", "sale"])
def test_price_ref_access_marker_is_independent_of_available_records(kind, login_client, test_app):
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text
    prices = (
        [
            dict(
                kind=kind,
                amount="10.00",
                currency="CNY",
                occurred_at="2026-10-11T00:00:00Z",
                source="只读历史",
            )
        ]
        if kind
        else []
    )
    upstream = price_reference.PriceReferenceResult.model_validate(
        {"pn": "DEMO-PN", "prices": prices}
    )

    class Provider:
        def get_prices(self, pn):
            assert pn == "DEMO-PN"
            return upstream

    test_app.state.price_provider = Provider()
    expected = upstream.model_dump(mode="json")
    for caller, restricted in ((login_client("staff"), True), (admin, False)):
        response = caller.get(f"/api/pn/{created.json()['id']}/price-ref")
        assert response.status_code == 200, response.text
        assert response.json() == {
            **expected,
            "prices": [] if restricted and kind == "purchase" else expected["prices"],
            "purchase_restricted": restricted,
        }


def test_price_ref_responses_forbid_caching_on_all_paths(login_client, test_app):
    # 采购价按人过滤且授权随请求即时变化（含从可见变为不可见），
    # 200（含采购价被隐藏的情况）、404、503 都必须带 no-store, private。
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text
    pn_id = created.json()["id"]
    upstream = price_reference.PriceReferenceResult.model_validate(
        {
            "pn": "DEMO-PN",
            "prices": [
                dict(
                    kind="purchase",
                    amount="98765.4321",
                    currency="USD",
                    occurred_at="2025-01-02T03:04:05Z",
                    source="采购私有来源",
                )
            ],
        }
    )

    class Provider:
        def get_prices(self, pn):
            assert pn == "DEMO-PN"
            return upstream

    test_app.state.price_provider = Provider()
    for caller, restricted in ((admin, False), (login_client("staff"), True)):
        ok = caller.get(f"/api/pn/{pn_id}/price-ref")
        assert ok.status_code == 200, ok.text
        assert ok.json()["purchase_restricted"] is restricted
        assert ok.headers["Cache-Control"] == "no-store, private"
    missing = admin.get("/api/pn/00000000-0000-0000-0000-000000000000/price-ref")
    assert missing.status_code == 404
    assert missing.headers["Cache-Control"] == "no-store, private"
    test_app.state.price_provider = price_reference.UnconfiguredPriceReferenceProvider()
    unavailable = admin.get(f"/api/pn/{pn_id}/price-ref")
    assert unavailable.status_code == 503
    assert unavailable.headers["Cache-Control"] == "no-store, private"


def response(status=200, *, data=None, body=b"", headers=None):
    if data is not None:
        body = json.dumps(data).encode()
    return httpx.Response(status, stream=httpx.ByteStream(body), headers=headers)


def test_price_provider_only_get_and_reference_only():
    def handler(request):
        assert request.method == "GET"
        assert request.url.params["pn"] == "DEMO-PN"
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.headers["Accept-Encoding"] == "identity"
        return response(
            data={
                "pn": "DEMO-PN",
                "prices": [
                    dict(
                        kind="sale",
                        amount="123.50",
                        currency="CNY",
                        occurred_at="2026-10-11T00:00:00Z",
                        source="只读历史",
                    )
                ],
            }
        )

    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price", "test-token", transport=httpx.MockTransport(handler)
    )
    result = provider.get_prices("DEMO-PN")
    assert str(result.prices[0].amount) == "123.50"
    assert result.reference_only is True


@pytest.mark.parametrize(
    "upstream",
    [
        response(302, headers={"Location": "https://elsewhere.invalid"}),
        response(401, body=b"secret-token"),
        response(data={"pn": "WRONG", "prices": []}),
        response(body=b"X" * (256 * 1024 + 1)),
        response(data={"pn": "DEMO-PN", "prices": [], "reference_only": False}),
        response(data={"pn": "DEMO-PN", "prices": [], "purchase_restricted": False}),
        response(data={"pn": "DEMO-PN", "prices": [], "unexpected": "拒绝新增字段"}),
        response(
            data={
                "pn": "DEMO-PN",
                "prices": [
                    dict(
                        kind="sale",
                        amount="1",
                        occurred_at="2026-10-11T00:00:00Z",
                        source="历史",
                        purchase_restricted=False,
                    )
                ],
            }
        ),
        response(body=b"X", headers={"Content-Length": "-1"}),
        response(body=b"X", headers={"Content-Length": "not-an-integer"}),
        response(body=b"X", headers={"Content-Length": str(256 * 1024 + 1)}),
    ],
)
def test_price_provider_rejects_redirects_invalid_payloads_and_leaking_upstream(upstream):
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: upstream),
    )
    with pytest.raises(PriceReferenceUnavailable) as failure:
        provider.get_prices("DEMO-PN")
    assert "secret" not in str(failure.value) and "test-token" not in str(failure.value)


@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate", "gzip, identity"])
def test_compressed_response_rejected_before_stream_is_read(encoding):
    class ForbiddenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise AssertionError("压缩响应不应读取或解压任何字节")
            yield b""  # pragma: no cover

    upstream = httpx.Response(200, headers={"Content-Encoding": encoding}, stream=ForbiddenStream())
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: upstream),
    )
    with pytest.raises(PriceReferenceUnavailable):
        provider.get_prices("DEMO-PN")


def test_complete_response_deadline_stops_slow_trickle_and_closes_stream(monkeypatch):
    monkeypatch.setattr(price_reference, "_REQUEST_TIMEOUT", 0.04)

    class TrickleStream(httpx.AsyncByteStream):
        closed = False
        chunks = 0

        async def __aiter__(self):
            for _ in range(1000):
                await asyncio.sleep(0.01)  # 每块低于读超时，但总时间仍应终止。
                self.chunks += 1
                yield b" "

        async def aclose(self):
            self.closed = True

    stream = TrickleStream()
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream)),
    )
    started = time.monotonic()
    with pytest.raises(PriceReferenceUnavailable):
        provider.get_prices("DEMO-PN")
    assert time.monotonic() - started < 0.5
    assert 0 < stream.chunks < 10
    assert stream.closed


@pytest.mark.parametrize(
    "url",
    [
        "http://reference.invalid/price",
        "https://user:secret@reference.invalid/price",
        "https://user@reference.invalid/price",
        "https://reference.invalid/price?token=secret",
        "https://reference.invalid/price#secret",
        "https://reference.invalid/price?",
        "https://reference.invalid/price#",
    ],
)
def test_url_config_requires_https_and_no_credentials_query_or_fragment(url):
    with pytest.raises(ValidationError) as failure:
        Settings(price_reference_url=url)
    assert url not in str(failure.value)
    assert "secret@" not in str(failure.value)
    with pytest.raises(PriceReferenceUnavailable) as failure:
        HttpPriceReferenceProvider(url, "test-token")
    assert "secret" not in str(failure.value)


def test_reference_url_empty_is_explicitly_unconfigured_and_https_path_is_kept():
    assert Settings(price_reference_url="").price_reference_url is None
    assert (
        str(
            Settings(
                price_reference_url="https://reference.invalid/api/history"
            ).price_reference_url
        )
        == "https://reference.invalid/api/history"
    )
