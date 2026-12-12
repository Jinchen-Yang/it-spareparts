"""整机池图片批量代理的权限和两个宿主的共同契约。"""

from urllib.parse import quote

import httpx
import pytest
from app.api.model_parts_images import router
from app.api.part_gallery import get_gallery_client
from app.auth import current_identity
from app.services.shop_gallery_client import ShopGalleryClient
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def gallery_app():
    app = FastAPI()
    app.include_router(router, prefix="/api")
    return app


def login_as(gallery_app, allowed=True):
    gallery_app.dependency_overrides[current_identity] = lambda: {
        "sub": "王五",
        "role": "sales",
        "perms": {"page_parts": allowed},
    }


def connect(gallery_app, handler):
    gallery_app.dependency_overrides[get_gallery_client] = lambda: ShopGalleryClient(
        "http://shop.invalid", "gallery-only", transport=httpx.MockTransport(handler)
    )


def test_batch_forwards_logged_in_actor_and_one_query(gallery_app):
    login_as(gallery_app)
    ids = ["29", "3", "29"]
    rows = [
        {
            "partId": part_id,
            "imageUrl": "https://images.test/full" if part_id == "29" else None,
            "thumbnailUrl": None,
        }
        for part_id in ids
    ]
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(200, json={"items": rows})

    connect(gallery_app, reply)
    with TestClient(gallery_app) as client:
        response = client.post("/api/model-parts/images", json={"partIds": ids})
        assert response.status_code == 200, response.text
        assert response.json() == {"items": rows}
        assert response.headers["cache-control"] == "no-store"
        assert client.post("/api/model-parts/images", json={"partIds": []}).json() == {
            "items": []
        }
    (request,) = requests
    assert request.method == "GET"
    assert request.url.path == "/api/integrations/gallery/model-parts/images"
    assert request.url.params["partIds"] == "29,3,29"
    assert request.headers["authorization"] == "Bearer gallery-only"
    assert request.headers["x-actor-user"] == quote("王五")


@pytest.mark.parametrize(
    "status,rows",
    [
        (503, []),
        (200, []),
        (200, [{"partId": "20", "imageUrl": None, "thumbnailUrl": None}]),
        (
            200,
            [{"partId": "29", "imageUrl": "javascript:alert()", "thumbnailUrl": None}],
        ),
    ],
)
def test_batch_refuses_invalid_or_unavailable_gallery(gallery_app, status, rows):
    login_as(gallery_app)
    connect(gallery_app, lambda request: httpx.Response(status, json={"items": rows}))
    with TestClient(gallery_app) as client:
        response = client.post("/api/model-parts/images", json={"partIds": ["29"]})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


def test_batch_requires_page_access_and_bounds_request(gallery_app):
    def unexpected(request):
        pytest.fail("Unauthorized or invalid input was sent to Shop")

    connect(gallery_app, unexpected)
    with TestClient(gallery_app) as client:
        path = "/api/model-parts/images"
        assert client.post(path, json={"partIds": ["1"]}).status_code == 401
        login_as(gallery_app, False)
        assert client.post(path, json={"partIds": ["1"]}).status_code == 403
        login_as(gallery_app)
        for invalid in (["1"] * 101, ["01"], ["x"], [str(2**31)]):
            assert client.post(path, json={"partIds": invalid}).status_code == 422


def test_excel_proxy_validates_identity_and_skips_invalid_photo():
    from base64 import b64encode
    from io import BytesIO

    from app.services.model_parts_images import fetch_model_part_thumbnails
    from PIL import Image

    jpeg = BytesIO()
    Image.new("RGB", (64, 48)).save(jpeg, format="JPEG")
    good = b64encode(jpeg.getvalue()).decode()

    def fetch(request):
        assert request.url.path.endswith("/model-parts/thumbnails")
        assert request.url.params["partIds"] == "1,2"
        assert request.headers["X-Actor-User"] == "reader"
        return httpx.Response(
            200,
            json={
                "items": [
                    {"partId": "1", "jpeg": good},
                    {"partId": "2", "jpeg": "broken"},
                ]
            },
        )

    client = ShopGalleryClient(
        "http://shop.invalid", "test", transport=httpx.MockTransport(fetch)
    )
    assert fetch_model_part_thumbnails(client, ["1", "2"], "reader") == {
        "1": jpeg.getvalue()
    }
    wrong = ShopGalleryClient(
        "http://shop.invalid",
        "test",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200, json={"items": [{"partId": "2", "jpeg": good}]}
            )
        ),
    )
    assert fetch_model_part_thumbnails(wrong, ["1"], "reader") == {}
