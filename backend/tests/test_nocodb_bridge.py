"""真实 PG 的独立 schema 投影：事务、故障重放、列权限和原始行保真。"""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from test_collaboration import imported, quantities
from test_project_ledger import detail

from app.collaboration_models import WorkbookEdit
from app.inventory_models import WorkbookArchive
from app.models import AuditLog, StockTxn
from app.nocodb_bridge_models import NocoSheet
from app.services.nocodb_bridge import bootstrap, refresh_projection, sync_one
from app.services.nocodb_projection import grant_editor, projection_engine, tables


@pytest.fixture
def storage():
    from app.services.storage import MemoryStorage

    return MemoryStorage()


@pytest.fixture
def projection(postgres_database):
    schema = f"projection_{uuid4().hex}"
    yield postgres_database.engine, schema
    with postgres_database.engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


def setup(client, database, projection, actor, rows=None, **kwargs):
    archive, batch, original = imported(client, rows, **kwargs)
    engine, schema = projection
    bootstrap(database.sessions, engine, UUID(archive["id"]), actor, schema=schema)
    with database.sessions() as session:
        mapping = session.scalar(select(NocoSheet).where(NocoSheet.sheet_name == "备件明细"))
    _, stock, target = tables(mapping.table_name, mapping.columns, schema=schema)
    return archive, batch, original, target, stock


def draft(projection, target, row_number, **fields):
    engine, _ = projection
    with engine.begin() as connection:
        connection.execute(
            update(target).where(target.c.source_row_number == row_number).values(**fields)
        )


def get_row(projection, target, row_number):
    with projection[0].connect() as connection:
        return dict(
            connection.execute(select(target).where(target.c.source_row_number == row_number))
            .mappings()
            .one()
        )


def work(database, projection, actor, **kwargs):
    return sync_one(database.sessions, projection[0], actor, schema=projection[1], **kwargs)


def test_seed_preserves_every_cell_and_rebootstrap_keeps_pending_draft(
    login_client, postgres_database, projection, users
):
    archive, _, original, target, stock = setup(
        login_client(), postgres_database, projection, users["admin"].id
    )
    row = get_row(projection, target, 2)
    assert row["c09"] == "=1+1" and row["c13"] == "无表头保留"
    assert row["good_unit"] == 1 and row["synced_pn_id"] is not None
    draft(projection, target, 2, c08="NEW-PN")
    bootstrap(
        postgres_database.sessions,
        projection[0],
        UUID(archive["id"]),
        users["admin"].id,
        schema=projection[1],
    )
    assert get_row(projection, target, 2)["c08"] == "NEW-PN"
    with postgres_database.sessions() as session:
        assert session.get(WorkbookArchive, UUID(archive["id"])).content == original


def test_auto_pn_grade_transfer_and_revert_use_latest_membership(
    login_client, postgres_database, projection, users
):
    client, actor = login_client(), users["admin"].id
    archive, batch, original, target, stock = setup(client, postgres_database, projection, actor)
    before = quantities(postgres_database)
    draft(projection, target, 2, c08="NEW-PN", c06="坏件")
    assert work(postgres_database, projection, actor)
    row = get_row(projection, target, 2)
    assert row["sync_status"] == "synced" and row["bad_unit"] == 1
    assert quantities(postgres_database)["NEW-PN", "bad"] == 1
    assert quantities(postgres_database)["B", "good"] == before["B", "good"] - 1
    assert not work(postgres_database, projection, actor)
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(StockTxn).where(StockTxn.kind.like("reassign_%"))
            )
            == 2
        )
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "workbook.edit"))
        assert audit.actor_id == actor and "自动同步" in audit.detail["reason"]
        assert session.get(WorkbookArchive, UUID(archive["id"])).content == original
    response = client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "撤销合成批次"})
    assert response.status_code == 200, response.text
    refresh_projection(postgres_database.sessions, projection[0], schema=projection[1])
    assert get_row(projection, target, 2)["synced_pn_id"] is None
    assert sum(quantities(postgres_database).values()) == 0


@pytest.mark.parametrize("fields", [{"c04": None, "c08": None}, {"c06": "未知"}])
def test_invalid_edit_keeps_accepted_inventory_and_recovers_after_correction(
    login_client, postgres_database, projection, users, fields
):
    actor = users["admin"].id
    _, _, _, target, _ = setup(login_client(), postgres_database, projection, actor)
    before, row = quantities(postgres_database), get_row(projection, target, 2)
    draft(projection, target, 2, **fields)
    assert work(postgres_database, projection, actor)
    failed = get_row(projection, target, 2)
    assert failed["sync_status"] == "error" and "最后成功" in failed["sync_error"]
    assert failed["synced_pn_id"] == row["synced_pn_id"] and failed["good_unit"] == 1
    assert quantities(postgres_database) == before
    assert not work(postgres_database, projection, actor)
    draft(projection, target, 2, c04="A", c08="B", c06="好件")
    assert work(postgres_database, projection, actor)
    assert get_row(projection, target, 2)["sync_status"] == "synced"


