"""管理命令跨真实 PostgreSQL 事务的读回、保护与幂等契约。"""

from tests import test_model_parts as pool_cases
from tests.test_model_parts import URL, command, headers, row, submit

setup = pool_cases.setup


def test_archive_restore_rename_preserve_pool_and_projection(setup):
    client, auth, (part_id, _) = setup
    model = submit(
        client, auth, command("create", 0, brand="H3C", name="Old", aliases=["Alias"])
    )["modelId"]
    submit(
        client,
        auth,
        command(
            "import",
            1,
            modelId=model,
            rows=[row(1, "LAB-16", [part_id]), row(2, "not-mapped", [])],
        ),
    )
    submit(client, auth, command("rename", 2, modelId=model, name="New"))
    payload = command("archive", 3, modelId=model)
    assert submit(client, auth, payload) == submit(client, auth, payload)
    for version in (1, 2, 3):
        snap = client.get(URL + f"/catalog?v={version}", headers=auth).json()["catalog"]
        assert not any(snap[k] for k in ("models", "parts", "members", "pending"))
    assert (
        client.post(
            URL + "/commands",
            headers=auth,
            json=command(
                "import", 4, modelId=model, rows=[row(3, "LAB-16", [part_id])]
            ),
        ).status_code
        == 409
    )
    submit(client, auth, command("restore", 4, modelId=model))
    snap = client.get(URL + "/catalog?v=3", headers=auth).json()["catalog"]
    assert snap["models"][0]["name"] == "New" and set(snap["models"][0]["aliases"]) == {
        "Alias",
        "Old",
    }
    assert (
        snap["members"][0]["partId"] == part_id
        and snap["pending"][0]["rawPn"] == "not-mapped"
    )
    assert (
        client.get(
            URL + "/history", headers=headers("readonly", "catalog-reader")
        ).status_code
        == 403
    )


def directory(client, auth):
    return client.get(URL + "/catalog?v=3", headers=auth).json()["catalog"]


def item(member):
    return {
        "partId": member["partId"],
        "expectedMembershipVersion": member["membershipVersion"],
    }


def test_copy_pending_edit_details_confirm_and_split_persist(setup):
    client, auth, (pid, _) = setup
    source = submit(client, auth, command("create", 0, brand="H3C", name="原池"))[
        "modelId"
    ]
    submit(
        client,
        auth,
        command("import", 1, modelId=source, rows=[row(1, "LAB-16", [pid])]),
    )
    (member,) = directory(client, auth)["members"]
    evidences = [
        {**entry, "position": "后仓", "condition": "配置 B"}
        for entry in member["evidence"]
    ]
    submit(
        client,
        auth,
        command(
            "annotate",
            2,
            modelId=source,
            **item(member),
            note="备件说明",
            quantity=2,
            evidence=evidences,
        ),
    )
    clone = submit(
        client,
        auth,
        command("copy", 3, modelId=source, brand="H3C", name="B", items=[item(member)]),
    )["modelId"]
    snap = directory(client, auth)
    (original,) = snap["members"]
    assert original["quantity"] == 2 and original["evidence"][0]["position"] == "后仓"
    (pending,) = snap["pending"]
    assert pending["modelId"] == clone and pending["candidateIds"] == [pid]
    submit(
        client,
        auth,
        command(
            "resolve",
            4,
            pendingId=pending["id"],
            partId=pid,
            expectedCandidateIds=[pid],
            source="复核报告",
        ),
    )
    (copied,) = [m for m in directory(client, auth)["members"] if m["modelId"] == clone]
    assert copied["quantity"] == 2 and copied["note"] == "备件说明"
    assert (
        copied["evidence"][0]["rawPns"] == ["LAB-16"]
        and "复核报告" in copied["evidence"][0]["source"]
    )
    split = submit(
        client,
        auth,
        command("split", 5, modelId=clone, brand="H3C", name="C", items=[item(copied)]),
    )["modelId"]
    assert {m["modelId"] for m in directory(client, auth)["members"]} == {source, split}
    history = client.get(URL + "/history", headers=auth).json()["items"]
    assert next(h for h in history if h["action"] == "import")["partIds"] == [pid]
    assert history[0]["partIds"] == [pid]
    assert history[0]["action"] == "split" and history[0]["actor"] == "catalog-editor"


def test_merge_duplicate_pn_pending_source_and_conflicts_are_atomic(setup):
    client, auth, (pid, _) = setup
    left, right = [
        submit(client, auth, command("create", rev, brand="H3C", name=name))["modelId"]
        for rev, name in enumerate(("L", "R"))
    ]
    for rev, (mid, src) in enumerate(((left, "左库清单"), (right, "右库清单")), 2):
        submit(
            client,
            auth,
            command(
                "import",
                rev,
                modelId=mid,
                rows=[
                    row(1, "LAB-16", [pid], source=src),
                    row(2, "未知现场号", [], source=src),
                ],
            ),
        )
    left_member, right_member = directory(client, auth)["members"]
    submit(
        client,
        auth,
        command(
            "annotate", 4, modelId=left, **item(left_member), quantity=1, note="左侧"
        ),
    )
    submit(
        client,
        auth,
        command(
            "annotate", 5, modelId=right, **item(right_member), quantity=2, note="右侧"
        ),
    )
    merge = command("merge", 6, modelId=left, targetModelId=right)
    assert submit(client, auth, merge) == submit(client, auth, merge)
    snap = directory(client, auth)
    (member,) = snap["members"]
    assert [m["id"] for m in snap["models"]] == [right]
    assert {d["source"] for d in member["evidence"]} == {"左库清单", "右库清单"}
    assert member["quantity"] is None and {"左侧", "右侧"} == set(
        member["note"].splitlines()
    )
    assert {p["source"] for p in snap["pending"]} == {"左库清单", "右库清单"} and all(
        p["modelId"] == right for p in snap["pending"]
    )
    history = client.get(URL + "/history", headers=auth).json()["items"]
    assert history[0]["action"] == "merge" and history[0]["partIds"] == [pid]
    assert client.get(URL + "/archives", headers=auth).json()["items"] == []
    assert (
        client.post(
            URL + "/commands", headers=auth, json=command("restore", 7, modelId=left)
        ).status_code
        == 409
    )


