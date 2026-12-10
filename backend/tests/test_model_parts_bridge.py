import hashlib
from datetime import datetime

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import event

from app.catalog_import_models import CatalogPartLink
from app.models import PN, SKU, now_utc

STOCK_PATH = "/api/integrations/model-parts/v1/stock"
CATALOG_PATH = "/api/model-parts/catalog"
CATALOG_TOKEN = "synthetic-model-parts-catalog-read-key"
STOCK_TOKEN = "synthetic-model-parts-stock-read-secret"


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def raw_catalog():
    return {
        "version": 1,
        "revision": 2,
        "models": [
            {"id": "m1", "brand": "LAB", "name": "Lab A", "aliases": []},
            {"id": "m2", "brand": "LAB", "name": "Lab B", "aliases": []},
        ],
        "parts": [
            {
                "id": i,
                "pn": "LAB-" + i,
                "name": "合成备件",
                "aliases": [],
                "category": "板卡",
                "specs": [],
                "good": None,
                "bad": None,
            }
            for i in ("10", "11", "12", "13", "14", "15")
        ],
        "members": [
            {
                "modelId": m,
                "partId": "10",
                "membershipVersion": digest("membership-" + m),
                "position": "后部",
                "condition": "",
                "source": "合成记录",
                "rawPns": ["LAB-10"],
            }
            for m in ("m1", "m2")
        ],
        "pending": [],
    }


def configure(app):
    settings = app.state.settings
    settings.model_parts_itsp_catalog_url = (
        "https://itsp.example.test/api/integrations/model-parts/v1/catalog"
    )
    settings.model_parts_itsp_catalog_token = SecretStr(CATALOG_TOKEN)
    settings.model_parts_stock_token_sha256 = SecretStr(digest(STOCK_TOKEN))
    settings.model_parts_itsp_web_origin = "https://itsp.example.test"
    return settings


def evidence_catalog():
    result = raw_catalog()
    result["version"] = 2
    evidence = [
        {
            "rawPns": ["LAB-10"],
            "position": "前槽",
            "condition": "单路",
            "source": "手册 A",
            "status": "confirmed",
        },
        {
            "rawPns": ["LAB-X"],
            "position": "后槽",
            "condition": "双路",
            "source": "手册 B",
            "status": "confirmed",
        },
        {
            "rawPns": ["LAB-10"],
            "position": "旧表甲 / 乙",
            "condition": "",
            "source": "旧表",
            "status": "needs_review",
        },
    ]
    first = result["members"][0]
    result["members"] = [
        {
            "modelId": first["modelId"],
            "partId": first["partId"],
            "membershipVersion": first["membershipVersion"],
            "evidence": evidence,
        }
    ]
    return result


def test_native_v2_catalog_preserves_groups_and_reads_one_stock(
    login_client,
    test_app,
    postgres_database,
    users,
    monkeypatch,
):
    import app.api.model_parts as api
    from app.services.model_parts import fetch_master_catalog

    staff = login_client("staff")
    configure(test_app)
    insert_parts(postgres_database, users["staff"])
    routes = []

    def master(request):
        routes.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer " + CATALOG_TOKEN
        return httpx.Response(
            200, json=evidence_catalog() if "/v2/" in request.url.path else raw_catalog()
        )

    monkeypatch.setattr(
        api,
        "fetch_master_catalog",
        lambda settings, **kw: fetch_master_catalog(
            settings,
            transport=httpx.MockTransport(master),
            **kw,
        ),
    )
    view = staff.get(CATALOG_PATH, params={"v": 2})
    assert view.status_code == 200, view.text
    catalog = view.json()["catalog"]
    assert catalog["version"] == 2
    assert catalog["members"] == evidence_catalog()["members"]
    assert [(p["good"], p["bad"]) for p in catalog["parts"] if p["id"] == "10"] == [(4, 1)]
    assert staff.get(CATALOG_PATH).json()["catalog"]["version"] == 1
    assert routes == [
        "/api/integrations/model-parts/v2/catalog",
        "/api/integrations/model-parts/v1/catalog",
    ]
    assert staff.get(CATALOG_PATH, params={"v": 4}).status_code == 422


