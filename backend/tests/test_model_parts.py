"""双端页面的数据契约：仅在本仓 PostgreSQL 隔离测试库运行。"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.auth import _make_token
from app.config import get_settings
from app.main import app
from app.models.dimensions import DimPart, PartAlias
from app.models.system import SysUser

URL = "/api/model-parts"
EXPORT = "/api/integrations/model-parts/v1/catalog"
TOKEN = "model-parts-independent-synthetic-catalog-only"


def headers(role, name, *, read=True, write=False, fallback=False):
    token, _ = _make_token(
        role,
        name,
        name,
        fallback=fallback,
        authn="sys_user" if not fallback else None,
        perms={"page_parts": read, "page_master_data": write},
    )
    return {"Authorization": "Bearer " + token}


@pytest.fixture()
def setup(db, monkeypatch):
    db.add_all(
        [
            SysUser(
                username=name,
                role=role,
                password_hash="deliberately-unused",
                permissions={"page_parts": read, "page_master_data": write},
            )
            for name, role, read, write in [
                ("catalog-editor", "purchaser", True, True),
                ("catalog-reader", "readonly", True, False),
                ("catalog-hidden", "readonly", False, False),
            ]
        ]
    )
    a = DimPart(pn_std="TEST-P16", description="1600W 合成电源", category_major="电源")
    b = DimPart(pn_std="TEST-FAN", description="合成风扇")
    extra = DimPart(pn_std="OTHER-SYNTH")
    db.add_all([a, b, extra])
    db.flush()
    db.add(PartAlias(part_id=a.id, pn_raw="LAB-16", pn_std=a.pn_std, source="manual", status="active"))
    ids = str(a.id), str(b.id)
    db.commit()
    monkeypatch.setattr(
        get_settings(),
        "model_parts_catalog_token_sha256",
        SecretStr(hashlib.sha256(TOKEN.encode()).hexdigest()),
        raising=False,
    )
    with TestClient(app) as client:
        yield client, headers("purchaser", "catalog-editor", write=True), ids


def command(action, rev, **fields):
    return {"requestId": str(uuid4()), "expectedRevision": rev, "action": action, **fields}


def submit(client, h, cmd):
    res = client.post(URL + "/commands", headers=h, json=cmd)
    assert res.status_code == 200, res.text
    return res.json()


def row(i, raw, candidates, **kw):
    return {
        "line": i,
        "rawPn": raw,
        "position": "电源仓",
        "condition": "1600W配置",
        "source": "合成料表 V1",
        "candidateIds": candidates,
        **kw,
    }


def test_native_and_service_permissions(setup):
    client, editor, _ = setup
    reader = headers("readonly", "catalog-reader")
    weak = headers("admin", "catalog-reader", fallback=True)
    assert client.get(URL + "/catalog").status_code == 401
    assert (
        client.get(URL + "/catalog", headers=headers("readonly", "catalog-hidden", read=False)).status_code
        == 403
    )
    assert client.get(URL + "/catalog", headers=reader).json()["canMaintain"] is False
    assert client.get(URL + "/catalog", headers=editor).json()["canMaintain"] is True
    op = command("create", 0, brand="H3C", name="R6900 G3", aliases=[])
    for h in [reader, weak, {"Authorization": "Bearer " + TOKEN}]:
        assert client.post(URL + "/commands", headers=h, json=op).status_code in (401, 403)
    assert client.get(EXPORT, headers=editor).status_code == 401
    exported = client.get(EXPORT, headers={"Authorization": "Bearer " + TOKEN})
    assert exported.status_code == 200 and exported.headers["cache-control"] == "no-store"
    assert exported.json() == {
        "version": 1,
        "revision": 0,
        "models": [],
        "members": [],
        "parts": [],
        "pending": [],
    }


def test_catalog_memberships_and_provenance(setup):
    client, h, (a, _) = setup
    create = command("create", 0, brand="新华三", name="R6900 G3", aliases=["6900G3"])
    first = submit(client, h, create)
    assert submit(client, h, create) == first
    mid = first["modelId"]
    assert client.post(URL + "/commands", headers=h, json={**create, "name": "Other"}).status_code == 409
    duplicate = command("create", 1, brand="H3C", name="6900 G3", aliases=[])
    assert client.post(URL + "/commands", headers=h, json=duplicate).status_code == 409
    matches = client.post(
        URL + "/candidates", headers=h, json={"pns": ["lab-16", "TEST-P16 V1", "unknown"]}
    ).json()["parts"]
    assert [r["id"] for r in matches] == [a] and matches[0]["aliases"] == ["LAB-16"]
    assert client.post(URL + "/candidates", headers=h, json={"pns": ["TEST-P16 V1"]}).json() == {
        "parts": [],
        "matches": {"test-p16 v1": []},
    }
    op = command(
        "import",
        1,
        modelId=mid,
        rows=[
            row(2, "LAB-16", [a], partId=a),
            row(3, "TEST-P16", [a], partId=a),
            row(4, "TEST-FAN", [], reviewDecision="排除"),
            row(5, "现场样号", []),
        ],
    )
    assert submit(client, h, op) == {
        "revision": 2,
        "added": 1,
        "evidenceAdded": 1,
        "pending": 1,
        "skipped": 1,
    }
    native = client.get(URL + "/catalog", headers=h).json()
    assert native["stockStatus"] == "unavailable"
    doc = native["catalog"]
    assert doc["revision"] == 2 and [p["id"] for p in doc["parts"]] == [a]
    assert doc["members"][0]["rawPns"] == ["LAB-16"] and doc["parts"][0]["good"] is None
    pending = doc["pending"][0]["id"]
    result = submit(
        client,
        h,
        command("resolve", 2, pendingId=pending, partId=a, expectedCandidateIds=[], source="售后手册第7页"),
    )
    assert result == {"revision": 3, "added": 0, "evidenceAdded": 1}
    updated = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    details = updated["members"][0]["evidence"]
    assert updated["pending"] == [] and [d["rawPns"] for d in details] == [
        ["LAB-16"],
        ["TEST-P16"],
        ["现场样号"],
    ]
    assert details[2]["source"] == "合成料表 V1 / 售后手册第7页"
    same_detail = row(2, "现场样号", [], source=details[2]["source"])
    assert submit(client, h, command("import", 3, modelId=mid, rows=[same_detail]))["skipped"] == 1
    second = submit(client, h, command("create", 3, brand="新华三", name="R6900 G5", aliases=[]))["modelId"]
    submit(client, h, command("import", 4, modelId=second, rows=[row(1, "TEST-P16", [a], partId=a)]))
    to_remove = next(
        m for m in client.get(URL + "/catalog", headers=h).json()["catalog"]["members"] if m["modelId"] == mid
    )
    submit(
        client,
        h,
        command("remove", 5, modelId=mid, partId=a, expectedMembershipVersion=to_remove["membershipVersion"]),
    )
    final = client.get(URL + "/catalog", headers=h).json()["catalog"]
    assert len(final["parts"]) == len(final["members"]) == 1 and final["members"][0]["modelId"] == second


def test_stale_preview_does_not_write_partial_import(setup):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="新品牌", name="X", aliases=[]))["modelId"]
    mismatch = command(
        "import", 1, modelId=mid, rows=[row(1, "TEST-P16", [a], partId=a), row(2, "TEST-FAN", [])]
    )
    assert client.post(URL + "/commands", headers=h, json=mismatch).status_code == 409
    res = client.get(URL + "/catalog", headers=h).json()["catalog"]
    assert res["revision"] == 1 and not res["members"] and not res["pending"]


def test_concurrent_create_and_replay(setup):
    client, h, _ = setup
    one = command("create", 0, brand="品牌", name="T1", aliases=[])

    def call(cmd):
        return client.post(URL + "/commands", headers=h, json=cmd)

    with ThreadPoolExecutor(2) as pool:
        replay = list(pool.map(call, [one, one]))
    assert [r.status_code for r in replay] == [200, 200] and replay[0].json() == replay[1].json()
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(call, [command("create", 1, brand="品牌", name=n, aliases=[]) for n in ["T2", "T3"]])
        )
    assert sorted(r.status_code for r in replies) == [200, 409]


def test_exact_pn_normalization_agrees_with_browser_across_database_locale(setup, db):
    client, h, (_, b) = setup
    part = DimPart(pn_std="İPN")
    db.add(part)
    db.flush()
    a = str(part.id)
    for raw in ["ΣΟΣ", "\tWH-17\t", "\u0085edge"]:
        db.add(PartAlias(part_id=int(b), pn_raw=raw, pn_std="TEST-FAN", status="active"))
    db.commit()
    pns = ["i\u0307pn", "ipn", "σος", "σοσ", "\ufeffWH-17", "\u0085edge", "edge"]
    data = client.post(URL + "/candidates", headers=h, json={"pns": pns}).json()
    assert data["matches"] == {
        "i\u0307pn": [a],
        "ipn": [],
        "σος": [b],
        "σοσ": [],
        "wh-17": [b],
        "\u0085edge": [b],
        "edge": [],
    }
    # A batch containing only ASCII keys must also reject a locale-dependent false positive.
    assert client.post(URL + "/candidates", headers=h, json={"pns": ["IPN"]}).json()["parts"] == []


def test_ambiguous_fullwidth_aliases_require_choice_and_partial_decisions_are_skipped(setup, db):
    client, h, (a, b) = setup
    for raw, pid in [("LAB-DUAL", a), ("ＬＡＢ－ＤＵＡＬ", b)]:
        part = db.get(DimPart, int(pid))
        db.add(PartAlias(part_id=part.id, pn_raw=raw, pn_std=part.pn_std, status="active"))
    db.commit()
    ids = sorted([a, b])
    mid = submit(client, h, command("create", 0, brand="H3C", name="T", aliases=[]))["modelId"]
    rows = [
        row(1, "lab-dual", ids),
        row(2, "TEST-FAN", [b], reviewDecision="待核对"),
        row(3, "TEST-FAN", [b], reviewDecision=None),
    ]
    result = submit(client, h, command("import", 1, modelId=mid, rows=rows))
    assert (result["added"], result["pending"], result["skipped"]) == (0, 1, 2)
    pending = client.get(URL + "/catalog", headers=h).json()["catalog"]["pending"][0]
    assert pending["reason"] == "ambiguous" and sorted(pending["candidateIds"]) == ids
    submit(
        client,
        h,
        command("resolve", 2, pendingId=pending["id"], partId=a, expectedCandidateIds=ids, source="合成核查"),
    )
    same_detail = row(1, "LAB-DUAL", ids, source="合成料表 V1 / 合成核查")
    same = submit(client, h, command("import", 3, modelId=mid, rows=[same_detail]))
    assert same == {"revision": 3, "added": 0, "pending": 0, "skipped": 1}
    other = submit(client, h, command("import", 3, modelId=mid, rows=[row(1, "LAB-DUAL", ids, partId=b)]))
    assert other["added"] == 1


def test_catalog_follows_rename_merge_and_unmerge_without_losing_evidence(setup, db):
    from app.models.model_parts import MachineModelCommand

    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="T", aliases=[]))["modelId"]
    submit(
        client, h, command("import", 1, modelId=mid, rows=[row(1, "LAB-16", [a]), row(2, "TEST-FAN", [b])])
    )
    first, second = db.get(DimPart, int(a)), db.get(DimPart, int(b))
    first.status = "merged"
    first.merged_into_id = second.id
    db.commit()
    resp = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert len(resp["members"]) == len(resp["parts"]) == 1
    assert resp["members"][0]["partId"] == b
    assert [d["rawPns"] for d in resp["members"][0]["evidence"]] == [["LAB-16"], ["TEST-FAN"]]
    first.status = "active"
    first.merged_into_id = None
    second.pn_std = "TEST-FAN-RENAMED"
    db.commit()
    doc = client.get(URL + "/catalog", headers=h).json()["catalog"]
    assert {r["pn"] for r in doc["parts"]} == {"TEST-P16", "TEST-FAN-RENAMED"}
    assert len(doc["members"]) == 2
    token = next(m["membershipVersion"] for m in doc["members"] if m["partId"] == b)
    removed = command("remove", 2, modelId=mid, partId=b, expectedMembershipVersion=token)
    submit(client, h, removed)
    record = db.scalar(select(MachineModelCommand).where(MachineModelCommand.action == "remove"))
    assert record.actor == "catalog-editor"
    assert record.before["members"][0]["rawPns"] == ["TEST-FAN"] and record.result["revision"] == 3


def test_credentials_cannot_be_reused_and_no_incomplete_credentials_open_export(setup, monkeypatch):
    client, _, _ = setup
    for digest, raw in [("", ""), (hashlib.sha256(TOKEN.encode()).hexdigest(), TOKEN)]:
        monkeypatch.setattr(get_settings(), "model_parts_catalog_token_sha256", SecretStr(digest))
        monkeypatch.setattr(get_settings(), "model_parts_shop_stock_token", SecretStr(raw))
        assert client.get(EXPORT, headers={"Authorization": "Bearer " + TOKEN}).status_code == 503


def test_reused_request_id_distinguishes_missing_review_column_from_empty_result(setup):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T", aliases=[]))["modelId"]
    source = row(1, "TEST-P16", [a])
    op = command("import", 1, modelId=mid, rows=[{**source, "reviewDecision": None}])
    assert submit(client, h, op)["added"] == 0
    assert client.post(URL + "/commands", headers=h, json={**op, "rows": [source]}).status_code == 409


def test_existing_integration_keys_cannot_be_assigned_to_model_parts():
    from pydantic import ValidationError

    from app.config import Settings

    digest = hashlib.sha256(TOKEN.encode()).hexdigest()
    cases = [
        {"model_parts_catalog_token_sha256": digest, "pn_master_integration_token_sha256": digest},
        {"model_parts_shop_stock_token": TOKEN, "resale_catalog_token_sha256": digest},
        {"model_parts_shop_stock_token": TOKEN, "shop_gallery_token": TOKEN},
    ]
    for fields in cases:
        with pytest.raises(ValidationError, match="独立凭据"):
            Settings(_env_file=None, **fields)


@pytest.mark.parametrize("commit_change", [False, True])
def test_import_locks_matched_alias_until_membership_is_saved(setup, db, commit_change):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T"))["modelId"]
    request = command("import", 1, modelId=mid, rows=[row(1, "LAB-16", [a])])
    alias = db.scalar(select(PartAlias).where(PartAlias.pn_raw == "LAB-16"))
    alias.status = "rejected"
    db.flush()
    busy = client.post(URL + "/commands", headers=h, json=request)
    assert busy.status_code == 423
    if commit_change:
        db.commit()
        stale = client.post(URL + "/commands", headers=h, json=request)
        assert stale.status_code == 409
    else:
        db.rollback()
        assert submit(client, h, request)["added"] == 1


def test_pending_returns_current_candidates_and_rechecks_before_confirming(setup, db):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T", aliases=[]))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "LOOSE-RAW", [])]))
    known = db.get(DimPart, int(a))
    db.add(PartAlias(part_id=known.id, pn_raw="LOOSE-RAW", pn_std=known.pn_std, status="active"))
    db.commit()
    doc = client.get(URL + "/catalog", headers=h).json()["catalog"]
    pending = doc["pending"][0]
    assert pending["candidateIds"] == [a] and [p["id"] for p in doc["parts"]] == [a]
    stale = command(
        "resolve", 2, pendingId=pending["id"], partId=b, expectedCandidateIds=[a], source="合成证据"
    )
    assert client.post(URL + "/commands", headers=h, json=stale).status_code == 409
    submit(
        client,
        h,
        command("resolve", 2, pendingId=pending["id"], partId=a, expectedCandidateIds=[a], source="合成证据"),
    )


@pytest.mark.parametrize("commit_merge", [False, True])
def test_manual_resolution_locks_selected_pn_even_without_candidates(
    setup, db, commit_merge
):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "FIELD", [])]))
    pending = client.get(URL + "/catalog", headers=h).json()["catalog"]["pending"][0]
    resolve = command(
        "resolve",
        2,
        pendingId=pending["id"],
        partId=a,
        expectedCandidateIds=[],
        source="现场核实",
    )
    # 另一事务正在改变手动选择的 PN。此时自动候选和已有归属都没有锁住它。
    source = db.get(DimPart, int(a))
    source.status, source.merged_into_id = "merged", int(b)
    db.flush()
    busy = client.post(URL + "/commands", headers=h, json=resolve)
    assert busy.status_code == 423
    if commit_merge:
        db.commit()
        stale = client.post(URL + "/commands", headers=h, json=resolve)
        assert stale.status_code == 409
    else:
        db.rollback()
    unchanged = client.get(URL + "/catalog", headers=h).json()["catalog"]
    assert (
        unchanged["revision"] == 2
        and unchanged["pending"] == [pending]
        and not unchanged["members"]
    )
    if not commit_merge:
        assert submit(client, h, resolve)["revision"] == 3


def test_confirmation_during_master_merge_stays_with_selected_identity_on_undo(setup, db):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "LAB-16", [a]), row(2, "FIELD", [])]))
    first = db.get(DimPart, int(a))
    first.status, first.merged_into_id = "merged", int(b)
    db.commit()
    doc = client.get(URL + "/catalog", headers=h).json()["catalog"]
    submit(
        client,
        h,
        command(
            "resolve",
            2,
            pendingId=doc["pending"][0]["id"],
            partId=b,
            expectedCandidateIds=[],
            source="指定规范 PN",
        ),
    )
    first.status, first.merged_into_id = "active", None
    db.commit()
    after = client.get(URL + "/catalog", headers=h).json()["catalog"]
    assert {m["partId"]: m["rawPns"] for m in after["members"]} == {a: ["LAB-16"], b: ["FIELD"]}


def test_stale_remove_cannot_remove_a_newly_merged_origin(setup, db):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="A", name="T"))["modelId"]
    submit(
        client, h, command("import", 1, modelId=mid, rows=[row(1, "LAB-16", [a]), row(2, "TEST-FAN", [b])])
    )
    old = client.get(URL + "/catalog", headers=h).json()["catalog"]
    old_token = next(m["membershipVersion"] for m in old["members"] if m["partId"] == b)
    source = db.get(DimPart, int(a))
    source.status, source.merged_into_id = "merged", int(b)
    db.commit()
    changed = client.get(EXPORT, headers={"Authorization": "Bearer " + TOKEN}).json()
    token = changed["members"][0]["membershipVersion"]
    assert changed["revision"] == old["revision"] and token != old_token
    stale = command("remove", 2, modelId=mid, partId=b, expectedMembershipVersion=old_token)
    assert client.post(URL + "/commands", headers=h, json=stale).status_code == 409
    bare = command("remove", 2, modelId=mid, partId=b)
    assert client.post(URL + "/commands", headers=h, json=bare).status_code == 422
    submit(client, h, command("remove", 2, modelId=mid, partId=b, expectedMembershipVersion=token))
    assert not client.get(URL + "/catalog", headers=h).json()["catalog"]["members"]


def test_candidates_explicitly_map_merged_standard_name_even_if_active_alias_means_another_part(setup, db):
    client, h, (a, b) = setup
    first, second = db.get(DimPart, int(a)), db.get(DimPart, int(b))
    first.status, first.merged_into_id = "merged", second.id
    other = db.scalar(select(DimPart).where(DimPart.pn_std == "OTHER-SYNTH"))
    db.add(PartAlias(pn_raw=first.pn_std, pn_std=other.pn_std, part_id=other.id, status="active"))
    db.commit()
    result = client.post(
        URL + "/candidates", headers=h, json={"pns": ["ＴＥＳＴ－Ｐ１６", "OTHER-SYNTH", "未知", "  "]}
    ).json()
    assert result["matches"] == {"test-p16": [b], "other-synth": [str(other.id)], "未知": [], "": []}
    assert {p["id"] for p in result["parts"]} == {b, str(other.id)}
    assert "TEST-P16" not in next(p for p in result["parts"] if p["id"] == b)["aliases"]


def test_revoked_ambiguous_alias_choices_do_not_confine_pending_forever(setup, db):
    client, h, (a, b) = setup
    rows = [
        PartAlias(pn_raw=raw, pn_std=db.get(DimPart, int(pid)).pn_std, part_id=int(pid), status="active")
        for raw, pid in [("AMB-OLD", a), ("ＡＭＢ－ＯＬＤ", b)]
    ]
    db.add_all(rows)
    db.commit()
    mid = submit(client, h, command("create", 0, brand="X", name="T"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "AMB-OLD", [a, b])]))
    for value in rows:
        value.status = "rejected"
    db.commit()
    view = client.get(URL + "/catalog", headers=h).json()["catalog"]
    p = view["pending"][0]
    assert p["reason"] == "unknown" and p["candidateIds"] == [] and view["parts"] == []
    other = db.scalar(select(DimPart.id).where(DimPart.pn_std == "OTHER-SYNTH"))
    submit(
        client,
        h,
        command(
            "resolve", 2, pendingId=p["id"], partId=str(other), expectedCandidateIds=[], source="独立核实"
        ),
    )


def test_an_existing_pending_row_does_not_consume_valid_standard_pn_later_in_batch(setup, db):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="X", name="T"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "WAS-UNKNOWN", [])]))
    part = db.get(DimPart, int(a))
    db.add(PartAlias(pn_raw="WAS-UNKNOWN", pn_std=part.pn_std, part_id=part.id, status="active"))
    db.commit()
    result = submit(
        client,
        h,
        command("import", 2, modelId=mid, rows=[row(1, "WAS-UNKNOWN", [a]), row(2, "TEST-P16", [a])]),
    )
    assert result == {"added": 1, "pending": 0, "skipped": 1, "revision": 3}


@pytest.mark.parametrize("choose_first", [False, True], ids=["pending-first", "choice-first"])
def test_new_pending_does_not_discard_explicit_choices_for_the_same_raw_in_this_batch(
    setup, db, choose_first
):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    for raw, pid in [("DUAL", a), ("ＤＵＡＬ", b)]:
        part = db.get(DimPart, int(pid))
        db.add(PartAlias(part_id=part.id, pn_raw=raw, pn_std=part.pn_std, status="active"))
    db.commit()
    waiting = row(2, "DUAL", [a, b], source="现场抄录")
    chosen = row(1, "DUAL", [a, b], partId=a, source="手册 A")
    rows = [chosen, waiting] if choose_first else [waiting, chosen]
    rows += [{**waiting, "line": 3}, row(4, "DUAL", [a, b], partId=b)]
    assert submit(client, h, command("import", 1, modelId=mid, rows=rows)) == {
        "revision": 2,
        "added": 2,
        "pending": 1,
        "skipped": 1,
    }
    view = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert {m["partId"] for m in view["members"]} == {a, b}
    [pending] = view["pending"]
    assert pending["source"] == "现场抄录"
    later = row(1, "DUAL", [a, b], partId=b, source="待核建立后的新选择")
    assert submit(client, h, command("import", 2, modelId=mid, rows=[later])) == {
        "revision": 2,
        "added": 0,
        "pending": 0,
        "skipped": 1,
    }
    assert client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]["pending"] == [pending]


@pytest.mark.parametrize(
    "field,value", [("position", "后仓"), ("condition", "双路"), ("source", "原表 / 照片")]
)
def test_manual_field_number_with_new_evidence_returns_to_review(setup, field, value):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="测试", name="T"))["modelId"]
    first = row(1, "现场号", [], position="前仓", condition="单路", source="原表 / 照片")
    submit(client, h, command("import", 1, modelId=mid, rows=[first]))
    [pending] = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]["pending"]
    submit(
        client,
        h,
        command("resolve", 2, pendingId=pending["id"], partId=a, expectedCandidateIds=[], source="手册"),
    )
    full = {**first, "source": "原表 / 照片 / 手册"}
    repeat = [{**first, "position": "", "condition": "", "source": ""}, {**full, "line": 2}]
    assert submit(client, h, command("import", 3, modelId=mid, rows=repeat)) == {
        "revision": 3,
        "added": 0,
        "pending": 0,
        "skipped": 2,
    }

    revised = {**full, field: value}
    assert submit(client, h, command("import", 3, modelId=mid, rows=[revised])) == {
        "revision": 4,
        "added": 0,
        "pending": 1,
        "skipped": 0,
    }
    view = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    [again] = view["pending"]
    assert again["candidateIds"] == [] and again["id"] != pending["id"]
    assert [d["source"] for d in view["members"][0]["evidence"]] == [full["source"]]
    assert submit(
        client,
        h,
        command(
            "resolve", 4, pendingId=again["id"], partId=a, expectedCandidateIds=[], source=revised["source"]
        ),
    ) == {"revision": 5, "added": 0, "evidenceAdded": 1}
    after = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert not after["pending"]
    assert after["members"][0]["evidence"] == [
        {
            "rawPns": ["现场号"],
            "status": "confirmed",
            **{k: r[k] for k in ("position", "condition", "source")},
        }
        for r in [full, revised]
    ]


@pytest.mark.parametrize("existing_target_member", [False, True])
def test_resolving_same_evidence_as_merged_origin_keeps_selected_identity_on_undo(
    setup, db, existing_target_member
):
    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="测试", name="T"))["modelId"]
    for raw, pid in [("DUAL", a), ("ＤＵＡＬ", b)]:
        part = db.get(DimPart, int(pid))
        db.add(PartAlias(part_id=part.id, pn_raw=raw, pn_std=part.pn_std, status="active"))
    db.commit()
    waiting = row(1, "DUAL", [a, b])
    rows = [waiting, {**waiting, "line": 2, "partId": a}]
    if existing_target_member:
        rows.append(row(3, "TEST-FAN", [b], source="独立依据"))
    submit(client, h, command("import", 1, modelId=mid, rows=rows))
    original = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    [pending] = original["pending"]
    evidence = {m["partId"]: m["evidence"] for m in original["members"]}
    first = db.get(DimPart, int(a))
    first.status, first.merged_into_id = "merged", int(b)
    db.commit()
    merged = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert [(p["id"], p["candidateIds"]) for p in merged["pending"]] == [(pending["id"], [b])]
    resolve = command(
        "resolve", 2, pendingId=pending["id"], partId=b, expectedCandidateIds=[b], source=waiting["source"]
    )
    receipt = submit(client, h, resolve)
    assert submit(client, h, resolve) == receipt
    first.status, first.merged_into_id = "active", None
    db.commit()
    after = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert {m["partId"]: m["evidence"] for m in after["members"]} == {
        a: evidence[a],
        b: [*evidence.get(b, []), *evidence[a]],
    }
    assert not after["pending"] and receipt == {"revision": 3, "added": 0, "evidenceAdded": 1}


def test_v2_keeps_each_application_and_deduplicates_repeat_imports(setup, db):
    from app.models.model_parts import MachineModelCommand

    client, h, (a, b) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    first = row(1, "TEST-P16", [a], position="前仓", condition="交流", source="表 A / 表 B")
    second = row(2, "TEST-P16", [a], position="后仓", condition="直流", source="现场核对")
    third = {**second, "line": 4, "source": "厂商手册"}
    other = row(5, "TEST-FAN", [b], position="机框顶部", condition="标准机箱", source="维修记录")
    op = command("import", 1, modelId=mid, rows=[first, second, {**second, "line": 3}, third, other])
    expected = {"added": 2, "evidenceAdded": 2, "pending": 0, "skipped": 1, "revision": 2}
    assert submit(client, h, op) == expected
    assert submit(client, h, op) == expected
    repeat_rows = [
        {**first, "rawPn": "ＴＥＳＴ－Ｐ１６"},
        row(9, "TEST-P16", [a], position="", condition="", source=""),
    ]
    assert submit(client, h, command("import", 2, modelId=mid, rows=repeat_rows)) == {
        "added": 0,
        "pending": 0,
        "skipped": 2,
        "revision": 2,
    }
    service = {"Authorization": "Bearer " + TOKEN}
    url = "/api/integrations/model-parts/v2/catalog"
    assert client.get(url, headers=h).status_code == 401
    native = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    shared = client.get(url, headers=service)
    assert shared.status_code == 200 and shared.headers["cache-control"] == "no-store"
    assert native == shared.json() and native["version"] == 2

    def detail(line):
        return {k: line[k] for k in ("position", "condition", "source")} | {
            "status": "confirmed",
            "rawPns": [line["rawPn"]],
        }

    by_part = {m["partId"]: m for m in native["members"]}
    assert by_part[a]["evidence"] == [detail(first), detail(second), detail(third)]
    assert set(by_part[a]) == {"modelId", "partId", "membershipVersion", "evidence"}
    left = db.get(DimPart, int(a))
    left.status, left.merged_into_id = "merged", int(b)
    db.commit()
    merged = client.get(url, headers=service).json()["members"]
    assert [m["partId"] for m in merged] == [b]
    assert merged[0]["evidence"] == [detail(first), detail(second), detail(third), detail(other)]
    legacy = client.get(EXPORT, headers=service).json()["members"][0]
    assert set(legacy) == {
        "modelId",
        "partId",
        "membershipVersion",
        "rawPns",
        "position",
        "condition",
        "source",
    }
    assert {k: legacy[k] for k in ("rawPns", "position", "condition", "source")} in [
        {k: e[k] for k in ("rawPns", "position", "condition", "source")} for e in merged[0]["evidence"]
    ]
    left.status, left.merged_into_id = "active", None
    db.commit()
    after = client.get(url, headers=service).json()["members"]
    assert {m["partId"]: m["evidence"] for m in after} == {a: by_part[a]["evidence"], b: [detail(other)]}
    submit(
        client,
        h,
        command(
            "remove", 2, modelId=mid, partId=a, expectedMembershipVersion=by_part[a]["membershipVersion"]
        ),
    )
    audit = db.scalar(select(MachineModelCommand).where(MachineModelCommand.action == "remove"))
    assert audit.before["members"][0]["evidence"] == by_part[a]["evidence"]


def test_resolve_rejects_lost_candidates_and_can_reopen_as_manual_choice(setup, db):
    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "现场号", [])]))
    alias = PartAlias(pn_raw="现场号", pn_std="TEST-P16", part_id=int(a), status="active")
    db.add(alias)
    db.commit()
    pending = client.get(URL + "/catalog", headers=h).json()["catalog"]["pending"][0]
    assert pending["candidateIds"] == [a]
    op = command("resolve", 2, pendingId=pending["id"], partId=a, source="手册")
    alias.status = "rejected"
    db.commit()
    stale = client.post(URL + "/commands", headers=h, json={**op, "expectedCandidateIds": [a]})
    assert stale.status_code == 409
    missing = client.post(URL + "/commands", headers=h, json=op)
    assert missing.status_code == 409
    refresh = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert refresh["revision"] == 2 and not refresh["members"] and refresh["pending"][0]["candidateIds"] == []
    reviewed = {**op, "expectedCandidateIds": []}
    receipt = submit(client, h, reviewed)
    assert receipt["revision"] == 3 and submit(client, h, reviewed) == receipt
    assert client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]["members"][0]["evidence"] == [
        {
            "rawPns": ["现场号"],
            "condition": "1600W配置",
            "position": "电源仓",
            "source": "合成料表 V1 / 手册",
            "status": "confirmed",
        }
    ]


def test_import_safely_skips_oversized_and_compact_rows_and_preserves_legacy_receipts(setup, db):
    from app.models.model_parts import MachineModelCommand

    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    ignored = row(2, "TEST-P16", [], ignore=True, reviewDecision=None)
    oversized = row(3, "不入库", [], ignore=True, condition="长" * 513, source="表" * 2049)
    op = command(
        "import",
        1,
        modelId=mid,
        rows=[row(1, "TEST-P16", [a]), ignored, oversized, {"line": 4, "ignore": True}],
    )
    assert submit(client, h, op) == {"added": 1, "pending": 0, "skipped": 3, "revision": 2}
    assert submit(client, h, op)["revision"] == 2
    receipt = db.scalar(select(MachineModelCommand).where(MachineModelCommand.action == "import"))
    assert receipt.command["rows"][1] == ignored
    assert receipt.command["rows"][2:] == [{"line": 3, "ignore": True}, {"line": 4, "ignore": True}]
    changed = dict(ignored)
    del changed["reviewDecision"]
    assert (
        client.post(
            URL + "/commands", headers=h, json={**op, "rows": [op["rows"][0], changed, *op["rows"][2:]]}
        ).status_code
        == 409
    )
    invalid = command("import", 2, modelId=mid, rows=[{**oversized, "ignore": False}])
    assert client.post(URL + "/commands", headers=h, json=invalid).status_code == 422


def test_pre_upgrade_resolve_receipt_can_be_replayed_without_a_candidate_baseline(setup, db):
    from app.models.model_parts import MachineModelCommand

    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    submit(client, h, command("import", 1, modelId=mid, rows=[row(1, "现场号", [])]))
    pending = client.get(URL + "/catalog", headers=h).json()["catalog"]["pending"][0]
    old = command("resolve", 2, pendingId=pending["id"], partId=a, source="手册")
    submit(client, h, {**old, "expectedCandidateIds": []})
    audit = db.get(MachineModelCommand, UUID(old["requestId"]))
    audit.command, audit.result = old, {"revision": 3}
    audit.fingerprint = hashlib.sha256(
        json.dumps(old, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    db.commit()
    assert submit(client, h, old) == {"revision": 3}
    assert client.post(URL + "/commands", headers=h, json={**old, "source": "不同依据"}).status_code == 409


def test_unverified_legacy_member_is_preserved_separately_when_evidence_is_added(setup, db):
    from app.models.model_parts import MachineModelMember

    client, h, (a, _) = setup
    mid = submit(client, h, command("create", 0, brand="H3C", name="6900 G3"))["modelId"]
    db.add(
        MachineModelMember(
            model_id=int(mid),
            part_id=int(a),
            raw_pns=["原号 A", "原号 B"],
            position="前仓 / 后仓",
            condition="配置 1 / 配置 2",
            source="维修手册 / 表格",
        )
    )
    db.commit()
    unknown = {
        "rawPns": ["原号 A", "原号 B"],
        "position": "前仓 / 后仓",
        "condition": "配置 1 / 配置 2",
        "source": "维修手册 / 表格",
        "status": "needs_review",
    }
    assert client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]["members"][0]["evidence"] == [
        unknown
    ]
    legacy = client.get(URL + "/catalog", headers=h).json()["catalog"]["members"][0]
    assert legacy["rawPns"] == [] and not any(legacy[k] for k in ("position", "condition", "source"))
    revised = row(3, "原号 B", [], position="后仓", condition="配置 2", source="表格")
    op = command(
        "import",
        1,
        modelId=mid,
        rows=[
            row(1, "TEST-P16", [a], source="独立核实"),
            row(2, "原号 B", [], position="", condition="", source=""),
            revised,
        ],
    )
    assert submit(client, h, op) == {
        "revision": 2,
        "added": 0,
        "evidenceAdded": 1,
        "pending": 1,
        "skipped": 1,
    }
    view = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    [pending] = view["pending"]
    assert pending["rawPn"] == "原号 B" and pending["candidateIds"] == []
    details = view["members"][0]["evidence"]
    assert details == [
        unknown,
        {
            "rawPns": ["TEST-P16"],
            "position": "电源仓",
            "condition": "1600W配置",
            "source": "独立核实",
            "status": "confirmed",
        },
    ]
    legacy = client.get(URL + "/catalog", headers=h).json()["catalog"]["members"][0]
    assert {k: legacy[k] for k in ("rawPns", "position", "condition", "source")} == {
        k: details[1][k] for k in ("rawPns", "position", "condition", "source")
    }
    submit(
        client,
        h,
        command("resolve", 2, pendingId=pending["id"], partId=a, expectedCandidateIds=[], source="表格"),
    )
    reviewed = client.get(URL + "/catalog?v=2", headers=h).json()["catalog"]
    assert not reviewed["pending"]
    assert reviewed["members"][0]["evidence"] == [
        *details,
        {
            "rawPns": ["原号 B"],
            "position": "后仓",
            "condition": "配置 2",
            "source": "表格",
            "status": "confirmed",
        },
    ]


def test_workbook_preview_and_export_through_native_routes(setup, monkeypatch):
    import io

    from openpyxl import Workbook, load_workbook

    client, editor, (pid, _) = setup
    reader = headers('readonly', 'catalog-reader')
    first = submit(client, editor, command('create', 0, brand='LAB', name='文档机型', aliases=[]))
    mid = first['modelId']
    submit(client, editor, command('import', 1, modelId=mid, rows=[row(1, 'LAB-16', [pid], partId=pid)]))
    path = URL + '/export'
    selection = {'expectedRevision':2, 'modelIds':[mid], 'includeImages':False}
    assert client.post(path, json=selection).status_code == 401
    # 库存调用会话仍可走旧目录接口，主数据导出不能依赖它。
    with monkeypatch.context() as patch:
        patch.setattr("app.services.model_parts_stock._endpoint", lambda *_: pytest.fail("queried stock"))
        response = client.post(path, json=selection, headers=reader)
        line = {
            "partId": pid, "position": "电源仓", "condition": "1600W配置",
            "quantity": 2, "unitPriceCents": 12345,
        }
        configured = client.post(path, json={**selection, "composition": [line]}, headers=reader)
        assert configured.status_code == 200
        config = load_workbook(io.BytesIO(configured.content))
        assert config.sheetnames == ["整机配置"] and config.active["H4"].value == 246.90
        outdated = dict(line, condition="未确认配置")
        assert client.post(path, json={**selection, "composition": [outdated]}, headers=reader).status_code == 409
    assert response.status_code == 200, response.text[:200] if not response.is_success else ''
    book = load_workbook(io.BytesIO(response.content))
    assert book.sheetnames == ['备件清单', '适用明细', '待核对']
    assert book['备件清单']['A2'].value == 'TEST-P16'
    assert book['备件清单']['G2'].value == '电源'
    assert book['备件清单']['H2'].value is None
    assert client.post(path, json=dict(selection,expectedRevision=1),headers=reader).status_code == 409
    wb = Workbook()
    wb.active.append(['PN', '安装位置'])
    wb.active.append(['0007', '前槽'])
    source = io.BytesIO()
    wb.save(source)
    data = {'file': ('源清单.xlsx', source.getvalue())}
    path = URL + '/import-preview'
    assert client.post(path, files=data, headers=reader).status_code == 403
    assert '0007\t前槽' in client.post(path, files=data, headers=editor).json()['text']
    assert client.get(URL + '/catalog?v=3',headers=reader).json()['catalog']['revision'] == 2


def test_master_catalog_is_independent_of_stock_and_preserves_reader_permissions(setup, monkeypatch):
    client, editor, (part_id, _) = setup
    path = URL + "/master-catalog"
    monkeypatch.setattr("app.api.model_parts.enrich_model_parts_stock", lambda *_: pytest.fail("queried stock"))
    assert client.get(path).status_code == 401
    assert client.get(path, headers=headers("readonly", "catalog-hidden", read=False)).status_code == 403
    machine = submit(client, editor, command("create", 0, brand="LAB", name="服务器", aliases=[]))
    submit(client, editor, command("import", 1, modelId=machine["modelId"], rows=[row(1, "TEST-P16", [part_id])]))
    response = client.get(path, headers=editor)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    view = response.json()
    assert set(view) == {"catalog", "canMaintain", "maintenanceUrl"} and view["canMaintain"] is True
    assert view["catalog"]["members"][0]["evidence"][0]["position"] == "电源仓"
    assert set(view["catalog"]["parts"][0]) == {
        "id", "pn", "name", "category", "majorCategory", "specs", "aliases"
    }
    assert view["catalog"]["parts"][0]["majorCategory"] == "电源"
    assert view["catalog"]["members"][0]["groupName"] is None
    assert client.get(path, headers=headers("readonly", "catalog-reader")).json()["canMaintain"] is False