def test_batch_move_checks_whole_selection_and_repeat_removal(setup):
    client, auth, (a, b) = setup
    left, right = [
        submit(client, auth, command("create", rev, brand="H3C", name=name))["modelId"]
        for rev, name in enumerate(("L", "R"))
    ]
    submit(
        client,
        auth,
        command(
            "import",
            2,
            modelId=left,
            rows=[row(1, "LAB-16", [a]), row(2, "TEST-FAN", [b])],
        ),
    )
    rows = [item(m) for m in directory(client, auth)["members"]]
    altered = [{**rows[0]}, {**rows[1], "expectedMembershipVersion": "0" * 64}]

    def transfer(rev, mode, items):
        return command(
            "transfer", rev, mode=mode, modelId=left, targetModelId=right, items=items
        )

    assert (
        client.post(
            URL + "/commands", headers=auth, json=transfer(3, "move", altered)
        ).status_code
        == 409
    )
    assert len(directory(client, auth)["members"]) == 2
    submit(client, auth, transfer(3, "add", rows))
    assert len(directory(client, auth)["members"]) == 4
    submit(client, auth, transfer(4, "move", rows))
    only_right = directory(client, auth)["members"]
    assert {m["modelId"] for m in only_right} == {right}
    cmd = command(
        "transfer", 5, mode="remove", modelId=right, items=[item(m) for m in only_right]
    )
    assert submit(client, auth, cmd) == submit(client, auth, cmd)
    assert directory(client, auth)["members"] == []


def test_editing_note_keeps_individual_quantities_and_copied_approval_tracks_chosen_pn(
    setup, db
):
    from app.models.dimensions import DimPart

    client, auth, (a, b) = setup
    mid = submit(client, auth, command("create", 0, brand="LAB", name="原池"))[
        "modelId"
    ]
    submit(
        client,
        auth,
        command(
            "import",
            1,
            modelId=mid,
            rows=[row(1, "LAB-16", [a]), row(2, "TEST-FAN", [b])],
        ),
    )
    original = {r["partId"]: r for r in directory(client, auth)["members"]}
    for revision, pid, count in [(2, a, 2), (3, b, 4)]:
        submit(
            client,
            auth,
            command(
                "annotate",
                revision,
                modelId=mid,
                **item(original[pid]),
                quantity=count,
                note="",
            ),
        )
    dest = submit(
        client,
        auth,
        command(
            "copy", 4, modelId=mid, brand="LAB", name="新池", items=[item(original[a])]
        ),
    )["modelId"]
    first = db.get(DimPart, int(a))
    first.status, first.merged_into_id = "merged", int(b)
    db.commit()
    state = directory(client, auth)
    merged = state["members"][0]
    assert merged["quantity"] is None
    submit(
        client,
        auth,
        command(
            "annotate", 5, modelId=mid, **item(merged), quantity=None, note="更新备注"
        ),
    )
    pending = state["pending"][0]
    assert pending["candidateIds"] == [b]
    submit(
        client,
        auth,
        command(
            "resolve",
            6,
            pendingId=pending["id"],
            partId=b,
            expectedCandidateIds=[b],
            source="已核对",
        ),
    )
    first.status, first.merged_into_id = "active", None
    db.commit()
    state = directory(client, auth)
    assert {
        r["partId"]: r["quantity"] for r in state["members"] if r["modelId"] == mid
    } == {a: 2, b: 4}
    assert [
        (r["partId"], r["quantity"]) for r in state["members"] if r["modelId"] == dest
    ] == [(b, 2)]


def test_quantity_and_evidence_edits_preserve_long_merged_notes(setup):
    client, auth, (pid, _) = setup
    left, right = [
        submit(client, auth, command("create", rev, brand="LAB", name=name))["modelId"]
        for rev, name in enumerate(("来源", "保留"))
    ]
    for rev, mid in enumerate((left, right), 2):
        submit(
            client,
            auth,
            command("import", rev, modelId=mid, rows=[row(1, "LAB-16", [pid])]),
        )
    for rev, (member, text) in enumerate(
        zip(directory(client, auth)["members"], ("甲", "乙")), 4
    ):
        submit(
            client,
            auth,
            command(
                "annotate",
                rev,
                modelId=member["modelId"],
                **item(member),
                quantity=2,
                note=text * 1100,
            ),
        )
    submit(client, auth, command("merge", 6, modelId=left, targetModelId=right))
    (member,) = directory(client, auth)["members"]
    assert len(member["note"]) == 2201
    edits = [{**record, "position": "后仓"} for record in member["evidence"]]
    payload = command(
        "annotate", 7, modelId=right, **item(member), quantity=3, evidence=edits
    )
    submit(client, auth, payload)
    (updated,) = directory(client, auth)["members"]
    assert updated["note"] == member["note"] and updated["quantity"] == 3
    assert all(record["position"] == "后仓" for record in updated["evidence"])
    payload = command(
        "annotate", 8, modelId=right, **item(updated), quantity=3, note="超" * 2049
    )
    assert client.post(URL + "/commands", headers=auth, json=payload).status_code == 422
