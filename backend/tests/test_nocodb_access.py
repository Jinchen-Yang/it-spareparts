"""同源原生协作表不能通过独立静态/API路径绕过网站管理员权限。"""

import pytest

from app.main import create_app
from app.models import User
from app.services.storage import MemoryStorage


@pytest.fixture
def test_app(postgres_settings, postgres_database, users):
    return create_app(postgres_settings, database=postgres_database, storage=MemoryStorage())


def test_nocodb_gate_requires_live_admin_session(client, login_client, postgres_database, users):
    path = "/api/nocodb/access"
    assert client.get(path).status_code == 401
    assert login_client("staff").get(path).status_code == 403
    admin = login_client()
    response = admin.get(path)
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    with postgres_database.sessions.begin() as session:
        session.get(User, users["admin"].id).active = False
    assert admin.get(path).status_code == 401


def test_native_image_redirect_rechecks_permission_gallery_and_soft_delete(
    client, login_client, postgres_database, test_app
):
    from uuid import UUID

    from test_alias_merges import picture

    from app.models import Image, now_utc

    admin = login_client()
    pn = admin.post("/api/pn", json={"pn_display": "NATIVE-PHOTO"}).json()
    storage = test_app.state.storage
    with postgres_database.sessions() as session:
        image_id = picture(session, storage, pn["id"], "red")
        image = session.get(Image, image_id)
        image.thumb_key = image.oss_key + ".thumb.webp"
        thumb_key, original_key = image.thumb_key, image.oss_key
        session.commit()
    path = f"/api/nocodb/images/{image_id}"
    assert client.get(path, follow_redirects=False).status_code == 401
    assert login_client("staff").get(path, follow_redirects=False).status_code == 403
    response = admin.get(path, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == storage.signed_get(thumb_key)
    assert response.headers["cache-control"] == "private, no-store"
    assert response.content == b""
    with postgres_database.sessions.begin() as session:
        session.get(Image, image_id).thumbnail_status = "pending"
    assert admin.get(path, follow_redirects=False).headers["location"] == storage.signed_get(
        original_key
    )
    for status in ["candidate", "processing", "deleted"]:
        with postgres_database.sessions.begin() as session:
            session.get(Image, image_id).status = status
        assert admin.get(path, follow_redirects=False).status_code == 404
    with postgres_database.sessions.begin() as session:
        image = session.get(Image, image_id)
        image.status = "gallery"
        image.deleted_at = now_utc()
    assert admin.get(path, follow_redirects=False).status_code == 404
    assert admin.get(f"/api/nocodb/images/{UUID(int=0)}", follow_redirects=False).status_code == 404
