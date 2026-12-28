"""销售记录聚合只由只读快照输入，在资料待办分页前使用且不对外披露。"""

import json
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event, select

from app.config import Settings
from app.models import PN, SKU, now_utc
from app.services.catalog import research_context
from app.services.itsp_catalog import ItspCatalog, map_snapshot, sync_catalog


def provider_for(snapshot):
    def reply(request):
        if request.url.path.endswith("/resolve"):
            source = json.loads(request.content)["items"][0]
            item = {
                "sourceKey": source["sourceKey"],
                "status": "exact",
                "partId": 7,
                "pnStd": "REAL-PN",
            }
        else:
            item = {
                "requestedPartId": 7,
                "partId": 7,
                "pnStd": "REAL-PN",
                "status": "active",
                **snapshot,
            }
        return httpx.Response(200, json={"schemaVersion": 1, "items": [item]})

    return ItspCatalog(
        "https://example.com/api/integrations/resale/parts",
        "test-token",
        transport=httpx.MockTransport(reply),
    )


@pytest.mark.parametrize(
    "fields,count,as_of",
    [
        (
            {"salesRecordCount": 9, "salesRecordCountAsOf": "2026-10-15T18:16:00Z"},
            9,
            "2026-10-15T18:16:00Z",
        ),
        (
            {"salesRecordCount": 0, "salesRecordCountAsOf": "2026-10-15T18:16:00+00:00"},
            0,
            "2026-10-15T18:16:00Z",
        ),
        (
            {"salesRecordCount": 2**64, "salesRecordCountAsOf": "2026-10-15T18:16:00Z"},
            2**64,
            "2026-10-15T18:16:00Z",
        ),
        ({"salesRecordCount": 9}, None, None),
        ({"salesRecordCount": 9, "salesRecordCountAsOf": None}, None, None),
        ({}, None, None),
        ({"salesRecordCount": None}, None, None),
        ({"salesRecordCount": True}, None, None),
        ({"salesRecordCount": -1}, None, None),
        ({"salesRecordCount": 1.5}, None, None),
        ({"salesRecordCount": "9"}, None, None),
        ({"salesRecordCount": 9, "salesRecordCountAsOf": "2026-10-15T18:16:00"}, None, None),
        ({"salesRecordCount": 9, "salesRecordCountAsOf": "2026-10-15T18:16:00+08:00"}, None, None),
        ({"salesRecordCount": 9, "salesRecordCountAsOf": "invalid"}, None, None),
        ({"salesRecordCount": 9, "salesRecordCountAsOf": True}, None, None),
    ],
)
def test_snapshots_consumer_validates_count_without_guessing_zero(fields, count, as_of):
    snapshot = provider_for(fields).fetch({"a": "REAL-PN"})["a"]
    assert snapshot["sales_record_count"] == count
    assert snapshot["sales_record_count_as_of"] == as_of
    assert snapshot["sales_record_count_part_id"] == 7
    assert snapshot["sales_record_count_pn_norm"] == "REAL-PN"


@pytest.mark.parametrize(
    "fields,status",
    [
        ({"partId": 8}, "mismatch"),
        ({"partId": True}, "mismatch"),
        ({"pnStd": "OTHER-PN"}, "mismatch"),
        ({"status": "inactive"}, "inactive"),
        ({"isExcluded": True}, "exact"),
    ],
)
def test_unmatched_or_inactive_snapshot_never_carries_a_count(fields, status):
    result = provider_for({**fields, "salesRecordCount": 999}).fetch({"a": "REAL-PN"})["a"]
    assert result["status"] == status
    if status != "exact":
        assert result["sales_record_count"] is None


def test_excluded_snapshot_still_projects_fields_per_d36():
    # D-36：治理排除仍建品投影字段；isExcluded 不再判 inactive。
    result = provider_for({"isExcluded": True, "description": "排除件描述"}).fetch({"a": "REAL-PN"})[
        "a"
    ]
    assert result["status"] == "exact"
    assert result["fields"]["summary"] == "排除件描述"


