"""真实 PG + 显式假云：合并失败和竞争时图库、库存必须整体一致。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.alias_schemas import MergeCreate
from app.main import create_app
from app.models import (
    PN,
    SKU,
    AgentJob,
    AliasMerge,
    Image,
    ImportRow,
    PnMergeReservation,
    StockTxn,
    now_utc,
)
from app.services.alias_merges import prepare_merge, process_one_merge
from app.services.cloud_images import FakeCloudImages
from app.services.image_names import image_filename
from app.services.import_adapter import get_import_adapter
from app.services.storage import MemoryStorage, StorageUnavailable


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def cloud(storage):
    return FakeCloudImages(storage)


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage, cloud):
    return create_app(
        postgres_settings, database=postgres_database, storage=storage, cloud_images=cloud
    )


def product(client, name):
    result = client.post("/api/pn", json={"pn_display": name})
    assert result.status_code == 201, result.text
    pn = result.json()
    # 整合 AI 模块后，新建 PN 会排任务；合并用例明确从这些任务已完成开始。
    with client.app.state.database.sessions.begin() as database:
        for job in database.scalars(
            select(AgentJob).where(
                AgentJob.pn_id == UUID(pn["id"]),
                AgentJob.kind != "thumbnail",
                AgentJob.status.in_(["queued", "running"]),
            )
        ):
            job.status = "done"
            job.finished_at = now_utc()
            job.lease_token = None
            job.locked_until = None
    return pn


def adjust(client, pn, quantity):
    sku = next(sku for sku in pn["skus"] if sku["grade"] == "bad")
    result = client.post(
        f"/api/sku/{sku['id']}/adjust",
        json=dict(quantity=quantity, expected_revision=sku["stock_revision"], reason="实物盘点"),
    )
    assert result.status_code == 200, result.text


def picture(database, storage, pn_id, color, *, status="gallery", defect=False):
    output = BytesIO()
    PillowImage.new("RGB", (8, 8), color).save(output, format="PNG")
    data = output.getvalue()
    pn = database.get(PN, UUID(pn_id))
    filename = image_filename(pn, pn.next_image_no, "png")
    key = f"img/{pn.id}/{filename}"
    storage.put_if_absent(key, data, "image/png")
    image = Image(
        pn_id=pn.id,
        file_no=pn.next_image_no,
        filename=filename,
        oss_key=key,
        original_filename="原始.png",
        width=8,
        height=8,
        bytes=len(data),
        content_type="image/png",
        sha256=hashlib.sha256(data).hexdigest(),
        source="upload",
        status=status,
        sort_order=pn.next_image_no - 1,
        is_defect=defect,
        thumbnail_status="ready",
        deleted_at=now_utc() if status == "deleted" else None,
    )
    pn.next_image_no += 1
    database.add(image)
    database.commit()
    return image.id


def payload(client, source, target):
    pair = dict(source_pn_id=source["id"], target_pn_id=target["id"])
    preview = client.post("/api/alias-merges/preview", json=pair)
    assert preview.status_code == 200, preview.text
    return pair | dict(version_token=preview.json()["version_token"], idempotency_key=str(uuid4()))


def start(client, source, target):
    body = payload(client, source, target)
    result = client.post("/api/alias-merges", json=body)
    assert result.status_code == 202, result.text
    duplicate = client.post("/api/alias-merges", json=body)
    assert duplicate.status_code == 202 and duplicate.json()["id"] == result.json()["id"]
    return result.json()


def run_merge(database, storage, cloud, *, limit=10):
    for _ in range(limit):
        if not process_one_merge(database.sessions, storage, cloud):
            break


def quantities(database, pn_id):
    with database.sessions() as db:
        return {
            sku.grade: sku.qty_on_hand
            for sku in db.scalars(select(SKU).where(SKU.pn_id == UUID(pn_id)))
        }


def test_cloud_merge_appends_named_images_combines_stock_and_redirects(
    login_client, postgres_database, storage, cloud
):
    client = login_client("staff")
    source, target = product(client, "ALIAS-SOURCE"), product(client, "MAIN-TARGET")
    adjust(client, source, 3)
    adjust(client, target, 5)
    with postgres_database.sessions() as db:
        first = picture(db, storage, source["id"], "red")
        second = picture(db, storage, source["id"], "blue")
        kept = picture(db, storage, target["id"], "green")
    merge = start(client, source, target)
    assert merge["total"] == 2
    history = client.get("/api/alias-merges").json()
    assert history["total"] == 1 and history["items"][0]["id"] == merge["id"]
    assert process_one_merge(postgres_database.sessions, storage, cloud)
    assert quantities(postgres_database, source["id"])["bad"] == 3
    assert quantities(postgres_database, target["id"])["bad"] == 5
    run_merge(postgres_database, storage, cloud)
    state = client.get(f"/api/alias-merges/{merge['id']}").json()
    assert state["status"] == "applied", state
    assert quantities(postgres_database, source["id"])["bad"] == 0
    assert quantities(postgres_database, target["id"])["bad"] == 8
    detail = client.get(f"/api/pn/{target['id']}").json()
    assert [image["id"] for image in detail["images"]] == list(map(str, [kept, first, second]))
    assert [image["filename"] for image in detail["images"]] == [
        "MAIN-TARGET_1.png",
        "MAIN-TARGET_2.png",
        "MAIN-TARGET_3.png",
    ]
    assert client.get(f"/api/pn/{source['id']}", follow_redirects=False).status_code == 307
    assert client.get("/api/pn/lookup?raw=alias-source").json()["id"] == target["id"]
    assert (
        client.post("/api/uploads/match", json={"filenames": ["alias-source.jpg"]}).json()["items"][
            0
        ]["pn"]["id"]
        == target["id"]
    )
    assert client.get("/api/pn?q=ALIAS-SOURCE").json()["total"] == 1
    assert client.get("/api/pn").json()["total"] == 1
    assert not process_one_merge(postgres_database.sessions, storage, cloud)
    with postgres_database.sessions() as db:
        assert (
            db.scalar(select(func.count()).select_from(StockTxn).where(StockTxn.kind == "merge"))
            == 4
        )
        assert db.scalar(select(func.count()).select_from(PnMergeReservation)) == 0


def test_partial_copy_failure_retry_and_duplicate_cloud_result_do_not_partially_publish(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "FAIL-SOURCE"), product(client, "FAIL-TARGET")
    adjust(client, source, 3)
    with postgres_database.sessions() as db:
        picture(db, storage, source["id"], "red")
        picture(db, storage, source["id"], "blue")
    merge = start(client, source, target)
    assert process_one_merge(postgres_database.sessions, storage, cloud)

    class LostResponse:
        def copy(self, *args, **kwargs):
            cloud.copy(*args, **kwargs)
            raise StorageUnavailable("模拟复制完成但响应丢失")

    for _ in range(3):
        with postgres_database.sessions.begin() as db:
            db.get(AliasMerge, UUID(merge["id"])).available_at = now_utc() - timedelta(seconds=1)
        assert process_one_merge(postgres_database.sessions, storage, LostResponse())
    state = client.get(f"/api/alias-merges/{merge['id']}").json()
    assert state["status"] == "failed" and state["copied"] == 1
    assert quantities(postgres_database, source["id"])["bad"] == 3
    assert client.get(f"/api/pn/{target['id']}").json()["images"] == []
    assert client.post(f"/api/alias-merges/{merge['id']}/retry").status_code == 200
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"
    assert quantities(postgres_database, target["id"])["bad"] == 3


def test_deleted_images_never_revive_and_duplicate_keeps_target_identity(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "DELETE-SOURCE"), product(client, "DELETE-TARGET")
    with postgres_database.sessions() as db:
        source_duplicate = picture(db, storage, source["id"], "red", defect=True)
        source_deleted = picture(db, storage, source["id"], "blue", status="deleted")
        source_suppressed = picture(db, storage, source["id"], "green")
        target_kept = picture(db, storage, target["id"], "red")
        target_deleted = picture(db, storage, target["id"], "green", status="deleted")
    merge = start(client, source, target)
    assert merge["total"] == 0
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"
    with postgres_database.sessions() as db:
        assert db.get(Image, target_kept).status == "gallery"
        assert db.get(Image, target_kept).is_defect is True
        for image_id in [source_duplicate, source_deleted, source_suppressed, target_deleted]:
            assert db.get(Image, image_id).status == "deleted"


def test_reservation_blocks_all_writes_and_cancel_releases_it(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "LOCK-SOURCE"), product(client, "LOCK-TARGET")
    with postgres_database.sessions() as db:
        image_id = picture(db, storage, source["id"], "red")
    merge = start(client, source, target)
    assert client.patch(f"/api/pn/{source['id']}", json={"brand": "不能改"}).status_code == 409
    assert (
        client.post(
            "/api/uploads/sign",
            json={
                "pn_id": target["id"],
                "filename": "a.png",
                "bytes": 1,
                "content_type": "image/png",
            },
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/images/{image_id}", json={"expected_revision": 0, "is_defect": True}
        ).status_code
        == 409
    )
    sku = source["skus"][0]
    assert (
        client.post(
            f"/api/sku/{sku['id']}/adjust",
            json={"quantity": 2, "expected_revision": 0, "reason": "不能改"},
        ).status_code
        == 409
    )
    assert client.post(f"/api/alias-merges/{merge['id']}/cancel").json()["status"] == "cancelled"
    assert client.patch(f"/api/pn/{source['id']}", json={"brand": "可以改"}).status_code == 200
    assert not process_one_merge(postgres_database.sessions, storage, cloud)
    assert client.post(f"/api/alias-merges/{merge['id']}/retry").status_code == 409


def test_concurrent_chain_merge_reserves_shared_pn_once(login_client, postgres_database, users):
    client = login_client()
    a, b, c = [product(client, name) for name in ["CHAIN-A", "CHAIN-B", "CHAIN-C"]]
    inputs = [
        MergeCreate.model_validate(payload(client, a, b)),
        MergeCreate.model_validate(payload(client, b, c)),
    ]
    barrier = Barrier(2)

    def prepare(body):
        with postgres_database.sessions() as db:
            barrier.wait()
            try:
                prepare_merge(db, body, users["admin"].id)
                return 202
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(prepare, inputs)) == [202, 409]
    with postgres_database.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PnMergeReservation)) == 2


def test_old_import_revert_and_future_alias_import_affect_main_stock(
    login_client, test_app, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "IMPORT-ALIAS"), product(client, "IMPORT-MAIN")

    class Adapter:
        configured = True
        version = "test-alias-v1"

        def parse(self, content, filename):
            return [dict(row_number=1, pn="IMPORT-ALIAS"), dict(row_number=2, pn="IMPORT-ALIAS")]

    test_app.dependency_overrides[get_import_adapter] = lambda: Adapter()

    def imported(content):
        batch = client.post("/api/imports/preview?filename=test.xlsx", content=content).json()
        result = client.post(f"/api/imports/{batch['id']}/confirm")
        assert result.status_code == 200, result.text
        return batch

    old = imported(b"old")
    merge = start(client, source, target)
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"
    assert quantities(postgres_database, target["id"])["bad"] == 2
    assert (
        client.post(f"/api/imports/{old['id']}/revert", json={"reason": "撤销老批次"}).status_code
        == 200
    )
    assert quantities(postgres_database, target["id"])["bad"] == 0
    imported(b"new")
    assert quantities(postgres_database, target["id"])["bad"] == 2
    assert quantities(postgres_database, source["id"])["bad"] == 0
    with postgres_database.sessions() as db:
        main_sku_ids = set(db.scalars(select(SKU.id).where(SKU.pn_id == UUID(target["id"]))))
        assert all(row.sku_id in main_sku_ids for row in db.scalars(select(ImportRow)))


def test_stale_preview_and_active_tasks_prevent_prepare(login_client, postgres_database):
    client = login_client()
    source, target = product(client, "STALE-SOURCE"), product(client, "STALE-TARGET")
    body = payload(client, source, target)
    client.patch(f"/api/pn/{source['id']}", json={"brand": "已改"})
    assert client.post("/api/alias-merges", json=body).status_code == 409
    body = payload(client, source, target)
    with postgres_database.sessions.begin() as db:
        db.add(AgentJob(kind="fill_pn", pn_id=UUID(source["id"])))
    assert client.post("/api/alias-merges", json=body).status_code == 409


def test_cancel_during_cloud_copy_fences_late_worker(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "CANCEL-SOURCE"), product(client, "CANCEL-TARGET")
    adjust(client, source, 4)
    with postgres_database.sessions() as db:
        picture(db, storage, source["id"], "red")
    merge = start(client, source, target)

    class CancellingCloud:
        def copy(self, *args, **kwargs):
            cloud.copy(*args, **kwargs)
            assert client.post(f"/api/alias-merges/{merge['id']}/cancel").status_code == 200

    assert process_one_merge(postgres_database.sessions, storage, CancellingCloud())
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "cancelled"
    assert quantities(postgres_database, source["id"])["bad"] == 4
    assert quantities(postgres_database, target["id"])["bad"] == 0
    assert client.get(f"/api/pn/{target['id']}").json()["images"] == []


def test_sequential_chain_resolves_original_alias_and_rejects_source_writes(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    a, b, c = [product(client, name) for name in ["SEQUENTIAL-A", "SEQUENTIAL-B", "SEQUENTIAL-C"]]
    start(client, a, b)
    run_merge(postgres_database, storage, cloud)
    start(client, b, c)
    run_merge(postgres_database, storage, cloud)
    assert client.get("/api/pn/lookup?raw=SEQUENTIAL-A").json()["id"] == c["id"]
    assert client.get(f"/api/pn/{a['id']}").json()["id"] == c["id"]
    assert client.patch(f"/api/pn/{a['id']}", json={"brand": "不允许"}).status_code == 409
    assert (
        client.post(
            "/api/uploads/sign",
            json={"pn_id": a["id"], "filename": "a.png", "bytes": 1, "content_type": "image/png"},
        ).status_code
        == 409
    )


def test_stale_worker_cannot_publish_and_expired_leases_eventually_fail(
    login_client, postgres_database, storage, cloud
):
    from app.services.alias_merges import publish_merge

    client = login_client()
    source, target = product(client, "LEASE-SOURCE"), product(client, "LEASE-TARGET")
    merge = start(client, source, target)
    stale = uuid4()
    with postgres_database.sessions.begin() as db:
        row = db.get(AliasMerge, UUID(merge["id"]))
        row.status = "running"
        row.lease_token = stale
        row.locked_until = now_utc() - timedelta(seconds=1)
    with postgres_database.sessions() as db:
        assert publish_merge(db, UUID(merge["id"]), stale) is False
    with postgres_database.sessions.begin() as db:
        row = db.get(AliasMerge, UUID(merge["id"]))
        row.attempts = 2
    assert process_one_merge(postgres_database.sessions, storage, cloud)
    state = client.get(f"/api/alias-merges/{merge['id']}").json()
    assert state["status"] == "failed" and state["error_code"] == "lease_expired"
    assert client.post(f"/api/alias-merges/{merge['id']}/retry").status_code == 200
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"


def test_phone_recognition_resolves_alias_chain_and_first_photo_registers_on_main(
    login_client, test_app, postgres_database, storage, cloud
):
    from app.services.vision import VisionCandidate, VisionResult

    client = login_client()
    a, b, c = [product(client, name) for name in ["PHONE-A", "PHONE-B", "PHONE-C"]]
    start(client, a, b)
    run_merge(postgres_database, storage, cloud)
    start(client, b, c)
    run_merge(postgres_database, storage, cloud)

    class Vision:
        async def recognize_pn(self, image_url, content_type):
            return VisionResult(
                candidates=[VisionCandidate("PHONE-A", 0.9), VisionCandidate("PHONE-B", 0.8)]
            )

    test_app.state.vision = Vision()
    output = BytesIO()
    PillowImage.new("RGB", (8, 8), "red").save(output, format="PNG")
    data = output.getvalue()
    ticket = client.post(
        "/api/uploads/sign",
        json={"filename": "贴码.png", "bytes": len(data), "content_type": "image/png"},
    ).json()
    storage.accept_upload(ticket["fields"], data, "image/png")
    recognized = client.post("/api/recognize", json={"upload_id": ticket["upload_id"]})
    assert recognized.status_code == 200, recognized.text
    candidates = recognized.json()["candidates"]
    assert len(candidates) == 1 and candidates[0]["pn"]["id"] == c["id"]
    assert candidates[0]["raw_pn"] == "PHONE-A" and candidates[0]["pn_norm"] == "PHONE-A"
    registered = client.post(
        "/api/images",
        json={
            "upload_id": ticket["upload_id"],
            "pn_id": candidates[0]["pn"]["id"],
            "source": "phone",
        },
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["image"]["pn_id"] == c["id"]


def test_gallery_membership_survives_duplicate_target_candidate(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "GALLERY-SOURCE"), product(client, "GALLERY-TARGET")
    with postgres_database.sessions() as db:
        picture(db, storage, source["id"], "red")
        old_main = picture(db, storage, target["id"], "green")
        duplicate = picture(db, storage, target["id"], "red", status="candidate")
    preview = client.post(
        "/api/alias-merges/preview",
        json={"source_pn_id": source["id"], "target_pn_id": target["id"]},
    ).json()
    assert preview["images"][0]["action"] == "deduplicate"
    assert preview["images"][0]["result_status"] == "gallery"
    merge = start(client, source, target)
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"
    detail = client.get(f"/api/pn/{target['id']}").json()
    assert [image["id"] for image in detail["images"]] == [str(old_main), str(duplicate)]
    assert detail["candidates"] == []


def test_cancel_then_new_merge_keeps_new_numbers_and_fences_late_copy(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    source, target = product(client, "RESTART-SOURCE"), product(client, "RESTART-TARGET")
    adjust(client, source, 4)
    with postgres_database.sessions() as db:
        picture(db, storage, source["id"], "red")
    old_merge = start(client, source, target)
    new_merges = []

    class RestartingCloud:
        def copy(self, *args, **kwargs):
            cloud.copy(*args, **kwargs)
            assert client.post(f"/api/alias-merges/{old_merge['id']}/cancel").status_code == 200
            new_merges.append(start(client, source, target))

    assert process_one_merge(postgres_database.sessions, storage, RestartingCloud())
    assert client.get(f"/api/alias-merges/{old_merge['id']}").json()["status"] == "cancelled"
    assert quantities(postgres_database, target["id"])["bad"] == 0
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{new_merges[0]['id']}").json()["status"] == "applied"
    images = client.get(f"/api/pn/{target['id']}").json()["images"]
    assert len(images) == 1 and images[0]["filename"] == "RESTART-TARGET_2.png"
    assert quantities(postgres_database, target["id"])["bad"] == 4
    assert storage.head(f"img/{target['id']}/RESTART-TARGET_1.png").size_bytes > 0
