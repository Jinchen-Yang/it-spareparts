import asyncio
import json
import time

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import price_reference
from app.services.price_reference import HttpPriceReferenceProvider, PriceReferenceUnavailable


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