def stored_snapshot(pn, count, *, part_id=7):
    return map_snapshot(
        {
            "partId": part_id,
            "pnStd": pn,
            "salesRecordCount": count,
            "salesRecordCountAsOf": "2026-10-15T18:16:00Z",
        }
    )


def create(client, name):
    response = client.post("/api/pn", json={"pn_display": name})
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


def test_tasks_sort_stock_then_sales_null_last_then_id_before_page(login_client, postgres_database):
    client = login_client()
    names = [
        "SALES-HIGH-STOCK",
        "SALES-TIED-A",
        "SALES-TIED-B",
        "SALES-ZERO",
        "SALES-UNKNOWN",
        "SALES",
    ]
    ids = [create(client, name) for name in names]
    with postgres_database.sessions.begin() as session:
        for identity, name, (good, bad), count in zip(
            ids,
            names,
            [(6, 4), (2, 3), (5, 0), (0, 5), (3, 2), (1, 0)],
            [0, 9, 9, 0, None, 2**64],
        ):
            pn = session.get(PN, identity)
            pn.itsp_snapshot = stored_snapshot(name, count)
            pn.search_text = "SALES"
            for sku in session.scalars(select(SKU).where(SKU.pn_id == identity)):
                sku.qty_on_hand = good if sku.grade == "good" else bad
    expected = [ids[0], *sorted(ids[1:3]), ids[3], ids[4], ids[5]]
    for query in ("", "SALES"):
        seen = []
        for page in (1, 2, 3):
            response = client.get(
                "/api/catalog-tasks",
                params={
                    "status": "all",
                    "q": query,
                    "page": page,
                    "page_size": 2,
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 6
            assert "sales_record_count" not in response.text
            seen.extend(UUID(item["pn_id"]) for item in response.json()["items"])
        assert seen == expected


def test_tasks_defend_against_invalid_count_or_changed_identity(login_client, postgres_database):
    client = login_client()
    ids = [create(client, f"DEFEND-{index}") for index in range(14)]
    patches = [
        {"sales_record_count": "999"},
        {"sales_record_count": True},
        {"sales_record_count": -1},
        {"sales_record_count": 1.5},
        {"sales_record_count_part_id": 8},
        {"sales_record_count_pn_norm": "OLD-NAME"},
        {"status": "mismatch"},
        {"part_id": True},
        {"sales_record_count_as_of": None},
        {"sales_record_count_as_of": True},
        {"sales_record_count_as_of": "invalid"},
        {"sales_record_count_as_of": ""},
    ]
    with postgres_database.sessions.begin() as session:
        for index, identity in enumerate(ids):
            pn = session.get(PN, identity)
            pn.itsp_snapshot = {
                **stored_snapshot(pn.pn_norm, 0 if index == 0 else 999),
                **(patches[index - 1] if index > 0 and index < 13 else {}),
            }
            if index == 13:
                pn.pn_norm = pn.pn_display = "RENAMED"
    response = client.get("/api/catalog-tasks", params={"status": "all", "scope": "all"})
    assert response.status_code == 200, response.text
    assert [UUID(item["pn_id"]) for item in response.json()["items"]] == [
        ids[0],
        *sorted(ids[1:]),
    ]


def test_count_remains_private_in_every_catalog_response(login_client, postgres_database):
    client = login_client("staff")
    identity = create(client, "PRIVATE-COUNT")
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identity)
        pn.itsp_snapshot = {
            **stored_snapshot(pn.pn_norm, 87654321),
            "salesRecordCount": 87654321,
            "salesRecordCountAsOf": "2026-10-15T18:16:00Z",
        }
        assert "87654321" not in str(research_context(pn))
    for path in [
        f"/api/pn/{identity}/sources",
        f"/api/pn/{identity}",
        "/api/pn?stock=all",
        "/api/pn/suggest?q=PRIVATE-COUNT",
        "/api/catalog-tasks?status=all&scope=all",
    ]:
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert "87654321" not in response.text, path
        assert "sales_record_count" not in response.text, path
        assert "salesRecordCount" not in response.text, path


def test_identity_resolution_followed_by_snapshot_failure_clears_only_sort_aggregate(
    login_client, postgres_database
):
    client = login_client()
    identity = create(client, "REAL-PN")
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identity)
        pn.itsp_snapshot = {
            **stored_snapshot("REAL-PN", 9, part_id=6),
            "fields": {"brand": "最后成功的商品品牌"},
        }

    def reply(request):
        if request.url.path.endswith("/resolve"):
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "items": [
                        {
                            "sourceKey": str(identity),
                            "status": "exact",
                            "partId": 7,
                            "pnStd": "REAL-PN",
                        }
                    ],
                },
            )
        return httpx.Response(503)

    provider = ItspCatalog(
        "https://example.com/api/integrations/resale/parts",
        "test-token",
        transport=httpx.MockTransport(reply),
    )
    result = sync_catalog(postgres_database.sessions, Settings(), provider=provider)
    assert result["status"] == "unavailable"
    with postgres_database.sessions() as session:
        snapshot = session.get(PN, identity).itsp_snapshot
        assert snapshot["sales_record_count"] is None
        assert snapshot["sales_record_count_as_of"] is None
        assert snapshot["fields"]["brand"] == "最后成功的商品品牌"


