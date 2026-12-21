"""机型内自定义组经 ITSP 命令维护，两端读取同一份归属。"""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from time import monotonic, sleep

import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models.dimensions import DimPart
from app.models.model_parts import MachineModelMember
from app.models.system import SysUser
from app.services import master_recompute, merge
from tests import test_model_parts as pool_cases
from tests.test_model_parts import EXPORT, TOKEN, URL, command, headers, row, submit
from tests.test_model_pool_management import item

setup = pool_cases.setup


def master(client, auth):
    response = client.get(URL + "/master-catalog", headers=auth)
    assert response.status_code == 200
    return response.json()["catalog"]


@pytest.fixture()
def pool(setup):
    client, auth, (power, fan) = setup
    model = submit(client, auth, command("create", 0, brand="LAB", name="机型一"))[
        "modelId"
    ]
    submit(
        client,
        auth,
        command(
            "import",
            1,
            modelId=model,
            rows=[
                row(1, "LAB-16", [power]),
                row(2, "TEST-FAN", [fan], position="散热仓"),
            ],
        ),
    )
    return client, auth, model, [item(m) for m in master(client, auth)["members"]]


def test_mixed_group_is_local_to_one_model_and_reset_keeps_evidence(pool):
    client, auth, model, items = pool
    other = submit(client, auth, command("create", 2, brand="LAB", name="机型二"))[
        "modelId"
    ]
    submit(
        client,
        auth,
        command(
            "transfer",
            3,
            modelId=model,
            items=items,
            targetModelId=other,
            mode="add",
        ),
    )
    before = master(client, auth)
    group = command("group", 4, modelId=model, items=items, groupName="　机箱附件  ")
    assert (
        submit(client, auth, group)
        == submit(client, auth, group)
        == {"modelId": model, "revision": 5}
    )
    after = master(client, auth)
    assert after["parts"] == before["parts"]
    assert after["members"] == [
        {**m, "groupName": "机箱附件" if m["modelId"] == model else None}
        for m in before["members"]
    ]
    submit(
        client, auth, command("group", 5, modelId=model, items=items, groupName=None)
    )
    assert master(client, auth) == {**before, "revision": 6}


def test_groups_are_opt_in_for_shop_and_preserve_original_categories(pool, db):
    client, auth, model, items = pool
    power = db.get(DimPart, int(items[0]["partId"]))
    power.category_minor = "冗余电源"
    db.commit()
    submit(
        client,
        auth,
        command("group", 2, modelId=model, items=items[:1], groupName="后部"),
    )
    token = {"Authorization": "Bearer " + TOKEN}
    for version in (1, 2, 3):
        path = EXPORT.replace("v1", f"v{version}")
        legacy = client.get(path, headers=token).json()
        assert all("majorCategory" not in p for p in legacy["parts"])
        assert all("groupName" not in m for m in legacy["members"])
        assert client.get(path + "?groups=false", headers=token).json() == legacy
        assert (
            client.get(URL + f"/catalog?v={version}", headers=auth).json()["catalog"]
            == legacy
        )
        if version < 3:
            assert client.get(path + "?groups=true", headers=token).json() == legacy
    assert client.get(path + "?groups=true", headers=auth).status_code == 401
    enhanced = client.get(path + "?groups=true", headers=token).json()
    assert {
        p["pn"]: (p["majorCategory"], p["category"]) for p in enhanced["parts"]
    } == {
        "TEST-P16": ("电源", "冗余电源"),
        "TEST-FAN": ("未分类", "未分类"),
    }
    assert [m["groupName"] for m in enhanced["members"]] == ["后部", None]
    for part in enhanced["parts"]:
        assert part.pop("good") is None and part.pop("bad") is None
    assert master(client, auth) == enhanced