def test_skipped_row_never_becomes_stock_and_summary_does_not_count(
    login_client, postgres_database, projection, users
):
    actor = users["admin"].id
    _, _, _, target, _ = setup(
        login_client(),
        postgres_database,
        projection,
        actor,
        [detail("A"), detail(None, grade=None)],
    )
    before = quantities(postgres_database)
    draft(projection, target, 3, c04="NEW", c06="好件")
    assert work(postgres_database, projection, actor)
    row = get_row(projection, target, 3)
    assert row["sync_status"] == "not_in_inventory" and row["good_unit"] == 0
    assert "另走导入" in row["sync_error"]
    assert quantities(postgres_database) == before


def test_core_commit_projection_failure_replays_without_double_stock(
    login_client, postgres_database, projection, users
):
    actor = users["admin"].id
    _, _, _, target, _ = setup(login_client(), postgres_database, projection, actor)
    draft(projection, target, 2, c08="AFTER-CRASH")

    def crash():
        raise RuntimeError("after commit")

    with pytest.raises(RuntimeError):
        work(postgres_database, projection, actor, after_core_commit=crash)
    assert get_row(projection, target, 2)["sync_status"] == "pending"
    assert quantities(postgres_database)["AFTER-CRASH", "good"] == 1
    assert work(postgres_database, projection, actor)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(WorkbookEdit)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(StockTxn).where(StockTxn.kind.like("reassign_%"))
            )
            == 2
        )
    assert get_row(projection, target, 2)["sync_status"] == "synced"


def test_two_workers_cannot_apply_same_draft_twice(
    login_client, postgres_database, projection, users
):
    actor = users["admin"].id
    _, _, _, target, _ = setup(login_client(), postgres_database, projection, actor)
    draft(projection, target, 2, c08="ONE")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: work(postgres_database, projection, actor), range(2)))
    assert results.count(True) == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(WorkbookEdit)) == 1


def test_projection_editor_only_changes_raw_columns(
    login_client, postgres_database, projection, users
):
    actor = users["admin"].id
    _, _, _, target, stock = setup(login_client(), postgres_database, projection, actor)
    role = "noco_test_" + uuid4().hex
    with postgres_database.sessions() as session:
        sheets = session.scalars(select(NocoSheet)).all()
    try:
        with projection[0].begin() as connection:
            connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
            connection.execute(text(f'GRANT UPDATE ON "{projection[1]}".pn_stock TO "{role}"'))
            connection.execute(
                text(f'GRANT UPDATE (good_unit) ON "{projection[1]}"."{target.name}" TO "{role}"')
            )
            grant_editor(connection, role, sheets, schema=projection[1])
        with projection[0].begin() as connection:
            connection.execute(text(f'SET LOCAL ROLE "{role}"'))
            connection.execute(
                update(target).where(target.c.source_row_number == 2).values(c08="SAFE")
            )
            assert connection.execute(select(stock)).first()
        for statement in [
            update(target).values(good_unit=0),
            update(target).values(synced_pn_id=None),
            update(stock).values(good_units=500),
            target.delete(),
            target.insert().values(row_id=uuid4(), source_row_number=99),
        ]:
            with pytest.raises(DBAPIError), projection[0].begin() as connection:
                connection.execute(text(f'SET LOCAL ROLE "{role}"'))
                connection.execute(statement)
        assert work(postgres_database, projection, actor)
    finally:
        with projection[0].begin() as connection:
            connection.execute(text(f'DROP OWNED BY "{role}"'))
            connection.execute(text(f'DROP ROLE "{role}"'))


def test_owner_dsn_cannot_target_core_database():
    with pytest.raises(ValueError, match="不能"):
        projection_engine(
            "postgresql+psycopg://different@other/shop", "postgresql+psycopg://shop@localhost/shop"
        )


