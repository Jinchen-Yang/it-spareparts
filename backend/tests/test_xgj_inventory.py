from sqlalchemy import select

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image
from app.xianguanjia_models import XgjPublishJob, XianguanjiaCategory


def test_admin_queues_listing_for_local_inventory(
    login_client, postgres_database, users, monkeypatch
):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: False))
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="TEST-PN",
            pn_display="TEST-PN",
            summary="内存描述",
            created_by=users["admin"].id,
        )
        session.add(pn)
        session.flush()
        sku = SKU(pn_id=pn.id, grade="good", qty_on_hand=4)
        session.add_all(
            [
                sku,
                Image(
                    pn_id=pn.id,
                    file_no=1,
                    filename="test.jpg",
                    oss_key="test.jpg",
                    width=800,
                    height=800,
                    bytes=100,
                    content_type="image/jpeg",
                    sha256="a" * 64,
                    source="upload",
                ),
                XianguanjiaCategory(category_id=0, channel_cat_id="memory", name="电脑内存"),
            ]
        )
        session.flush()
        sku_id = sku.id

    admin = login_client()
    path = "/api/cycle-sell/inventory"
    staff = login_client("staff")
    assert staff.get(path).status_code == 403
    assert staff.get("/api/cycle-sell/store-listings").status_code == 403
    inventory = admin.get(path, params={"q": "TEST-PN"})
    assert inventory.status_code == 200
    (row,) = inventory.json()["items"]
    assert (row["stock"], row["description"], row["state"]) == (4, "内存描述", "unlisted")
    assert row["images"]
    publish = f"{path}/{sku_id}/publish"
    valid = {"quantity": 2, "price": 1200, "category_id": "memory"}
    assert inventory.json()["enabled"] is False
    assert admin.post(publish, json=valid).status_code == 503
    assert admin.get(path).json()["items"][0]["state"] == "unlisted"
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    assert (
        admin.post(
            publish, json={"quantity": 5, "price": 1200, "category_id": "memory"}
        ).status_code
        == 409
    )
    assert admin.post(publish, json=valid).status_code == 202
    assert admin.post(publish, json=valid).status_code == 409
    (row,) = admin.get(path).json()["items"]
    assert (row["state"], row["stock"], row["quantity"], row["price"]) == ("queued", 4, 2, 1200)

    with postgres_database.sessions.begin() as session:
        job = session.scalar(select(XgjPublishJob))
        job.status = "done"
        listing = session.get(CycleSellListing, job.listing_id)
        listing.external_listing_id = "100"
        listing.publish_status = "published"
        listing.publish_detail = {**listing.publish_detail, "request": job.request}
        session.get(SKU, sku_id).qty_on_hand = 1

    price_only = {**valid, "price": 1300, "expected_quantity": 2, "expected_price": 1200}
    stale = admin.post(publish, json={**price_only, "expected_quantity": 3})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "挂牌价量已更新，请刷新后确认"
    accepted = admin.post(publish, json=price_only)
    assert accepted.status_code == 202, accepted.text