def test_group_name_is_explicit_and_single_line(pool):
    client, auth, model, items = pool
    base = command("group", 2, modelId=model, items=items)
    assert client.post(URL + "/commands", headers=auth, json=base).status_code == 422
    for invalid in (
        "",
        " \u3000",
        "超" * 65,
        "接\n口",
        "后部\r",
        "\t前排",
        "盘\u0085位",
        "间\u2028隔",
        "A\ufffe",
        "B\uffff",
        "\u200b\u200d",
        "\ufeff\u0300 ",
        2,
    ):
        response = client.post(
            URL + "/commands", headers=auth, json={**base, "groupName": invalid}
        )
        assert response.status_code == 422, repr(invalid)
    name = "👩‍💻" + "组" * 61
    submit(client, auth, {**base, "groupName": "\ufeff  " + name + "  "})
    assert all(m["groupName"] == name for m in master(client, auth)["members"])


def test_blank_classification_uses_visible_fallback_in_both_catalogs(pool, db):
    client, auth, _, items = pool
    first, second = [db.get(DimPart, int(m["partId"])) for m in items]
    first.category_major, first.category_minor = "\u3000", " 备用电源 "
    second.category_major, second.category_minor = "\ufeff", " "
    db.commit()
    snapshot = master(client, auth)
    assert {
        p["pn"]: (p["majorCategory"], p["category"]) for p in snapshot["parts"]
    } == {
        "TEST-P16": ("备用电源", "备用电源"),
        "TEST-FAN": ("未分类", "未分类"),
    }
    path = EXPORT.replace("v1", "v3") + "?groups=true"
    other = client.get(path, headers={"Authorization": "Bearer " + TOKEN}).json()
    assert [p["majorCategory"] for p in other["parts"]] == [
        p["majorCategory"] for p in snapshot["parts"]
    ]


def test_filtered_export_rechecks_identity_and_category_without_revision_change(
    pool, db
):
    client, auth, model, items = pool
    submit(
        client, auth, command("group", 2, modelId=model, items=items, groupName="组合")
    )
    first, second = [db.get(DimPart, int(m["partId"])) for m in items]
    key = {
        "modelId": model,
        "partId": items[0]["partId"],
        "membershipVersion": items[0]["expectedMembershipVersion"],
        "groupName": "组合",
        "category": "电源",
        "majorCategory": "电源",
    }
    path = URL + "/export"
    request = {"expectedRevision": 3, "modelIds": [model], "memberKeys": [key]}
    assert client.post(path, headers=auth, json=request).status_code == 200
    first.category_major = "供电"
    db.commit()
    assert client.post(path, headers=auth, json=request).status_code == 409
    first.category_major = "电源"
    second.status, second.merged_into_id = "merged", first.id
    db.commit()
    assert master(client, auth)["revision"] == 3
    assert client.post(path, headers=auth, json=request).status_code == 409
    key["membershipVersion"] = master(client, auth)["members"][0]["membershipVersion"]
    assert client.post(path, headers=auth, json=request).status_code == 200


def test_concurrent_groups_commit_one_assignment_for_the_whole_selection(pool, db):
    client, auth, model, items = pool
    second = "other-editor"
    db.add(
        SysUser(
            username=second,
            role="purchaser",
            password_hash="unused",
            permissions={"page_parts": True, "page_master_data": True},
        )
    )
    db.commit()
    accounts = [auth, headers("purchaser", second, write=True)]
    names = ["前部", "后部"]
    commands = [
        command("group", 2, modelId=model, items=items, groupName=n) for n in names
    ]
    path = URL + "/commands"
    with ThreadPoolExecutor(2) as workers:
        replies = [
            workers.submit(client.post, path, headers=h, json=c)
            for h, c in zip(accounts, commands)
        ]
        statuses = [reply.result(timeout=4).status_code for reply in replies]
    assert sorted(statuses) == [200, 409]
    winner = statuses.index(200)
    # 另一位有维护权限的员工也不能用相同的请求编号取回原回执。
    replay = client.post(path, headers=accounts[1 - winner], json=commands[winner])
    assert replay.status_code == 409
    snap = master(client, auth)
    assert snap["revision"] == 3
    assert [m["groupName"] for m in snap["members"]] == [names[winner]] * 2
    history = client.get(URL + "/history", headers=auth).json()["items"]
    assert [h["actor"] for h in history if h["action"] == "group"] == [
        ["catalog-editor", second][winner]
    ]


