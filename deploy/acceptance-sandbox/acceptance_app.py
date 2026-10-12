"""隔离验收入口：真实业务 API/数据库，合成账号/商品，本地图片与识别替身。"""

import asyncio
import hashlib
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException, Request, Response
from PIL import Image
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.services.cloud_images import FakeCloudImages
from app.services.cloud_service import CloudGate
from app.services.storage import MemoryStorage
from app.services.vision import VisionCandidate, VisionResult


def sandbox_settings():
    settings = Settings()
    url = make_url(settings.database_url.get_secret_value())
    if (
        os.environ.get("ACCEPTANCE_SANDBOX") != "isolated-synthetic-only"
        or settings.app_env != "test"
        or url.host != "sandbox-db"
        or url.database != "shop_sandbox"
        or not settings.ai_paused
        or any(
            (
                settings.oss_endpoint,
                settings.cloud_images_url,
                settings.text_model_provider,
                settings.vision_model_provider,
                settings.search_model_provider,
                settings.itsp_catalog_url,
                settings.price_reference_url,
            )
        )
    ):
        raise RuntimeError("sandbox_guard_failed")
    return settings


settings = sandbox_settings()
database = Database(settings)
storage_origin = os.environ.get("SANDBOX_STORAGE_ORIGIN", "")
if storage_origin and not (
    urlsplit(storage_origin).scheme == "https"
    and urlsplit(storage_origin).hostname.endswith(".trycloudflare.com")
    and not urlsplit(storage_origin).username
    and urlsplit(storage_origin).path in ("", "/")
):
    raise RuntimeError("sandbox_storage_origin_invalid")
storage = MemoryStorage(base_url=storage_origin.rstrip("/") + "/sandbox-storage")
gate = CloudGate(database.sessions)
control_path = Path("/sandbox-state/control.json")


def controls():
    return json.loads(control_path.read_text()) if control_path.exists() else {}


class SandboxCloud(FakeCloudImages):
    def __init__(self):
        super().__init__(storage, settings=settings)

    def _before(self, operation):
        state = controls()
        if state.get("pause_on") == operation:
            raise gate.pause("unavailable")
        gate.check()
        time.sleep(min(5, max(0, float(state.get("delay_ms", 0))) / 1000))

    def inspect(self, *args, **kwargs):
        self._before("inspect")
        return super().inspect(*args, **kwargs)

    def recognition(self, *args, **kwargs):
        self._before("recognition")
        return super().recognition(*args, **kwargs)

    def copy(self, *args, **kwargs):
        self._before("copy")
        return super().copy(*args, **kwargs)


class SandboxVision:
    async def recognize_pn(self, image_url, content_type):
        await asyncio.sleep(min(5, max(0, float(controls().get("vision_delay_ms", 200))) / 1000))
        key = parse_qs(urlsplit(image_url).query)["key"][0]
        with Image.open(BytesIO(storage.read_limited(key, 20 * 1024 * 1024))) as image:
            red, green, blue = image.convert("RGB").getpixel((0, 0))
        pn = "00WG691" if blue > red + 30 else "6242R" if green > red + 30 else "6248R"
        return VisionResult(candidates=[VisionCandidate(pn, 0.95)], provider="sandbox")


app = create_app(
    settings,
    database=database,
    storage=storage,
    cloud_images=SandboxCloud(),
    vision=SandboxVision(),
)


base_lifespan = app.router.lifespan_context


@asynccontextmanager
async def sandbox_lifespan(application):
    # MemoryStorage 必须与 API 共用实例；仅验收副本在同进程调持久队列。
    from app.inbox_worker import InboxPool

    async with base_lifespan(application):
        pool = InboxPool(
            database.sessions,
            application.state.cloud_images,
            storage,
            vision=application.state.vision,
            settings=settings,
        )
        pool.start()
        try:
            yield
        finally:
            await asyncio.to_thread(pool.close)


app.router.lifespan_context = sandbox_lifespan


