"""真实图库登记与离线云替身串联，验证抓图发布、人工优先和保留原图。"""

import asyncio
import io
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest
from PIL import Image as PillowImage
from research_test_helpers import request_research
from sqlalchemy import select

from app.agents.images import (
    CloudResearchImages,
    WatermarkRegion,
    WatermarkResult,
    can_auto_publish,
    safe_cleanup_regions,
)
from app.agents.jobs import claim_research
from app.models import PN, AgentRun, Image
from app.services.cloud_images import FakeCloudImages
from app.services.storage import MemoryStorage

SOURCE = "https://vendor.example/products/PN-1"
PHOTO = "https://vendor.example/images/PN-1.jpg"


def picture(color):
    output = io.BytesIO()
    PillowImage.new("RGB", (100, 100), color).save(output, format="PNG")
    return output.getvalue()


class RecordedCloud(FakeCloudImages):
    def __init__(self, storage):
        super().__init__(storage)
        self.storage = storage
        self.color = "red"
        self.after_copy = None
        self.clean_calls = []
        self.protected_calls = []

    def discover_remote_images(self, source_url):
        return [SimpleNamespace(source_url=source_url, url=PHOTO, caption="产品图")]

    def import_remote_image(self, url, staging_key):
        assert url == PHOTO
        self.storage.put_if_absent(staging_key, picture(self.color), "image/png")
        return self.inspect(staging_key, "image/png")

    def clean_remote_image(self, source_key, target_key, regions, **arguments):
        assert source_key.startswith("img/")
        self.clean_calls.append(regions)
        self.protected_calls.append(arguments.get("protected_regions"))
        self.storage.put_if_absent(target_key, picture("blue"), "image/png")
        return self.inspect(target_key, "image/png")

    def copy(self, *args, **kwargs):
        result = super().copy(*args, **kwargs)
        if self.after_copy:
            callback, self.after_copy = self.after_copy, None
            callback()
        return result


class RecordedInspector:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    async def inspect(self, url, **context):
        self.calls.append((url, context))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def clean():
    return WatermarkResult(
        False,
        0.95,
        tokens=5,
        matches_product=True,
        match_confidence=0.95,
        quality_ok=True,
        quality_confidence=0.95,
        observed_pn="AI-IMAGE-1",
        identity_conflict=False,
    )


def watermarked():
    return WatermarkResult(
        True,
        0.95,
        tokens=5,
        matches_product=True,
        match_confidence=0.95,
        quality_ok=True,
        quality_confidence=0.95,
        observed_pn="AI-IMAGE-1",
        identity_conflict=False,
        regions=(WatermarkRegion(x=0.01, y=0.01, width=0.1, height=0.1, kind="overlay_watermark"),),
    )


def test_visual_publish_and_cleanup_cannot_bypass_minimum_threshold():
    for score in (0.69, 0.7):
        assert not can_auto_publish(item(confidence=score), clean(), 0.1, pn="AI-IMAGE-1")
        for name in ("confidence", "match_confidence", "quality_confidence"):
            assert not can_auto_publish(
                item(), replace(clean(), **{name: score}), 0.1, pn="AI-IMAGE-1"
            )
            assert (
                safe_cleanup_regions(replace(watermarked(), **{name: score}), 0.1, pn="AI-IMAGE-1")
                == []
            )


def setup(login_client, database, results):
    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-IMAGE-1"}).json()["id"])
    request_research(client, pn_id)
    with database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    storage = MemoryStorage("https://offline-oss.example")
    cloud = RecordedCloud(storage)
    inspector = RecordedInspector(results)
    importer = CloudResearchImages(database.sessions, cloud, storage, inspector)
    return client, pn_id, claim, cloud, inspector, importer


def item(**changes):
    return {
        "url": PHOTO,
        "source_url": SOURCE,
        "confidence": 0.95,
        "has_foreign_watermark": False,
        "eligible": True,
        **changes,
    }


def test_two_confirmed_photos_join_empty_gallery_without_application_bytes(
    login_client, postgres_database
):
    _, pn_id, claim, cloud, inspector, importer = setup(
        login_client, postgres_database, [clean(), clean()]
    )
    first = asyncio.run(importer.import_image(claim, item()))
    cloud.color = "green"
    second = asyncio.run(importer.import_image(claim, item()))
    assert first["status"] == second["status"] == "gallery"
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.has_image and pn.gallery_revision == 2
        images = session.scalars(select(Image).order_by(Image.file_no)).all()
        assert [image.filename for image in images] == ["AI-IMAGE-1_1.png", "AI-IMAGE-1_2.png"]
        run = session.get(AgentRun, claim.run_id)
        assert run.cost_tokens == 10
        assert all(
            entry["visual"]["observed_pn"] == "AI-IMAGE-1"
            for entry in run.result["imported_images"]
        )
    assert all(url.startswith("https://") and "data:" not in url for url, _ in inspector.calls)