def test_simultaneous_retries_return_one_receipt_and_one_history_entry(pool):
    client, auth, model, items = pool
    cmd = command("group", 2, modelId=model, items=items, groupName="重复确认")
    with ThreadPoolExecutor(2) as workers:
        replies = [workers.submit(submit, client, auth, cmd) for _ in range(2)]
        assert [reply.result(timeout=4) for reply in replies] == [
            {"modelId": model, "revision": 3}
        ] * 2
    history = client.get(URL + "/history", headers=auth).json()["items"]
    assert [entry["id"] for entry in history if entry["action"] == "group"] == [
        cmd["requestId"]
    ]
    assert master(client, auth)["revision"] == 3


def test_group_and_removal_cannot_both_commit_from_same_preview(pool):
    client, auth, model, items = pool
    group = command("group", 2, modelId=model, items=items, groupName="整组")
    remove = command("transfer", 2, modelId=model, items=items[:1], mode="remove")
    with ThreadPoolExecutor(2) as workers:
        replies = [
            workers.submit(client.post, URL + "/commands", headers=auth, json=cmd)
            for cmd in [group, remove]
        ]
        statuses = [reply.result(timeout=4).status_code for reply in replies]
    assert sorted(statuses) == [200, 409]
    snapshot = master(client, auth)
    assert snapshot["revision"] == 3
    if statuses[0] == 200:
        assert [m["groupName"] for m in snapshot["members"]] == ["整组", "整组"]
    else:
        (remaining,) = snapshot["members"]
        assert (
            remaining["partId"] == items[1]["partId"] and remaining["groupName"] is None
        )


def test_group_batch_limit_preserves_unselected_member_and_rejects_oversize(pool, db):
    client, auth, model, _ = pool
    parts = [DimPart(pn_std=f"GROUP-LIMIT-{i}") for i in range(999)]
    db.add_all(parts)
    db.flush()
    rows = [row(i, p.pn_std, [str(p.id)]) for i, p in enumerate(parts, 1)]
    db.commit()
    submit(client, auth, command("import", 2, modelId=model, rows=rows))
    items = [item(m) for m in master(client, auth)["members"]]
    assert len(items) == 1001
    cmd = command("group", 3, modelId=model, items=items, groupName="件" * 64)
    response = client.post(URL + "/commands", headers=auth, json=cmd)
    assert response.status_code == 422
    assert submit(client, auth, {**cmd, "items": items[:1000]})["revision"] == 4
    result = master(client, auth)
    assert [m["groupName"] for m in result["members"]] == ["件" * 64] * 1000 + [None]


def test_group_locks_selected_origins_without_blocking_unrelated_identity(pool, db):
    client, auth, model, items = pool
    first, other = [int(i["partId"]) for i in items]
    db.execute(select(DimPart).where(DimPart.id == other).with_for_update())
    try:
        submit(
            client,
            auth,
            command("group", 2, modelId=model, items=items[:1], groupName="单项"),
        )
    finally:
        db.rollback()

    # 同一条未选中的原始数据并入已选 PN 后，必须纳入锁和版本检查。
    source = db.get(DimPart, other)
    source.status, source.merged_into_id = "merged", first
    db.commit()
    (merged,) = master(client, auth)["members"]
    cmd = command("group", 3, modelId=model, items=[item(merged)], groupName="合并后")
    db.execute(select(DimPart).where(DimPart.id == other).with_for_update())
    try:
        response = client.post(URL + "/commands", headers=auth, json=cmd)
        assert response.status_code == 423
    finally:
        db.rollback()
    assert submit(client, auth, cmd)["revision"] == 4