@pytest.mark.parametrize(
    "bad", ["flat", "empty", "unknown_status", "private_field", "repeated_member"]
)
def test_v2_rejects_mismatched_or_invalid_evidence(bad):
    from app.config import Settings
    from app.services.model_parts import CatalogUnavailable, fetch_master_catalog

    payload = evidence_catalog()
    member = payload["members"][0]
    if bad == "flat":
        payload = raw_catalog()
    elif bad == "empty":
        member["evidence"] = []
    elif bad == "unknown_status":
        member["evidence"][0]["status"] = "unverified"
    elif bad == "private_field":
        member["evidence"][0]["internalActor"] = "synthetic"
    else:
        payload["members"].append(member)
    settings = Settings(
        model_parts_itsp_catalog_url="https://gateway.example.test/site/model-parts/v2/catalog",
        model_parts_itsp_catalog_token=CATALOG_TOKEN,
    )

    def master(request):
        assert request.url.path == "/site/model-parts/v2/catalog"
        return httpx.Response(200, json=payload)

    with pytest.raises(CatalogUnavailable):
        fetch_master_catalog(settings, version=2, transport=httpx.MockTransport(master))


def insert_parts(database, user):
    with database.sessions.begin() as session:
        for part_id, grades, active, status in (
            (10, {"good": 4, "bad": 1}, True, "active"),
            (11, {"good": 0, "bad": 0}, True, "active"),
            (12, {"good": 7}, True, "active"),
            (13, {"good": 8}, True, "merged"),
            (14, {"good": 9}, False, "active"),
        ):
            name = f"LAB-{part_id}"
            pn = PN(pn_display=name, pn_norm=name, created_by=user.id, catalog_active=active)
            session.add(pn)
            session.flush()
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=part_id,
                    pn_id=pn.id,
                    pn_std=name,
                    status=status,
                    upstream_updated_at=now_utc(),
                    last_seen_at=now_utc(),
                )
            )
            session.add_all(SKU(pn_id=pn.id, grade=g, qty_on_hand=q) for g, q in grades.items())


def test_stock_batch_is_scoped_single_query_and_distinguishes_unknown(
    client,
    test_app,
    postgres_database,
    users,
):
    configure(test_app)
    insert_parts(postgres_database, users["staff"])
    sql = []

    def collect(_conn, _cursor, statement, _params, _context, _many):
        if "catalog_part_link" in statement.lower():
            sql.append(statement)

    event.listen(postgres_database.engine, "before_cursor_execute", collect)
    try:
        response = client.post(
            STOCK_PATH,
            json={"partIds": ["10", "11", "12", "13", "14", "15", "10"]},
            headers={"Authorization": "Bearer " + STOCK_TOKEN},
        )
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", collect)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert len(sql) == 1
    assert [(r["partId"], r["good"], r["bad"]) for r in response.json()["items"]] == [
        ("10", 4, 1),
        ("11", 0, 0),
        ("12", 7, None),
        ("13", None, None),
        ("14", None, None),
        ("15", None, None),
    ]
    assert datetime.fromisoformat(response.json()["asOf"]).tzinfo


def test_stock_only_accepts_dedicated_key_and_bounded_canonical_ids(client, test_app, login_client):
    settings = configure(test_app)
    employee = login_client("staff")
    assert employee.post(STOCK_PATH, json={"partIds": ["1"]}).status_code == 401
    assert (
        client.post(
            STOCK_PATH,
            json={"partIds": ["1"]},
            headers={"Authorization": "Bearer " + CATALOG_TOKEN},
        ).status_code
        == 401
    )
    headers = {"Authorization": "Bearer " + STOCK_TOKEN}
    for ids in ([1], ["0"], ["01"], ["9223372036854775808"], ["1"] * 1001):
        assert client.post(STOCK_PATH, json={"partIds": ids}, headers=headers).status_code == 422
    assert client.post(STOCK_PATH, content=b" " * 70_000, headers=headers).status_code == 413
    assert client.get(CATALOG_PATH).status_code == 401
    settings.model_parts_stock_token_sha256 = SecretStr(digest(CATALOG_TOKEN))
    assert (
        client.post(
            STOCK_PATH,
            json={"partIds": ["1"]},
            headers={"Authorization": "Bearer " + CATALOG_TOKEN},
        ).status_code
        == 503
    )


