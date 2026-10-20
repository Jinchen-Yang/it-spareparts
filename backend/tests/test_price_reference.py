import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import price_reference
from app.services.price_reference import HttpPriceReferenceProvider, PriceReferenceUnavailable

SALES_AVERAGE_FIXTURE = Path(__file__).parent / "fixtures" / "price_reference_sales_average.json"
PURCHASE_AVERAGE_FIXTURE = Path(__file__).parent / "fixtures" / "price_reference_with_purchase.json"
# 原样复制自 it-spareparts backend/tests/fixtures/resale_price_reference_contract.json @ 32ab2a6f。
RESALE_CONTRACT_FIXTURE = (
    Path(__file__).parent / "fixtures" / "resale_price_reference_contract.json"
)


def sales_average_payload() -> dict:
    """跨库契约示例：与 it-spareparts 测试夹具逐字相同。"""
    return json.loads(SALES_AVERAGE_FIXTURE.read_text(encoding="utf-8"))


def purchase_average_payload() -> dict:
    """采购均价契约合成示例；采购样本数及日期与顶层销售口径不同。"""
    return json.loads(PURCHASE_AVERAGE_FIXTURE.read_text(encoding="utf-8"))


def test_purchase_average_requires_both_tax_bases_without_calculation():
    payload = purchase_average_payload()
    payload.pop("calculation")
    payload["prices"] = payload["prices"][2:3]
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)


def mutate_price(payload: dict, index: int = 0, **changes) -> None:
    payload["prices"][index].update(changes)


def mutate_calculation(payload: dict, **changes) -> None:
    payload["calculation"].update(changes)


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


def test_ambiguous_price_provider_does_not_read_or_expose_upstream_body():
    class ForbiddenStream(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            raise AssertionError("歧义错误不应读取上游私有错误详情")
            yield b""  # pragma: no cover

        async def aclose(self):
            self.closed = True

    stream = ForbiddenStream()
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: httpx.Response(409, stream=stream)),
    )
    with pytest.raises(price_reference.PriceReferenceAmbiguous) as failure:
        provider.get_prices("DEMO-PN")
    assert str(failure.value) == "该 PN 在主数据库中对应多个型号"
    assert stream.closed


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


def test_complete_sales_average_example_is_parsed_and_forwarded(login_client, test_app):
    payload = sales_average_payload()
    assert payload["calculation"]["window_days"] == 30
    assert payload["calculation"]["half_life_days"] == "7"
    assert payload["calculation"]["oldest_sale_date"] == "2026-10-12"

    def handler(request):
        assert request.method == "GET"
        assert request.url.params["pn"] == "DEMO-PN"
        assert request.headers["Authorization"] == "Bearer test-token"
        return response(data=payload)

    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/api/integrations/resale/parts/price-reference",
        "test-token",
        transport=httpx.MockTransport(handler),
    )
    result = provider.get_prices("DEMO-PN")
    # 跨库契约同构：字段名、类型、嵌套与示例逐项一致。
    assert result.model_dump(mode="json") == payload
    assert [price.tax_basis for price in result.prices] == ["inc_tax", "ex_tax"]
    assert result.calculation.method == "time_decay_qty_weighted"
    assert result.calculation.decay == "exponential_half_life"
    assert result.calculation.window_days == 30
    assert str(result.calculation.half_life_days) == "7"
    assert result.prices[0].oldest_sale_date.isoformat() == "2026-10-12"

    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text

    class Provider:
        def get_prices(self, pn):
            assert pn == "DEMO-PN"
            return result

    test_app.state.price_provider = Provider()
    forwarded = login_client("staff").get(f"/api/pn/{created.json()['id']}/price-ref")
    assert forwarded.status_code == 200, forwarded.text
    assert forwarded.json() == {**payload, "purchase_restricted": True}
    assert forwarded.headers["Cache-Control"] == "no-store, private"