@pytest.mark.parametrize(
    "visual",
    [
        WatermarkResult(
            False,
            0.95,
            matches_product=False,
            match_confidence=0.95,
            quality_ok=True,
            quality_confidence=0.95,
            observed_pn="AI-IMAGE-1",
            identity_conflict=False,
        ),
        WatermarkResult(
            False,
            0.95,
            matches_product=True,
            match_confidence=0.95,
            quality_ok=False,
            quality_confidence=0.95,
            observed_pn="AI-IMAGE-1",
            identity_conflict=False,
        ),
        ValueError("model unavailable"),
    ],
)
def test_uncertain_or_wrong_product_kept_as_candidate(login_client, postgres_database, visual):
    _, pn_id, claim, _, _, importer = setup(login_client, postgres_database, [visual])
    output = asyncio.run(importer.import_image(claim, item()))
    assert output["status"] == "candidate"
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).has_image is False


def test_human_gallery_change_is_sticky_for_remaining_run(login_client, postgres_database):
    _, pn_id, claim, cloud, _, importer = setup(login_client, postgres_database, [clean(), clean()])

    def edit():
        with postgres_database.sessions.begin() as session:
            pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update())
            pn.gallery_revision += 1

    cloud.after_copy = edit
    assert asyncio.run(importer.import_image(claim, item()))["status"] == "candidate"
    cloud.color = "green"
    assert asyncio.run(importer.import_image(claim, item()))["status"] == "candidate"


def test_cleanup_preserves_original_and_rechecks_two_images(
    login_client, postgres_database, monkeypatch
):
    _, pn_id, claim, cloud, inspector, importer = setup(
        login_client, postgres_database, [watermarked(), clean()]
    )
    cloud_operations = []
    cloud_call = importer._cloud_call

    async def record_cloud_call(operation, *args, **kwargs):
        cloud_operations.append(operation.__name__)
        return await cloud_call(operation, *args, **kwargs)

    monkeypatch.setattr(importer, "_cloud_call", record_cloud_call)
    assert asyncio.run(importer.discover_images(SOURCE)) == [PHOTO]
    result = asyncio.run(
        importer.import_image(claim, item(has_foreign_watermark=True, eligible=False))
    )
    assert result["status"] == "gallery"
    with postgres_database.sessions() as session:
        original = session.get(Image, UUID(result["preserved_original_image_id"]))
        assert original.status == "candidate" and original.has_foreign_watermark
        assert original.oss_key in cloud.storage.objects
        derived = session.get(Image, UUID(result["image_id"]))
        assert derived.sha256 != original.sha256 and derived.status == "gallery"
    assert cloud.clean_calls
    assert inspector.calls[1][1]["original_url"] == inspector.calls[0][0]
    assert cloud_operations == [
        "discover_remote_images",
        "import_remote_image",
        "recognition",
        "copy",
        "clean_remote_image",
        "recognition",
        "copy",
    ]


def test_bad_cleanup_remains_candidate_and_never_removes_original(login_client, postgres_database):
    ruined = WatermarkResult(
        False,
        0.95,
        matches_product=True,
        match_confidence=0.95,
        quality_ok=False,
        quality_confidence=0.95,
        observed_pn="AI-IMAGE-1",
        identity_conflict=False,
    )
    _, pn_id, claim, cloud, _, importer = setup(
        login_client, postgres_database, [watermarked(), ruined]
    )
    result = asyncio.run(
        importer.import_image(claim, item(has_foreign_watermark=True, eligible=False))
    )
    assert result["status"] == "candidate"
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).has_image is False
        assert len(session.scalars(select(Image)).all()) == 2


def test_ai_duplicate_never_resurrects_human_deleted_image(login_client, postgres_database):
    _, pn_id, claim, _, _, importer = setup(login_client, postgres_database, [clean(), clean()])
    original = asyncio.run(importer.import_image(claim, item()))
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, UUID(original["image_id"]))
        image.status = "deleted"
        pn = session.get(PN, pn_id)
        pn.gallery_revision += 1
        pn.has_image = False
    repeated = asyncio.run(importer.import_image(claim, item()))
    assert repeated["status"] == "deleted"
    assert repeated["image_id"] == original["image_id"]