@pytest.mark.parametrize("new_count", [None, 0, 2])
def test_new_part_identity_replaces_its_predecessors_count(
    login_client, postgres_database, new_count
):
    identity = create(login_client(), "REAL-PN")
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identity)
        pn.itsp_snapshot = stored_snapshot("REAL-PN", 999, part_id=6)
    fields = (
        {}
        if new_count is None
        else {"salesRecordCount": new_count, "salesRecordCountAsOf": "2026-10-15T18:16:00Z"}
    )
    result = sync_catalog(postgres_database.sessions, Settings(), provider=provider_for(fields))
    assert result["status"] == "ok"
    with postgres_database.sessions() as session:
        snapshot = session.get(PN, identity).itsp_snapshot
        assert snapshot["part_id"] == snapshot["sales_record_count_part_id"] == 7
        assert snapshot["sales_record_count"] == new_count


def test_slow_response_does_not_restore_old_identity_count(login_client, postgres_database):
    identity = create(login_client(), "REAL-PN")

    class SlowReply:
        def fetch(self, items):
            with postgres_database.sessions.begin() as session:
                pn = session.get(PN, identity)
                pn.itsp_snapshot = {
                    **stored_snapshot("REAL-PN", 99, part_id=8),
                    "fetch_started_at": (now_utc() + timedelta(seconds=1)).isoformat(),
                }
            return {str(identity): stored_snapshot("REAL-PN", 9, part_id=7)}

    sync_catalog(postgres_database.sessions, Settings(), provider=SlowReply())
    with postgres_database.sessions() as session:
        snapshot = session.get(PN, identity).itsp_snapshot
        assert snapshot["part_id"] == 8
        assert snapshot["sales_record_count"] == 99


def test_count_and_page_use_same_sales_snapshot(login_client, postgres_database):
    client = login_client()
    ids = [create(client, name) for name in ("SNAPSHOT-A", "SNAPSHOT-B")]
    with postgres_database.sessions.begin() as session:
        for identity, count in zip(ids, (9, 1)):
            pn = session.get(PN, identity)
            pn.itsp_snapshot = stored_snapshot(pn.pn_norm, count)
    fired = False

    def write_after_count(connection, cursor, statement, parameters, context, many):
        nonlocal fired
        if not fired and "SELECT count(*)" in statement and "FROM pn" in statement:
            fired = True
            with postgres_database.sessions.begin() as writer:
                pn = writer.get(PN, ids[1])
                pn.itsp_snapshot = stored_snapshot(pn.pn_norm, 99)

    event.listen(postgres_database.engine, "after_cursor_execute", write_after_count)
    try:
        response = client.get("/api/catalog-tasks?status=all&scope=all&page_size=1")
    finally:
        event.remove(postgres_database.engine, "after_cursor_execute", write_after_count)
    assert fired
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert response.json()["items"][0]["pn_id"] == str(ids[0])
    assert client.get("/api/catalog-tasks?status=all&scope=all&page_size=1").json()["items"][0][
        "pn_id"
    ] == str(ids[1])