def test_shared_resale_contract_parses_and_respects_purchase_permissions(
    login_client, test_app, users
):
    payload = json.loads(RESALE_CONTRACT_FIXTURE.read_bytes())
    parsed = price_reference.PriceReferenceResult.model_validate(payload)
    assert parsed.model_dump(mode="json") == payload
    assert [row.tax_basis for row in parsed.prices if row.kind == "purchase"] == [
        "inc_tax",
        "ex_tax",
    ]

    def handler(request):
        assert request.method == "GET"
        assert request.url.params["pn"] == payload["pn"]
        assert request.headers["Authorization"] == "Bearer test-token"
        return response(data=payload)

    test_app.state.price_provider = HttpPriceReferenceProvider(
        "https://reference.invalid/api/integrations/resale/parts/price-reference",
        "test-token",
        transport=httpx.MockTransport(handler),
    )
    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": payload["pn"]})
    assert created.status_code == 201, created.text
    endpoint = f"/api/pn/{created.json()['id']}/price-ref"
    staff = login_client("staff")

    restricted = staff.get(endpoint)
    assert restricted.status_code == 200, restricted.text
    assert restricted.json() == {
        **payload,
        "prices": [row for row in payload["prices"] if row["kind"] == "sale"],
        "purchase_restricted": True,
    }
    assert restricted.headers["Cache-Control"] == "no-store, private"

    granted = admin.patch(f"/api/users/{users['staff'].id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    for caller in (admin, staff):
        allowed = caller.get(endpoint)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json() == {**payload, "purchase_restricted": False}
        assert len([row for row in allowed.json()["prices"] if row["kind"] == "purchase"]) == 2
        assert allowed.headers["Cache-Control"] == "no-store, private"


def test_purchase_averages_are_filtered_by_current_user_grant(login_client, test_app, users):
    payload = purchase_average_payload()
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: response(data=payload)),
    )
    upstream = provider.get_prices("DEMO-PN")
    assert upstream.model_dump(mode="json") == payload

    class Provider:
        def get_prices(self, pn):
            assert pn == "DEMO-PN"
            return upstream

    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text
    test_app.state.price_provider = Provider()
    staff = login_client("staff")
    endpoint = f"/api/pn/{created.json()['id']}/price-ref"

    def assert_restricted():
        result = staff.get(endpoint)
        assert result.status_code == 200, result.text
        assert result.json() == {**sales_average_payload(), "purchase_restricted": True}
        assert result.headers["Cache-Control"] == "no-store, private"
        for secret in ("88.00", "78.38", "2026-10-17", "2026-10-10", "itsp采购均价"):
            assert secret not in result.text

    assert_restricted()
    admin_view = admin.get(endpoint)
    assert admin_view.status_code == 200, admin_view.text
    assert admin_view.json() == {**payload, "purchase_restricted": False}
    assert admin_view.headers["Cache-Control"] == "no-store, private"
    granted = admin.patch(f"/api/users/{users['staff'].id}", json={"can_view_purchase": True})
    assert granted.status_code == 200, granted.text
    authorized_view = staff.get(endpoint)
    assert authorized_view.status_code == 200, authorized_view.text
    assert authorized_view.json() == {**payload, "purchase_restricted": False}
    assert authorized_view.headers["Cache-Control"] == "no-store, private"
    revoked = admin.patch(f"/api/users/{users['staff'].id}", json={"can_view_purchase": False})
    assert revoked.status_code == 200, revoked.text
    assert_restricted()
    assert upstream.model_dump(mode="json") == payload


@pytest.mark.parametrize("kind", ["sale", "purchase"])
def test_legacy_response_without_sales_average_fields_is_still_accepted(kind):
    payload = {
        "pn": "OLD-PN",
        "reference_only": True,
        "prices": [
            {
                "kind": kind,
                "amount": "12.30",
                "currency": "CNY",
                "occurred_at": "2026-01-01T00:00:00+08:00",
                "source": "旧逐笔来源",
            }
        ],
    }
    result = price_reference.PriceReferenceResult.model_validate(payload)
    assert result.calculation is None
    assert result.prices[0].tax_basis is None
    assert result.prices[0].sample_count is None
    assert result.model_dump(mode="json", exclude_none=True) == payload


@pytest.mark.parametrize("calculation_mode", ["sales", "empty_sales", "absent"])
def test_purchase_average_sample_metadata_is_independent_of_sales_calculation(calculation_mode):
    payload = purchase_average_payload()
    if calculation_mode == "empty_sales":
        payload["prices"] = payload["prices"][2:]
        mutate_calculation(
            payload,
            sample_count=0,
            order_count=0,
            latest_sale_date=None,
            oldest_sale_date=None,
        )
    elif calculation_mode == "absent":
        payload.pop("calculation")
    purchases = [price for price in payload["prices"] if price["kind"] == "purchase"]
    for price in purchases:
        # 顶层 calculation 只有销售语义；不能据此否决内部一致的采购样本。
        price.update(window={"start": "2026-10-01", "end": "2026-10-18"}, currency="USD")
    purchases[0]["nominal_sample_count"] = 0
    purchases[0]["amount"] = "0"
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: response(data=payload)),
    )
    result = provider.get_prices("DEMO-PN")
    assert result.model_dump(mode="json", exclude_none=calculation_mode == "absent") == payload


