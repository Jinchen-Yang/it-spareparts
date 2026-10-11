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
    assert history["items"][0]["source_pn"] == "ALIAS-SOURCE"
    assert history["items"][0]["target_pn"] == "MAIN-TARGET"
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


def test_reserved_pn_blocks_refill_and_existing_bundle_reuse(
    login_client, postgres_database, storage, cloud
):
    from app.models import BundleRequest

    client = login_client()
    source, target = product(client, "RESERVED-SOURCE"), product(client, "RESERVED-TARGET")
    with postgres_database.sessions() as database:
        picture(database, storage, source["id"], "red")
    request = dict(grade="good", expected_revision=0, watermark=False)
    created = client.post(f"/api/pn/{source['id']}/bundle", json=request)
    assert created.status_code == 202, created.text
    bundle_id = UUID(created.json()["id"])
    with postgres_database.sessions.begin() as database:
        bundle = database.get(BundleRequest, bundle_id)
        database.get(AgentJob, bundle.job_id).status = "done"
        bundle.expires_at = now_utc() + timedelta(hours=1)
        bundle.archives = [
            dict(
                part=1,
                filename="RESERVED-SOURCE_1.zip",
                image_count=1,
                bytes=100,
                oss_key=f"bundle/{bundle.id}/part-1.zip",
            )
        ]
    start(client, source, target)
    for pn in (source, target):
        assert client.post(f"/api/pn/{pn['id']}/refill").status_code == 409
        assert client.post(f"/api/pn/{pn['id']}/bundle", json=request).status_code == 409
    # 已生成的只读结果仍可查看，不能借复用接口绕过写屏障。
    assert client.get(f"/api/bundles/{bundle_id}").status_code == 200
    run_merge(postgres_database, storage, cloud)
    assert client.post(f"/api/pn/{source['id']}/refill").status_code == 409
    assert client.post(f"/api/pn/{source['id']}/bundle", json=request).status_code == 409


def test_concurrent_ai_enqueue_and_merge_cannot_both_acquire_same_pn(
    login_client, postgres_database, users
):
    from app.agents.jobs import enqueue_research

    client = login_client()
    source, target = product(client, "RACE-AI-SOURCE"), product(client, "RACE-AI-TARGET")
    body = MergeCreate.model_validate(payload(client, source, target))
    barrier = Barrier(2)

    def queue_research():
        with postgres_database.sessions() as database:
            barrier.wait()
            try:
                pn = database.scalar(select(PN).where(PN.id == body.source_pn_id).with_for_update())
                _, created = enqueue_research(database, pn, now=now_utc() + timedelta(hours=25))
                assert created
                database.commit()
                return "ai"
            except HTTPException as error:
                assert error.status_code == 409
                return "blocked"

    def merge():
        with postgres_database.sessions() as database:
            barrier.wait()
            try:
                prepare_merge(database, body, users["admin"].id)
                database.commit()
                return "merge"
            except HTTPException as error:
                assert error.status_code == 409
                return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        queued = pool.submit(queue_research)
        merged = pool.submit(merge)
        results = [queued.result(timeout=15), merged.result(timeout=15)]
    assert results.count("blocked") == 1


