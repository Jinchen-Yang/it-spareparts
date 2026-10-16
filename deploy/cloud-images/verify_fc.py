"""用合成图片验证真实 OSS/FC 链路；仅删除本次生成且已记录的测试对象。"""

import argparse
import hashlib
import io
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import oss2
import requests
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from deploy_fc import read_env  # noqa: E402

from app.config import Settings  # noqa: E402
from app.services.cloud_images import CloudBundleFile, HTTPCloudImages  # noqa: E402
from app.services.storage import create_storage  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-env", required=True)
    parser.add_argument("--credentials-env", required=True)
    parser.add_argument("--deployment-receipt", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args()
    env = read_env(args.runtime_env)
    env["CLOUD_IMAGES_URL"] = json.loads(Path(args.deployment_receipt).read_text())["url"]
    settings = Settings(**{key.lower(): value for key, value in env.items()})
    cloud, storage = HTTPCloudImages(settings), create_storage(settings)
    credentials = read_env(args.credentials_env)
    bucket = oss2.Bucket(
        oss2.Auth(
            credentials["ALIBABA_CLOUD_ACCESS_KEY_ID"],
            credentials["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
        ),
        env["OSS_ENDPOINT"],
        env["OSS_BUCKET"],
    )
    run_id = uuid.uuid4().hex
    image = Image.new("RGB", (800, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 80, 780, 350), fill="#1684a5")
    draw.text((20, 20), "IT-SHOP SYNTHETIC FC CHECK " + run_id, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    staging, original = f"uploads/verification/{run_id}.png", f"img/verification/{run_id}.png"
    thumbnail = f"thumb/verification/{run_id}.webp"
    cleanup = [staging, original, thumbnail, f"vision/v2/{digest}.jpg"]
    checks = []
    try:
        response = requests.post(
            env["CLOUD_IMAGES_URL"].rstrip("/") + "/v1/process", json={}, timeout=90
        )
        assert response.status_code == 401, f"unsigned request: {response.status_code}"
        checks.append("unsigned_request_rejected")
        form = storage.sign_upload(
            staging, len(data), "image/png", datetime.now(UTC) + timedelta(minutes=5)
        )
        response = requests.post(
            form.url,
            data=form.fields,
            files={"file": ("synthetic.png", data, "image/png")},
            headers={"Origin": "https://shop.ybwznt.com"},
            timeout=90,
        )
        assert response.status_code in (200, 204), f"direct upload: {response.status_code}"
        assert response.headers.get("Access-Control-Allow-Origin") == "https://shop.ybwznt.com"
        checks.append("v4_direct_upload_and_cors")
        inspected = cloud.inspect(staging, "image/png")
        assert (inspected.sha256, inspected.width, inspected.height) == (digest, 800, 400)
        checks.append("full_decode_sha256")
        cloud.copy(
            staging,
            original,
            inspected.source_etag,
            sha256=digest,
            content_type="image/png",
            expected_bytes=len(data),
        )
        cloud.copy(
            staging,
            original,
            inspected.source_etag,
            sha256=digest,
            content_type="image/png",
            expected_bytes=len(data),
        )
        assert bucket.get_object(original).read() == data
        checks.append("immutable_copy_and_retry")
        cloud.thumbnail(original, thumbnail, expected_sha256=digest, expected_bytes=len(data))
        assert Image.open(io.BytesIO(bucket.get_object(thumbnail).read())).format == "WEBP"
        checks.append("thumbnail")
        recognition = cloud.recognition(original, "image/png")
        assert recognition.key == f"vision/v2/{digest}.jpg"
        recognized = Image.open(io.BytesIO(bucket.get_object(recognition.key).read()))
        assert recognized.format == "JPEG"
        # 识别副本长边 1600（v2）：云端仍可完整解码且尺寸受控。
        assert max(recognized.size) <= 1600
        checks.append("vision_copy")
        files = [CloudBundleFile(original, digest, len(data), "synthetic.png")]
        for watermark in (None, "亚博威测试"):
            bundle_id = str(uuid.uuid4())
            cleanup.append(f"bundle/{bundle_id}/part-1.zip")
            result = cloud.bundle(bundle_id, 1, files, watermark_text=watermark)
            payload = bucket.get_object(result.key).read()
            assert hashlib.sha256(payload).hexdigest() == result.sha256
            with ZipFile(io.BytesIO(payload)) as archive:
                assert archive.namelist() == ["synthetic.png"]
                bundled_image = archive.read("synthetic.png")
                if watermark is None:
                    assert bundled_image == data
                else:
                    assert bundled_image != data
                    assert Image.open(io.BytesIO(bundled_image)).size == (800, 400)
            checks.append("watermarked_bundle" if watermark else "original_bundle")
        print(json.dumps({"checks": checks, "passed": len(checks)}))
    finally:
        for key in cleanup:
            bucket.delete_object(key)
        Path(args.receipt).write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "checks": checks,
                    "test_objects_removed": len(cleanup),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