def test_expired_lease_after_cloud_copy_cannot_publish(login_client, postgres_database):
    from uuid import uuid4

    from app.agents.contracts import ResearchError
    from app.models import AgentJob

    _, pn_id, claim, cloud, _, importer = setup(login_client, postgres_database, [clean()])

    def supersede():
        with postgres_database.sessions.begin() as session:
            session.get(AgentJob, claim.id).lease_token = uuid4()

    cloud.after_copy = supersede
    with pytest.raises(ResearchError, match="租约已失效"):
        asyncio.run(importer.import_image(claim, item()))
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).has_image is False
        assert session.scalar(select(Image)).status == "processing"


def test_cleanup_passes_all_product_and_uncertain_regions(login_client, postgres_database):
    from dataclasses import replace

    label = WatermarkRegion(x=0.5, y=0.5, width=0.1, height=0.1, kind="product_label")
    uncertain = WatermarkRegion(x=0.7, y=0.7, width=0.1, height=0.1, kind="uncertain")
    visual = watermarked()
    visual = replace(visual, regions=(*visual.regions, label, uncertain))
    _, _, claim, cloud, _, importer = setup(login_client, postgres_database, [visual, clean()])
    asyncio.run(importer.import_image(claim, item(has_foreign_watermark=True, eligible=False)))
    assert cloud.protected_calls == [[label.model_dump(), uncertain.model_dump()]]


@pytest.mark.parametrize(
    "observed_pn,conflict", [(None, False), ("AI-IMAGE-1.2", False), ("AI-IMAGE-1", True)]
)
def test_unreadable_or_conflicting_pn_preserves_original_as_candidate(
    login_client, postgres_database, observed_pn, conflict
):
    from dataclasses import replace

    visual = replace(clean(), observed_pn=observed_pn, identity_conflict=conflict)
    _, pn_id, claim, cloud, _, importer = setup(login_client, postgres_database, [visual])
    output = asyncio.run(importer.import_image(claim, item()))
    assert output["status"] == "candidate"
    assert output["visual"]["observed_pn"] == observed_pn
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        image = session.get(Image, UUID(output["image_id"]))
        assert pn.has_image is False
        assert image.source_url == SOURCE and image.oss_key in cloud.storage.objects
    assert not cloud.clean_calls


@pytest.mark.parametrize(
    "pause_at",
    ["import_response_lost", "recognition", "copy_after_write", "copy_after_write_source_gone"],
)
def test_cloud_pause_resumes_same_staged_bytes_without_fetching_again(
    login_client, postgres_database, pause_at
):
    from app.agents.jobs import defer_research
    from app.services.cloud_service import CloudPaused

    _, pn_id, claim, cloud, inspector, importer = setup(
        login_client, postgres_database, [clean(), clean()]
    )
    fetches = []
    original_import = cloud.import_remote_image
    original_copy = cloud.copy
    original_recognition = cloud.recognition
    interrupted = False

    def counted_import(*args):
        nonlocal interrupted
        fetches.append(args)
        result = original_import(*args)
        if pause_at == "import_response_lost" and not interrupted:
            interrupted = True
            raise CloudPaused("debt")
        return result

    def copy_then_lose_response(*args, **kwargs):
        nonlocal interrupted
        result = original_copy(*args, **kwargs)
        if pause_at.startswith("copy_after_write") and not interrupted:
            interrupted = True
            if pause_at == "copy_after_write_source_gone":
                cloud.storage.delete_staging(args[0])
            raise CloudPaused("debt")
        return result

    def blocked_recognition(*args, **kwargs):
        nonlocal interrupted
        if pause_at == "recognition" and not interrupted:
            interrupted = True
            raise CloudPaused("debt")
        return original_recognition(*args, **kwargs)

    cloud.import_remote_image = counted_import
    cloud.copy = copy_then_lose_response
    cloud.recognition = blocked_recognition
    try:
        with pytest.raises(CloudPaused):
            asyncio.run(importer.import_image(claim, item()))
        with postgres_database.sessions.begin() as session:
            assert defer_research(session, claim, CloudPaused("debt"))
        with postgres_database.sessions.begin() as session:
            resumed = claim_research(session, 0.7)
            assert resumed.run_id == claim.run_id and resumed.attempt == claim.attempt
        result = asyncio.run(importer.import_image(resumed, item()))
        assert result["status"] == "candidate"
        assert len(fetches) == 1
        with postgres_database.sessions() as session:
            images = session.scalars(select(Image).where(Image.pn_id == pn_id)).all()
            assert len(images) == 1 and images[0].status == "candidate"
            assert cloud.storage.objects[images[0].oss_key] == picture("red")
            assert images[0].source_url == SOURCE
            assert not session.get(PN, pn_id).has_image
    finally:
        importer.close()