@pytest.mark.parametrize("blocked_state", ["reserved", "merged"])
def test_stale_jobs_cannot_claim_renew_or_publish_into_blocked_pn(
    login_client, postgres_database, blocked_state
):
    from app.agents.jobs import apply_fields, claim_research, renew_research
    from app.services.queue import claim_job, complete_bundle, renew_lease

    client = login_client()
    source, target = product(client, "FENCE-SOURCE"), product(client, "FENCE-TARGET")
    with postgres_database.sessions.begin() as database:
        old_research = database.scalar(select(AgentJob).where(AgentJob.pn_id == UUID(source["id"])))
        old_research.status = "queued"
        database.add(AgentJob(kind="bundle", pn_id=UUID(source["id"])))
    with postgres_database.sessions.begin() as database:
        research = claim_research(database, 0.7)
        bundle = claim_job(database)
        assert research is not None and bundle is not None
    # 复现迟到进程仍持旧领取数据的防线；正常合并入口另外会拒绝活跃任务。
    with postgres_database.sessions.begin() as database:
        pn = database.get(PN, UUID(source["id"]))
        if blocked_state == "merged":
            pn.merged_into_id = UUID(target["id"])
        else:
            reservation = AliasMerge(
                source_pn_id=pn.id,
                target_pn_id=UUID(target["id"]),
                idempotency_key=uuid4(),
                snapshot={},
                created_by=UUID(source["created_by"]),
            )
            database.add(reservation)
            database.flush()
            database.add(PnMergeReservation(pn_id=pn.id, merge_id=reservation.id))
    with postgres_database.sessions.begin() as database:
        assert not renew_research(database, research)
        assert not apply_fields(
            database,
            research,
            {"fields": [dict(field="brand", value="迟到结果", eligible=True, confidence=0.99)]},
        )
        assert not renew_lease(database, bundle)
        assert not complete_bundle(database, bundle, uuid4(), [])
    with postgres_database.sessions.begin() as database:
        for job in database.scalars(select(AgentJob).where(AgentJob.pn_id == UUID(source["id"]))):
            job.status = "queued"
    with postgres_database.sessions.begin() as database:
        assert claim_research(database, 0.7) is None
        assert claim_job(database) is None
        assert database.get(PN, UUID(source["id"])).brand == ""


def pending_crawl(database, storage, cloud, pn):
    """真实第三次 research 领取与云端元数据，不调用外部模型。"""
    from app.agents.jobs import claim_research

    output = BytesIO()
    PillowImage.new("RGB", (8, 8), "orange").save(output, format="PNG")
    key = f"uploads/ai/{uuid4()}.png"
    storage.put_if_absent(key, output.getvalue(), "image/png")
    info = cloud.inspect(key, "image/png")
    with database.sessions.begin() as session:
        job = session.scalar(select(AgentJob).where(AgentJob.pn_id == UUID(pn["id"])))
        job.status, job.attempts = "queued", 2
    with database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
        assert claim.attempt == 3
    return claim, info, key


def test_failed_ai_copy_reservation_is_reclaimed_before_merge_without_reusing_number(
    login_client, postgres_database, storage, cloud
):
    import asyncio

    from app.agents.images import CloudResearchImages, WatermarkResult
    from app.agents.jobs import fail_research
    from app.models import AuditLog
    from app.services.registration import reserve_remote_image

    client = login_client()
    source, target = product(client, "EMPTY-SOURCE"), product(client, "FAILED-AI-TARGET")
    claim, info, key = pending_crawl(postgres_database, storage, cloud, target)

    class LostCopy:
        def copy(self, *args, **kwargs):
            cloud.copy(*args, **kwargs)
            raise StorageUnavailable("复制成功但响应丢失")

    importer = CloudResearchImages(postgres_database.sessions, LostCopy(), storage, None)
    with pytest.raises(StorageUnavailable):
        asyncio.run(
            importer._publish(
                claim,
                {"source_url": "https://example.com/item", "url": "https://example.com/photo.png"},
                info,
                key,
                WatermarkResult(None),
            )
        )
    with postgres_database.sessions.begin() as session:
        abandoned = session.scalar(select(Image).where(Image.pn_id == UUID(target["id"])))
        old_id, old_key = abandoned.id, abandoned.oss_key
        assert abandoned.status == "processing" and abandoned.file_no == 1
        assert fail_research(session, claim, "云复制响应丢失")
        assert session.get(AgentJob, claim.id).status == "failed"
    body = payload(client, source, target)
    with postgres_database.sessions() as session:
        assert session.get(Image, old_id) is None
        assert session.get(PN, UUID(target["id"])).next_image_no == 2
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "image.reclaim_unpublished_crawl", AuditLog.entity_id == old_id
            )
        )
        assert audit.detail["oss_key"] == old_key and audit.detail["sha256"] == info.sha256
    assert old_key in storage.objects
    result = client.post("/api/alias-merges", json=body)
    assert result.status_code == 202, result.text
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{result.json()['id']}").json()["status"] == "applied"
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == UUID(target["id"])).with_for_update())
        replacement, created = reserve_remote_image(
            session, pn, info, actor_id=UUID(target["created_by"]), source="upload"
        )
        assert created and replacement.id != old_id
        assert replacement.file_no == 2 and replacement.oss_key != old_key
        assert replacement.status == "processing" and pn.next_image_no == 3
    assert old_key in storage.objects