@pytest.mark.parametrize("explicit_nulls", [False, True])
def test_legacy_purchase_rows_remain_valid_alongside_sales_calculation(explicit_nulls):
    payload = purchase_average_payload()
    for price in payload["prices"][2:]:
        for field in (
            "tax_basis",
            "sample_count",
            "order_count",
            "window",
            "latest_sale_date",
            "oldest_sale_date",
            "nominal_sample_count",
        ):
            if explicit_nulls:
                price[field] = None
            else:
                price.pop(field)
    result = price_reference.PriceReferenceResult.model_validate(payload)
    assert len(result.prices) == 4
    assert all(price.tax_basis is None for price in result.prices[2:])


@pytest.mark.parametrize("calculation_mode", ["sales", "empty_sales", "absent"])
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "null"])
@pytest.mark.parametrize(
    "field",
    [
        "tax_basis",
        "sample_count",
        "order_count",
        "window",
        "latest_sale_date",
        "oldest_sale_date",
        "nominal_sample_count",
    ],
)
def test_purchase_average_requires_every_metadata_field(field, missing, calculation_mode):
    payload = purchase_average_payload()
    if missing:
        payload["prices"][2].pop(field)
    else:
        payload["prices"][2][field] = None
    if calculation_mode == "empty_sales":
        payload["prices"] = payload["prices"][2:]
        mutate_calculation(
            payload,
            sample_count=0,
            order_count=0,
            latest_sale_date=None,
            oldest_sale_date=None,
        )
    elif calculation_mode == "absent":
        payload.pop("calculation")
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)


@pytest.mark.parametrize(
    "field",
    [
        "tax_basis",
        "sample_count",
        "order_count",
        "window",
        "latest_sale_date",
        "oldest_sale_date",
        "nominal_sample_count",
    ],
)
def test_any_purchase_average_field_requires_complete_pair(field):
    payload = purchase_average_payload()
    payload.pop("calculation")
    purchase = payload["prices"][2]
    metadata = {
        "tax_basis",
        "sample_count",
        "order_count",
        "window",
        "latest_sale_date",
        "oldest_sale_date",
        "nominal_sample_count",
    }
    payload["prices"] = [
        {key: value for key, value in purchase.items() if key not in metadata or key == field}
    ]
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)


@pytest.mark.parametrize(
    "changes",
    [
        {"tax_basis": "inc_tax"},
        {"sample_count": 4},
        {"order_count": 1},
        {"window": {"start": "2026-09-21", "end": "2026-10-19"}},
        {"latest_sale_date": "2026-10-18"},
        {"oldest_sale_date": "2026-10-11"},
        {"currency": "USD"},
        {"sample_count": 0, "order_count": 0, "nominal_sample_count": 0},
        {"order_count": 0},
        {"order_count": 4},
        {"nominal_sample_count": 4},
        {"sample_count": "3"},
        {"sample_count": True},
        {"latest_sale_date": "2026-10-20"},
        {"oldest_sale_date": "2026-09-19"},
        {"oldest_sale_date": "2026-10-18"},
        {"window": {"start": "2026-10-20", "end": "2026-10-19"}},
        {"unexpected_purchase_field": True},
    ],
)
def test_purchase_average_rejects_inconsistent_metadata(changes):
    payload = purchase_average_payload()
    payload["prices"][3].update(changes)
    provider = HttpPriceReferenceProvider(
        "https://reference.invalid/price",
        "test-token",
        transport=httpx.MockTransport(lambda _: response(data=payload)),
    )
    with pytest.raises(PriceReferenceUnavailable):
        provider.get_prices("DEMO-PN")


def test_purchase_average_rejects_extra_purchase_rows():
    payload = purchase_average_payload()
    payload["prices"].append(payload["prices"][2].copy())
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)


@pytest.mark.parametrize("sample_count,order_count", [(0, 0), (3, 0)])
def test_purchase_average_requires_nonempty_samples_and_orders(sample_count, order_count):
    payload = purchase_average_payload()
    for price in payload["prices"][2:]:
        price.update(sample_count=sample_count, order_count=order_count, nominal_sample_count=0)
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)