@app.post("/sandbox-storage/upload", status_code=204)
async def upload(request: Request):
    # Production receives this POST in OSS. Keep the isolated substitute stdlib-only.
    body = await request.body()
    if len(body) > 21 * 1024 * 1024:
        raise HTTPException(413, "验收图片过大")
    message = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + request.headers.get("content-type", "") + "\r\n\r\n").encode() + body
    )
    fields, files = {}, []
    for item in message.iter_parts():
        name = item.get_param("name", header="content-disposition")
        value = item.get_payload(decode=True) or b""
        if name == "file":
            files.append((value, item.get_content_type()))
        elif name:
            fields[name] = value.decode("utf-8")
    if len(files) != 1 or len(fields) > 20:
        raise HTTPException(400, "验收图片缺失或字段过多")
    storage.accept_upload(fields, *files[0])
    return Response(status_code=204)


@app.put("/sandbox-storage/part")
async def part(request: Request, token: str, signature: str):
    content = await request.body()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "验收分片过大")
    storage.accept_part(token, signature, content)
    return Response(headers={"ETag": hashlib.md5(content, usedforsecurity=False).hexdigest()})


@app.get("/sandbox-storage/file")
def file(key: str):
    metadata = storage.head(key)
    return Response(storage.read_limited(key, 20 * 1024 * 1024), media_type=metadata.content_type)


def main():
    import sys

    from sqlalchemy import func, select

    from app.auth import hash_password
    from app.models import PN, SKU, User
    from app.models import Image as StoredImage

    action = sys.argv[1]
    if action == "seed":
        with database.sessions.begin() as session:
            if session.scalar(select(func.count()).select_from(User)):
                raise RuntimeError("sandbox_seed_requires_empty_database")
            user = User(
                username="sandbox",
                display_name="隔离验收账号（合成数据）",
                role="admin",
                password_hash=hash_password(os.environ["SANDBOX_PASSWORD"]),
            )
            session.add(user)
            session.flush()
            for pn, brand, category, description in [
                ("XEON.6248R", "Intel", "处理器", "验收样本：24 核处理器"),
                ("XEON.6242R", "Intel", "处理器", "验收样本：20 核处理器"),
                ("00WG691", "Lenovo", "硬盘", "验收样本：600GB SAS 硬盘"),
            ]:
                product = PN(
                    pn_norm=pn,
                    pn_display=pn,
                    brand=brand,
                    category_major=category,
                    summary=description,
                    search_text=f"{pn} {brand} {category} {description}",
                    created_by=user.id,
                )
                session.add(product)
                session.flush()
                session.add_all(
                    [SKU(pn_id=product.id, grade=grade, qty_on_hand=0) for grade in ("good", "bad")]
                )
        print(json.dumps({"seeded": 3, "synthetic_only": True}))
    elif action == "ready":
        control_path.write_text(json.dumps({"delay_ms": 0, "vision_delay_ms": 200}))
        from app.cloud_service_models import CloudServiceState

        now = datetime.now(UTC)
        with database.sessions.begin() as session:
            row = session.get(CloudServiceState, "images")
            if row and row.state == "paused":
                row.next_probe_at = now
        token = gate.claim_probe(now=now)
        if token:
            gate.finish_probe(token, healthy=True, now=now)
        print(json.dumps({"state": "ready", "sandbox_only": True}))
    elif action == "pause-on-copy":
        control_path.write_text(json.dumps({"pause_on": "copy"}))
        print(json.dumps({"pause_on": "copy", "sandbox_only": True}))
    elif action == "slow":
        control_path.write_text(json.dumps({"delay_ms": 1200, "vision_delay_ms": 1500}))
        print(json.dumps({"delays_enabled": True, "sandbox_only": True}))
    elif action == "readback":
        with database.sessions() as session:
            images = session.execute(
                select(PN.pn_norm, func.count(StoredImage.id))
                .join(StoredImage, StoredImage.pn_id == PN.id)
                .group_by(PN.pn_norm)
            ).all()
            print(json.dumps({"images": dict(images), "synthetic_only": True}))
    else:
        raise RuntimeError("unknown_sandbox_action")


if __name__ == "__main__":
    main()