def test_late_ai_copy_after_reclaim_cannot_publish_or_reuse_abandoned_key(
    login_client, postgres_database, storage, cloud
):
    import asyncio

    from app.agents.contracts import ResearchError
    from app.agents.images import CloudResearchImages, WatermarkResult
    from app.agents.jobs import fail_research

    client = login_client()
    source, target = product(client, "LATE-AI-SOURCE"), product(client, "LATE-AI-TARGET")
    claim, info, key = pending_crawl(postgres_database, storage, cloud, source)
    copied_keys = []
    merge_body = []

    class LateCopy:
        def copy(self, source_key, target_key, *args, **kwargs):
            # 当前调用持旧 claim；模拟另一进程已判第三次失败并在预览中回收。
            with postgres_database.sessions.begin() as session:
                assert fail_research(session, claim, "第三次云调用超时")
            merge_body.append(payload(client, source, target))
            cloud.copy(source_key, target_key, *args, **kwargs)
            copied_keys.append(target_key)

    importer = CloudResearchImages(postgres_database.sessions, LateCopy(), storage, None)
    with pytest.raises(ResearchError, match="租约已失效"):
        asyncio.run(
            importer._publish(
                claim,
                {"source_url": "https://example.com/item", "url": "https://example.com/photo.png"},
                info,
                key,
                WatermarkResult(None),
            )
        )
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 0
        assert session.get(PN, UUID(source["id"])).next_image_no == 2
    assert copied_keys[0] in storage.objects
    response = client.post("/api/alias-merges", json=merge_body[0])
    assert response.status_code == 202, response.text


def test_failed_ai_reservation_with_manual_same_hash_takeover_is_not_reclaimed(
    login_client, postgres_database, storage, cloud
):
    from app.agents.jobs import fail_research
    from app.image_schemas import RegisterImageInput
    from app.models import UploadIntent, UploadSession
    from app.services.registration import prepare_intent, publish_intent, reserve_remote_image

    client = login_client()
    source, target = product(client, "TAKEOVER-SOURCE"), product(client, "TAKEOVER-TARGET")
    claim, info, key = pending_crawl(postgres_database, storage, cloud, source)
    actor_id = UUID(source["created_by"])
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == UUID(source["id"])).with_for_update())
        image, _ = reserve_remote_image(session, pn, info, actor_id=None, source="crawl")
        image_id = image.id
        assert fail_research(session, claim, "复制失败")
        ticket = UploadSession(
            user_id=actor_id,
            target_pn_id=pn.id,
            staging_key=key,
            filename="人工接管.png",
            bytes=info.bytes,
            content_type=info.content_type,
            expires_at=now_utc() + timedelta(minutes=5),
        )
        session.add(ticket)
        session.flush()
        ticket_id = ticket.id
    with postgres_database.sessions() as session:
        prepare_intent(
            session,
            actor_id,
            RegisterImageInput(upload_id=ticket_id, pn_id=UUID(source["id"]), source="upload"),
            cloud,
        )
    with postgres_database.sessions.begin() as session:
        intent = session.get(UploadIntent, ticket_id)
        assert intent.image_id == image_id
        intent.attempts = 3
        intent.error = "自动恢复已停止，员工仍可重试"
    body = payload(client, source, target)
    assert client.post("/api/alias-merges", json=body).status_code == 409
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "processing"
        image, _, _, _ = publish_intent(session, ticket_id, cloud, storage)
        assert image.id == image_id and image.status == "gallery"
    with postgres_database.sessions.begin() as session:
        for job in session.scalars(select(AgentJob).where(AgentJob.pn_id == UUID(source["id"]))):
            job.status = "done"
    response = client.post("/api/alias-merges", json=payload(client, source, target))
    assert response.status_code == 202, response.text