def test_untouched_core_change_is_not_accepted_by_another_native_edit(
    login_client, postgres_database, projection, users
):
    from test_collaboration import apply, preview

    from app.collaboration_models import WorkbookCellOverride

    client, actor = login_client(), users["admin"].id
    archive, _, _, target, _ = setup(client, postgres_database, projection, actor)
    apply(client, preview(client, archive, [("备件明细", 2, 5, "其他入口已核对描述")]))
    draft(projection, target, 2, c13="原生无表头备注")
    assert work(postgres_database, projection, actor)
    assert get_row(projection, target, 2)["sync_status"] == "synced"
    draft(projection, target, 2, c05="基于过期原文的修改")
    assert work(postgres_database, projection, actor)
    row = get_row(projection, target, 2)
    assert row["sync_status"] == "error" and "其他途径" in row["sync_error"]
    with postgres_database.sessions() as session:
        value = session.scalar(
            select(WorkbookCellOverride.value).where(
                WorkbookCellOverride.row_id == row["row_id"],
                WorkbookCellOverride.column_number == 5,
            )
        )
        assert value == "其他入口已核对描述"


def test_numeric_identifier_keeps_zero_padding_when_other_column_changes(
    login_client, postgres_database, projection, users
):
    from app.inventory_models import ImportRow
    from app.nocodb_bridge_models import NocoRowState

    actor = users["admin"].id

    def configure(book, sheet):
        sheet["H2"] = 42
        sheet["H2"].number_format = "000000"

    _, _, _, target, _ = setup(
        login_client(),
        postgres_database,
        projection,
        actor,
        [detail("ORDER")],
        configure=configure,
    )
    row = get_row(projection, target, 2)
    assert row["c08"] == "000042"
    draft(projection, target, 2, c13="仅改备注")
    assert work(postgres_database, projection, actor)
    with postgres_database.sessions() as session:
        assert session.get(NocoRowState, row["row_id"]).accepted_cells["c08"] == 42
        assert session.scalar(select(ImportRow.received_pn)) == "000042"
    assert quantities(postgres_database)["000042", "good"] == 1


def test_pending_batch_native_edit_then_confirmation_updates_projection(
    login_client, postgres_database, projection, users
):
    client, actor = login_client(), users["admin"].id
    _, batch, _, target, _ = setup(
        client,
        postgres_database,
        projection,
        actor,
        [detail("A")],
        apply=False,
    )
    draft(projection, target, 2, c08="B", c06="坏件")
    assert work(postgres_database, projection, actor)
    assert get_row(projection, target, 2)["synced_pn_id"] is None
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 200
    refresh_projection(postgres_database.sessions, projection[0], schema=projection[1])
    row = get_row(projection, target, 2)
    assert row["bad_unit"] == 1 and row["sync_status"] == "synced"
    assert quantities(postgres_database)["B", "bad"] == 1