def test_empty_sales_average_keeps_calculation(login_client, test_app):
    payload = sales_average_payload()
    payload["prices"] = []
    mutate_calculation(
        payload,
        sample_count=0,
        order_count=0,
        latest_sale_date=None,
        oldest_sale_date=None,
    )
    result = price_reference.PriceReferenceResult.model_validate(payload)
    assert result.model_dump(mode="json") == payload

    admin = login_client("admin")
    created = admin.post("/api/pn", json={"pn_display": "DEMO-PN"})
    assert created.status_code == 201, created.text

    class Provider:
        def get_prices(self, pn):
            return result

    test_app.state.price_provider = Provider()
    forwarded = admin.get(f"/api/pn/{created.json()['id']}/price-ref")
    assert forwarded.status_code == 200, forwarded.text


def test_line_weighted_method_is_accepted():
    payload = sales_average_payload()
    mutate_calculation(payload, method="time_decay_line_weighted")
    result = price_reference.PriceReferenceResult.model_validate(payload)
    assert result.calculation.method == "time_decay_line_weighted"


def test_six_percent_fallback_tax_rate_is_accepted():
    payload = sales_average_payload()
    mutate_calculation(payload, fallback_tax_rate="0.06")
    result = price_reference.PriceReferenceResult.model_validate(payload)
    assert str(result.calculation.fallback_tax_rate) == "0.06"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: mutate_price(payload, sample_count=-1),
        lambda payload: mutate_price(payload, sample_count=2.0),
        lambda payload: mutate_price(payload, sample_count="2"),
        lambda payload: mutate_price(payload, sample_count=True),
        lambda payload: mutate_price(payload, order_count=3),
        lambda payload: mutate_price(payload, nominal_sample_count=3),
        lambda payload: mutate_price(payload, tax_basis="unknown"),
        lambda payload: mutate_price(payload, window={"start": "2026-10-19", "end": "2026-09-20"}),
        lambda payload: mutate_price(
            payload,
            window={"start": "2026-09-20", "end": "2026-10-19", "unexpected": 1},
        ),
        lambda payload: mutate_price(payload, latest_sale_date="2026-09-19"),
        lambda payload: mutate_price(payload, latest_sale_date="2026-10-20"),
        lambda payload: mutate_price(payload, latest_sale_date="2026-13-01"),
        lambda payload: mutate_price(payload, oldest_sale_date="2026-10-20"),
        lambda payload: mutate_price(payload, unexpected="拒绝新增字段"),
        lambda payload: payload["prices"][1].__setitem__("tax_basis", "inc_tax"),
        lambda payload: payload["prices"][0].pop("tax_basis"),
        lambda payload: payload["prices"][0].pop("oldest_sale_date"),
        lambda payload: payload["prices"].pop(),
        lambda payload: payload.__setitem__("prices", []),
        lambda payload: mutate_calculation(payload, method="qty_weighted"),
        lambda payload: mutate_calculation(payload, decay="linear"),
        lambda payload: mutate_calculation(payload, window_days=0),
        lambda payload: mutate_calculation(payload, window_days=30.0),
        lambda payload: mutate_calculation(payload, window_days=367),
        lambda payload: mutate_calculation(payload, half_life_days=0),
        lambda payload: mutate_calculation(payload, half_life_days="-1"),
        lambda payload: mutate_calculation(payload, half_life_days="3651"),
        lambda payload: mutate_calculation(payload, fallback_tax_rate=1),
        lambda payload: mutate_calculation(payload, fallback_tax_rate="-0.1"),
        lambda payload: mutate_calculation(payload, order_statuses=[]),
        lambda payload: mutate_calculation(payload, sample_count=1),
        lambda payload: mutate_calculation(payload, order_count=3),
        lambda payload: mutate_calculation(payload, latest_sale_date=None),
        lambda payload: mutate_calculation(payload, oldest_sale_date=None),
        lambda payload: mutate_calculation(payload, oldest_sale_date="2026-10-20"),
        lambda payload: mutate_calculation(payload, unexpected="拒绝新增字段"),
        lambda payload: payload["calculation"].pop("window_days"),
        lambda payload: payload["calculation"].pop("decay"),
    ],
)
def test_sales_average_schema_rejects_invalid_or_inconsistent_metadata(mutate):
    payload = sales_average_payload()
    mutate(payload)
    with pytest.raises(ValidationError):
        price_reference.PriceReferenceResult.model_validate(payload)