@pytest.mark.parametrize("reference", ["completed_intent", "consumed_ticket", "old_image_job"])
def test_reclaim_preserves_all_historical_image_references(
    login_client, postgres_database, storage, cloud, reference
):
    from app.models import UploadIntent, UploadSession

    client = login_client()
    source, target = product(client, "REF-SOURCE"), product(client, "REF-TARGET")
    with postgres_database.sessions() as session:
        image_id = picture(session, storage, source["id"], "orange", status="processing")
        image = session.get(Image, image_id)
        image.source = "crawl"
        if reference == "old_image_job":
            session.add(
                AgentJob(kind="thumbnail", pn_id=image.pn_id, image_id=image.id, status="failed")
            )
        else:
            ticket = UploadSession(
                user_id=UUID(source["created_by"]),
                target_pn_id=image.pn_id,
                staging_key=f"uploads/{uuid4()}.png",
                filename="旧上传.png",
                bytes=image.bytes,
                content_type=image.content_type,
                expires_at=now_utc() - timedelta(minutes=1),
            )
            session.add(ticket)
            session.flush()
            if reference == "completed_intent":
                session.add(
                    UploadIntent(
                        upload_id=ticket.id, image_id=image.id, source_etag="old", status="done"
                    )
                )
            else:
                ticket.consumed_image_id = image.id
        session.commit()
    body = payload(client, source, target)
    assert client.post("/api/alias-merges", json=body).status_code == 409
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "processing"


@pytest.mark.parametrize("protected", ["active_research", "manual_source"])
def test_reclaim_does_not_ignore_live_or_non_crawl_processing_images(
    login_client, postgres_database, storage, protected
):
    client = login_client()
    source, target = product(client, "LIVE-SOURCE"), product(client, "LIVE-TARGET")
    with postgres_database.sessions() as session:
        image_id = picture(session, storage, source["id"], "orange", status="processing")
        image = session.get(Image, image_id)
        if protected == "active_research":
            image.source = "crawl"
            session.scalar(select(AgentJob).where(AgentJob.pn_id == image.pn_id)).status = "queued"
        session.commit()
    body = payload(client, source, target)
    assert client.post("/api/alias-merges", json=body).status_code == 409
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "processing"


def test_merge_refreshes_received_catalog_and_ordered_pn_search(
    login_client, test_app, postgres_database, storage, cloud
):
    from app.services.catalog_search import query_parts

    client = login_client()
    source = product(client, "RECEIVED-ALIAS")
    target = product(client, "RECEIVED-MAIN")

    class Adapter:
        configured = True
        version = "test-receipt-catalog-v1"

        def parse(self, content, filename):
            return [
                dict(
                    row_number=2,
                    pn="RECEIVED-ALIAS",
                    ordered_pn=" ordered-aux ",
                    received_pn="RECEIVED-ALIAS",
                    description="H3C 内存 16GB DDR4 Samsung",
                    grade="good",
                ),
            ]

    test_app.dependency_overrides[get_import_adapter] = lambda: Adapter()
    batch = client.post("/api/imports/preview?filename=synthetic.xlsx", content=b"catalog-merge")
    assert batch.status_code == 201, batch.text
    assert client.post(f"/api/imports/{batch.json()['id']}/confirm").status_code == 200
    merge = start(client, source, target)
    run_merge(postgres_database, storage, cloud)
    assert client.get(f"/api/alias-merges/{merge['id']}").json()["status"] == "applied"
    with postgres_database.sessions() as session:
        main = session.get(PN, UUID(target["id"]))
        old = session.get(PN, UUID(source["id"]))
        assert main.ordered_pns == ["ORDERED-AUX"]
        assert main.brand == "H3C" and main.manufacturer == "Samsung"
        assert main.specs["容量"] == "16 GB"
        assert main.excel_descriptions[0]["sources"][0]["received_pn"] == "RECEIVED-ALIAS"
        assert old.ordered_pns == [] and old.excel_descriptions == []
        for query in ("ORDERED-AUX", "Samsung 16", "RECEIVED-ALIAS"):
            predicate, rank = query_parts(session, query)
            found = list(
                session.scalars(
                    select(PN.id).where(predicate, PN.merged_into_id.is_(None)).order_by(rank)
                )
            )
            assert found == [main.id]
    response = client.get("/api/pn/suggest", params={"q": "ORDERED-AUX"})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [target["id"]]