@pytest.mark.parametrize("resource", ["directory", "identity", "member", "editor"])
def test_busy_command_releases_locks_and_can_retry_without_partial_writes(
    pool, db, resource
):
    client, auth, model, items = pool
    cmd = command("group", 2, modelId=model, items=items, groupName="测试组")
    pid = int(items[-1]["partId"])
    if resource == "directory":
        db.execute(text("SELECT pg_advisory_xact_lock(1297108815, 76)"))
    elif resource == "identity":
        db.execute(select(DimPart).where(DimPart.id == pid).with_for_update())
    elif resource == "editor":
        db.execute(
            select(SysUser)
            .where(SysUser.username == "catalog-editor")
            .with_for_update()
        )
    else:
        db.execute(
            select(MachineModelMember)
            .where(MachineModelMember.part_id == pid)
            .with_for_update()
        )
    with ThreadPoolExecutor(1) as workers:
        future = workers.submit(client.post, URL + "/commands", headers=auth, json=cmd)
        try:
            # 读者仍然可以看到上一次完整的快照，写入无需等到 HTTP 层的 30 秒超时。
            assert master(client, auth)["revision"] == 2
            response = future.result(timeout=4)
            assert response.status_code == 423
            assert "稍后重试" in response.json()["detail"]
            assert all(m["groupName"] is None for m in master(client, auth)["members"])
            assert all(
                h["id"] != cmd["requestId"]
                for h in client.get(URL + "/history", headers=auth).json()["items"]
            )
        finally:
            db.rollback()
    assert submit(client, auth, cmd)["revision"] == 3
    assert [m["groupName"] for m in master(client, auth)["members"]] == ["测试组"] * 2