def test_staff_catalog_uses_master_members_and_shop_quantities(
    login_client,
    test_app,
    postgres_database,
    users,
    monkeypatch,
):
    staff = login_client("staff")
    configure(test_app)
    insert_parts(postgres_database, users["staff"])
    import app.api.model_parts as api
    from app.services.model_parts import MasterCatalog

    monkeypatch.setattr(
        api,
        "fetch_master_catalog",
        lambda _settings, *, version: MasterCatalog.model_validate(raw_catalog()),
    )
    response = staff.get(CATALOG_PATH)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert response.headers["cache-control"] == "no-store"
    assert payload["canMaintain"] is False
    assert payload["maintenanceUrl"] == "https://itsp.example.test/model-parts"
    assert payload["stockStatus"] == "live" and payload["stockAsOf"]
    assert payload["catalog"]["members"] == raw_catalog()["members"]
    assert [(p["good"], p["bad"]) for p in payload["catalog"]["parts"]] == [
        (4, 1),
        (0, 0),
        (7, None),
        (None, None),
        (None, None),
        (None, None),
    ]
    from sqlalchemy.exc import OperationalError

    def fail_read(*args):
        raise OperationalError("synthetic", {}, RuntimeError("sensitive sentinel"))

    monkeypatch.setattr(api, "read_stock", fail_read)
    unavailable = staff.get(CATALOG_PATH)
    assert unavailable.status_code == 200
    assert unavailable.json()["stockStatus"] == "unavailable"
    assert unavailable.json()["stockAsOf"] is None
    assert all(
        p["good"] is None and p["bad"] is None for p in unavailable.json()["catalog"]["parts"]
    )
    assert "sensitive sentinel" not in unavailable.text


def test_catalog_transport_rejects_redirects_unknown_fields_and_mixed_credentials():
    from app.config import Settings
    from app.services.model_parts import CatalogUnavailable, fetch_master_catalog

    settings = Settings(
        model_parts_itsp_catalog_url="https://itsp.example.test/api/integrations/model-parts/v1/catalog",
        model_parts_itsp_catalog_token=CATALOG_TOKEN,
        model_parts_stock_token_sha256=digest(STOCK_TOKEN),
    )
    calls = []

    def ok(request):
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer " + CATALOG_TOKEN
        assert "cookie" not in request.headers
        return httpx.Response(200, json=raw_catalog())

    assert fetch_master_catalog(settings, transport=httpx.MockTransport(ok)).revision == 2
    for response in (
        httpx.Response(302, headers={"Location": "https://untrusted.example.test/"}),
        httpx.Response(200, json={**raw_catalog(), "person": "sensitive sentinel"}),
        httpx.Response(200, content=b"{}", headers={"Content-Length": "17000000"}),
        httpx.Response(200, content=b"{}", headers={"Content-Encoding": "br"}),
        httpx.Response(401, json={"detail": "sensitive sentinel"}),
    ):
        with pytest.raises(CatalogUnavailable) as caught:
            fetch_master_catalog(settings, transport=httpx.MockTransport(lambda _: response))
        assert "sensitive sentinel" not in str(caught.value)
    settings.model_parts_stock_token_sha256 = SecretStr(digest(CATALOG_TOKEN))
    with pytest.raises(CatalogUnavailable):
        fetch_master_catalog(settings, transport=httpx.MockTransport(ok))
    assert len(calls) == 1


def test_catalog_response_budget_covers_chunked_body_and_total_time(monkeypatch):
    import asyncio

    from app.config import Settings
    from app.services import model_parts

    settings = Settings(
        model_parts_itsp_catalog_url="https://itsp.example.test/catalog",
        model_parts_itsp_catalog_token=CATALOG_TOKEN,
    )

    class Stream(httpx.AsyncByteStream):
        def __init__(self, delay):
            self.delay = delay

        async def __aiter__(self):
            for _ in range(6):
                await asyncio.sleep(self.delay)
                yield b"1" * 16

    monkeypatch.setattr(model_parts, "CATALOG_MAX_BYTES", 36)
    for delay, timeout in [(0.0, 1.0), (0.05, 0.01)]:
        monkeypatch.setattr(model_parts, "HTTP_TIMEOUT", timeout)
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Stream(delay)))
        with pytest.raises(model_parts.CatalogUnavailable):
            model_parts.fetch_master_catalog(settings, transport=transport)