def test_alias_merge_retires_old_stock_and_redirects_existing_links(
    login_client, postgres_database, projection, users, storage
):
    from app.models import PN, AgentJob
    from app.services.alias_merges import process_one_merge
    from app.services.cloud_images import FakeCloudImages

    client, actor = login_client(), users["admin"].id
    _, _, _, target, stock = setup(
        client,
        postgres_database,
        projection,
        actor,
        [detail("A", received_pn="B"), detail("C")],
    )
    with postgres_database.sessions.begin() as session:
        for job in session.scalars(select(AgentJob)):
            job.status = "done"
        ids = {pn.pn_norm: str(pn.id) for pn in session.scalars(select(PN))}
    pair = {"source_pn_id": ids["B"], "target_pn_id": ids["C"]}
    response = client.post("/api/alias-merges/preview", json=pair)
    assert response.status_code == 200, response.text
    response = client.post(
        "/api/alias-merges",
        json={
            **pair,
            "version_token": response.json()["version_token"],
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    assert process_one_merge(postgres_database.sessions, storage, FakeCloudImages(storage))
    refresh_projection(postgres_database.sessions, projection[0], schema=projection[1])
    assert get_row(projection, target, 2)["synced_pn_id"] == UUID(ids["C"])
    with projection[0].connect() as connection:
        values = {row["pn"]: row for row in connection.execute(select(stock)).mappings()}
    assert values["B"]["sync_status"] == "inactive"
    assert values["B"]["shop_good_qty"] == values["B"]["good_units"] == 0
    assert values["B"]["adjustment_good_qty"] == 0
    assert values["C"]["shop_good_qty"] == values["C"]["good_units"] == 2


def test_native_stock_preserves_other_stock_changes_separately(
    login_client, postgres_database, projection, users
):
    from app.models import PN, SKU

    client, actor = login_client(), users["admin"].id
    _, _, _, _, stock = setup(client, postgres_database, projection, actor, [detail("A")])
    with postgres_database.sessions() as session:
        sku = session.scalar(select(SKU).join(PN).where(PN.pn_norm == "A", SKU.grade == "good"))
        sku_id, revision = str(sku.id), sku.stock_revision
    response = client.post(
        f"/api/sku/{sku_id}/adjust",
        json={
            "quantity": 7,
            "expected_revision": revision,
            "reason": "合成盘点",
        },
    )
    assert response.status_code == 200, response.text
    refresh_projection(postgres_database.sessions, projection[0], schema=projection[1])
    with projection[0].connect() as connection:
        row = connection.execute(select(stock).where(stock.c.pn == "A")).mappings().one()
        assert (row["good_units"], row["shop_good_qty"], row["adjustment_good_qty"]) == (1, 7, 6)


def test_gallery_projection_has_full_gallery_and_authenticated_stable_urls(
    login_client, postgres_database, projection, users, storage
):
    from test_alias_merges import picture

    from app.models import Image

    actor = users["admin"].id
    _, _, _, target, stock = setup(login_client(), postgres_database, projection, actor)
    pn_id = get_row(projection, target, 2)["synced_pn_id"]
    with postgres_database.sessions() as session:
        picture(session, storage, str(pn_id), "red", status="candidate")
        picture(session, storage, str(pn_id), "blue", status="deleted")
        defect_id = picture(session, storage, str(pn_id), "green", defect=True)
        gallery_id = picture(session, storage, str(pn_id), "white")
        image = session.get(Image, gallery_id)
        key = image.oss_key
        image.thumb_key = key + ".thumb.webp"
        session.commit()
    refresh_projection(
        postgres_database.sessions,
        projection[0],
        schema=projection[1],
        shop_origin="https://shop.test",
    )
    with projection[0].connect() as connection:
        row = connection.execute(select(stock).where(stock.c.pn_id == pn_id)).mappings().one()
        assert [entry["url"] for entry in row["attachments"]] == [
            f"https://shop.test/api/nocodb/images/{defect_id}",
            f"https://shop.test/api/nocodb/images/{gallery_id}",
        ]
        assert row["attachments"][0]["title"].startswith("瑕疵图")
        assert row["original_url"] == f"https://shop.test/pn/{pn_id}"
    with postgres_database.sessions.begin() as session:
        session.get(Image, gallery_id).status = "candidate"
        session.get(Image, defect_id).status = "candidate"
    refresh_projection(
        postgres_database.sessions,
        projection[0],
        schema=projection[1],
        shop_origin="https://shop.test",
    )
    with projection[0].connect() as connection:
        row = connection.execute(select(stock).where(stock.c.pn_id == pn_id)).mappings().one()
        assert row["attachments"] == [] and row["original_url"].endswith(str(pn_id))


def test_bridge_optional_settings_accept_empty_without_exposing_owner_secret():
    from app.config import Settings

    settings = Settings(
        nocodb_bridge_actor_id="",
        nocodb_shop_origin="",
        nocodb_projection_database_url="postgresql+psycopg://owner:hidden-noco@host/projection",
    )
    assert settings.nocodb_bridge_actor_id is None and settings.nocodb_shop_origin is None
    assert "hidden-noco" not in settings.model_dump_json()
    assert "hidden-noco" not in repr(settings)


@pytest.mark.parametrize(
    "origin",
    [
        "https://user:password@shop.test",
        "https://shop.test/path",
        "https://shop.test?token=secret",
    ],
)
def test_bridge_origin_rejects_credentials_path_and_query(origin):
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(nocodb_shop_origin=origin)


def test_core_writer_cannot_commit_between_native_cas_and_preview_revision(
    login_client, postgres_database, projection, users, monkeypatch
):
    from threading import Event

    from fastapi import HTTPException
    from test_collaboration import preview

    from app.services import nocodb_bridge
    from app.services.collaboration import confirm_edit

    client, actor = login_client(), users["admin"].id
    archive, _, _, target, _ = setup(client, postgres_database, projection, actor)
    other_preview = preview(client, archive, [("备件明细", 2, 5, "OTHER")]).json()["preview_id"]
    draft(projection, target, 2, c05="NATIVE")
    read_started, other_done = Event(), Event()
    original = nocodb_bridge._row_values
    once = False

    def intercept(*args):
        nonlocal once
        result = original(*args)
        if not once:
            once = True
            read_started.set()
            # 另一事务已准备好并尝试提交，但必须等本次CAS+confirm释放锁。
            other_done.wait(0.3)
        return result

    monkeypatch.setattr(nocodb_bridge, "_row_values", intercept)

    def other_writer():
        assert read_started.wait(3)
        try:
            with postgres_database.sessions() as session:
                return confirm_edit(session, UUID(other_preview), actor)["status"]
        except HTTPException as error:
            return error.status_code
        finally:
            other_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        other = pool.submit(other_writer)
        assert work(postgres_database, projection, actor)
        assert other.result(timeout=5) == 409
    assert get_row(projection, target, 2)["sync_status"] == "synced"