@pytest.mark.parametrize("change", ["permissions", "token_version"])
def test_group_rechecks_editor_if_permission_revoked_while_waiting(pool, db, change):
    client, auth, model, items = pool
    cmd = command("group", 2, modelId=model, items=items, groupName="旧权限")
    db.execute(text("SELECT pg_advisory_xact_lock(1297108815, 76)"))
    with ThreadPoolExecutor(1) as workers:
        future = workers.submit(client.post, URL + "/commands", headers=auth, json=cmd)
        try:
            deadline = monotonic() + 3
            while not db.scalar(
                text(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                    "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                )
            ):
                assert monotonic() < deadline, "未观察到清单写入请求等待目录锁"
                sleep(0.01)
            with SessionLocal() as revoke:
                actor = revoke.scalar(
                    select(SysUser).where(SysUser.username == "catalog-editor")
                )
                if change == "permissions":
                    actor.permissions = {"page_parts": True, "page_master_data": False}
                else:
                    actor.token_version += 1
                revoke.commit()
        finally:
            db.rollback()
        assert future.result(timeout=4).status_code == 403
    assert master(client, headers("readonly", "catalog-reader"))["revision"] == 2


def test_group_change_invalidates_old_export_and_is_visible_in_refreshed_workbook(pool):
    client, auth, model, items = pool
    reader = headers("readonly", "catalog-reader")
    submit(
        client,
        auth,
        command("group", 2, modelId=model, items=items, groupName="机箱附件"),
    )
    request = {
        "expectedRevision": 2,
        "modelIds": [model],
        "partIds": [items[0]["partId"]],
    }
    assert client.post(URL + "/export", headers=reader, json=request).status_code == 409
    request["expectedRevision"] = 3
    response = client.post(URL + "/export", headers=reader, json=request)
    assert response.status_code == 200
    book = load_workbook(BytesIO(response.content))
    header, part = book["备件清单"].values
    assert header[-2:] == ("大类", "自定义组")
    assert part[0] == "TEST-P16" and part[-2:] == ("电源", "机箱附件")


def test_group_is_atomic_and_checks_permissions_versions_and_retries(pool):
    client, auth, model, items = pool
    cmd = command("group", 2, modelId=model, items=items, groupName="前部")
    reader = headers("readonly", "catalog-reader")
    before = master(client, auth)
    path = URL + "/commands"
    assert client.post(path, headers=reader, json=cmd).status_code == 403
    bad = [items[0], {**items[1], "expectedMembershipVersion": "0" * 64}]
    assert (
        client.post(path, headers=auth, json={**cmd, "items": bad}).status_code == 409
    )
    for invalid in ([], [items[0], items[0]]):
        assert (
            client.post(path, headers=auth, json={**cmd, "items": invalid}).status_code
            == 422
        )
    assert master(client, auth) == before
    submit(client, auth, cmd)
    old = command("group", 2, modelId=model, items=items, groupName="后部")
    stale = client.post(path, headers=auth, json=old)
    assert stale.status_code == 409
    assert "刷新清单后重新选择" in stale.json()["detail"]
    assert (
        client.post(path, headers=auth, json={**cmd, "groupName": None}).status_code
        == 409
    )
    same = command("group", 3, modelId=model, items=items, groupName="前部")
    assert submit(client, auth, same)["revision"] == 3
    history = client.get(URL + "/history", headers=auth).json()["items"]
    record = next(h for h in history if h["id"] == cmd["requestId"])
    assert record["action"] == "group" and record["actor"] == "catalog-editor"
    assert record["modelId"] == model and record["partIds"] == [
        i["partId"] for i in items
    ]
    assert all(m["groupName"] == "前部" for m in master(client, reader)["members"])


def test_merged_identity_uses_no_arbitrary_group_and_assignment_updates_all_origins(
    pool, db
):
    client, auth, model, items = pool
    for revision, (part, name) in enumerate(zip(items, ("左侧", "右侧")), 2):
        submit(
            client,
            auth,
            command("group", revision, modelId=model, items=[part], groupName=name),
        )
    source, target = [db.get(DimPart, int(part["partId"])).pn_std for part in items]
    result = merge.merge_parts(db, source, target, None, "catalog-editor")
    assert result["recompute_job"]["status"] == "pending"
    (merged,) = master(client, auth)["members"]
    assert merged["groupName"] is None and len(merged["evidence"]) == 2
    stale = command("group", 4, modelId=model, items=items[1:], groupName="后部")
    assert client.post(URL + "/commands", headers=auth, json=stale).status_code == 409
    submit(
        client,
        auth,
        command("group", 4, modelId=model, items=[item(merged)], groupName="后部"),
    )
    # 分组可在治理重算前提交。撤销合并并完成重算后，两个原始 PN 均保留新组。
    undo = merge.unmerge(db, result["merge_log_id"], "catalog-editor")
    finished = master_recompute.recompute_after_master_write(db, undo)
    assert finished["recompute_job"]["status"] == "succeeded"
    assert [m["groupName"] for m in master(client, auth)["members"]] == ["后部", "后部"]


def test_transfer_preserves_destination_group_and_defaults_new_members_to_auto(pool):
    client, auth, model, items = pool
    submit(
        client, auth, command("group", 2, modelId=model, items=items, groupName="原组")
    )
    other = submit(client, auth, command("create", 3, brand="LAB", name="机型二"))[
        "modelId"
    ]
    submit(
        client,
        auth,
        command(
            "transfer",
            4,
            modelId=model,
            items=items[:1],
            targetModelId=other,
            mode="add",
        ),
    )
    other_item = item(
        next(m for m in master(client, auth)["members"] if m["modelId"] == other)
    )
    submit(
        client,
        auth,
        command("group", 5, modelId=other, items=[other_item], groupName="目标组"),
    )
    submit(
        client,
        auth,
        command(
            "transfer",
            6,
            modelId=model,
            items=items,
            targetModelId=other,
            mode="move",
        ),
    )
    assert [
        (m["modelId"], m["groupName"]) for m in master(client, auth)["members"]
    ] == [
        (other, "目标组"),
        (other, None),
    ]