def test_invalid_master_references_and_malformed_destinations_are_rejected():
    from pydantic import ValidationError

    from app.config import Settings
    from app.services.model_parts import MasterCatalog

    for bad in (
        {**raw_catalog(), "members": raw_catalog()["members"] * 2},
        {**raw_catalog(), "parts": []},
        {**raw_catalog(), "models": raw_catalog()["models"] * 2},
    ):
        with pytest.raises(ValidationError):
            MasterCatalog.model_validate(bad)
    member = raw_catalog()["members"][0]
    without_version = {key: value for key, value in member.items() if key != "membershipVersion"}
    for invalid_member in (
        without_version,
        {**member, "membershipVersion": "a" * 63},
        {**member, "membershipVersion": "A" * 64},
        {**member, "membershipVersion": "g" * 64},
        {**member, "internalActor": "private"},
    ):
        with pytest.raises(ValidationError):
            MasterCatalog.model_validate({**raw_catalog(), "members": [invalid_member]})
    for unsafe in (
        "https://user@example.test/api",
        "http://gateway.test/api",
        "https://example.test/a?token=t",
    ):
        with pytest.raises(ValidationError):
            Settings(model_parts_itsp_catalog_url=unsafe)
    with pytest.raises(ValidationError):
        Settings(model_parts_itsp_web_origin="https://example.test/nested")
    assert Settings(
        model_parts_itsp_web_origin="http://127.0.0.1:32100"
    ).model_parts_itsp_web_origin


def test_staff_exports_master_catalog_and_configuration_without_stock(
    login_client, test_app, postgres_database, users, monkeypatch, client
):
    import io

    from openpyxl import load_workbook

    import app.api.model_parts as api
    from app.services.model_parts import fetch_master_catalog

    configure(test_app)
    insert_parts(postgres_database, users['staff'])
    payload = evidence_catalog()
    payload.update(version=3)
    payload['members'][0].update(quantity=3, note='检查风道')
    payload['members'].append({**payload['members'][0], 'modelId': 'm2', 'quantity': 1})

    def master(request):
        assert request.url.path.endswith('/v3/catalog')
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(api, 'fetch_master_catalog', lambda settings, **kw: fetch_master_catalog(
        settings, transport=httpx.MockTransport(master), **kw))
    body = dict(modelIds=['m1', 'm2'], expectedRevision=2)
    path = '/api/model-parts/export'
    assert client.post(path, json=body).status_code == 401
    staff = login_client('staff')
    assert staff.get(CATALOG_PATH, params={'v':3}).json()['catalog']['members'] == payload['members']
    monkeypatch.setattr(api, 'read_stock', lambda *_: pytest.fail('queried stock'))
    response = staff.post(path, json=body)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    ws = load_workbook(io.BytesIO(response.content))['备件清单']
    assert ws['A2'].value == 'LAB-10' and ws.max_column == 6
    line = dict(partId='10', position='前槽', condition='单路', quantity=3, unitPriceCents=None)
    config = {**body, 'modelIds': ['m1'], 'composition': [line]}
    download = staff.post(path, json=config)
    assert download.status_code == 200
    ws = load_workbook(io.BytesIO(download.content))['整机配置']
    assert [ws[cell].value for cell in ('D2', 'F2', 'G2', 'H3', 'H4')] == [
        'LAB-10', 3, '待询价', 0, '待核实（1 项待询价）',
    ]
    cross_tuple = {**config, 'composition': [{**line, 'condition': '双路'}]}
    assert staff.post(path, json=cross_tuple).status_code == 409
    assert staff.post(path, json={**body, 'expectedRevision':1}).status_code == 409


def test_master_catalog_returns_only_machine_data_without_counting_stock(client, test_app, login_client, monkeypatch):
    from app.api import model_parts as api
    from app.services.model_parts import MasterCatalogV3

    path = "/api/model-parts/master-catalog"
    configure(test_app)
    data = evidence_catalog()
    data["version"] = 3
    for member in data["members"]:
        member.update(quantity=2, note="合成料表")

    def fetch(_settings, *, version):
        assert version == 3
        return MasterCatalogV3.model_validate(data)

    monkeypatch.setattr(api, "fetch_master_catalog", fetch)
    monkeypatch.setattr(api, "read_stock", lambda *_: pytest.fail("queried stock"))
    assert client.get(path).status_code == 401
    response = login_client("staff").get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    view = response.json()
    assert set(view) == {"catalog", "canMaintain", "maintenanceUrl"} and view["canMaintain"] is False
    assert view["catalog"]["members"] == data["members"]
    assert set(view["catalog"]["parts"][0]) == {"id", "pn", "name", "category", "specs", "aliases"}
