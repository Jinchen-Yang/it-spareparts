"""电脑上传按完整文件名匹配 PN；不创建商品、上传票据或后台任务。"""

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.sql import Select

from app.models import PN, SKU, AgentJob, AuditLog, Image, UploadSession
from app.services.pn import pn_from_filename

MATCH_URL = "/api/uploads/match"


@pytest.mark.parametrize(
    ("filename", "raw_pn", "pn_norm"),
    [
        ("h200.jpg", "h200", "H200"),
        ("h200.JPEG", "h200", "H200"),
        ("h200.PnG", "h200", "H200"),
        ("h200.wEbP", "h200", "H200"),
        (" h200 .png", " h200 ", "H200"),
        ("h200.png ", "h200.png ", "H200.PNG"),
        ("h200.jpg\n", "h200.jpg\n", "H200.JPG"),
        ("H200-SAS", "H200-SAS", "H200-SAS"),
        ("h200.tiff", "h200.tiff", "H200.TIFF"),
        ("h200.tar.png", "h200.tar", "H200.TAR"),
        ("h200.jpg.webp", "h200.jpg", "H200.JPG"),
        ("h200 (1).jpg", "h200 (1)", "H200 (1)"),
        ("H200-SAS_固件1_002.jpg", "H200-SAS_固件1_002", "H200-SAS_固件1_002"),
        ("\t ab\u00a0  12 .png", "\t ab\u00a0  12 ", "AB 12"),
        (".jpg", "", ""),
    ],
)
def test_filename_rule_only_removes_one_known_final_extension(filename, raw_pn, pn_norm):
    assert pn_from_filename(filename) == (raw_pn, pn_norm)


@pytest.mark.parametrize("hyphen", list("‐‑‒–—―−﹘﹣－"))
def test_filename_normalizes_unicode_hyphens_without_losing_raw_name(hyphen):
    raw = f"h200{hyphen}sas"
    assert pn_from_filename(f"{raw}.jpg") == (raw, "H200-SAS")


def test_filename_normalization_preserves_whole_part_number_and_internal_spaces():
    assert pn_from_filename("H200.jpg")[1] != pn_from_filename("H200-SAS.jpg")[1]
    assert pn_from_filename("AB 12.jpg")[1] != pn_from_filename("AB12.jpg")[1]
    assert pn_from_filename("H200 (1).jpg")[1] != pn_from_filename("H200.jpg")[1]


def create_pn(client, pn_display, **fields):
    response = client.post("/api/pn", json={"pn_display": pn_display, **fields})
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.postgres
def test_matching_requires_login_and_csrf(client, login_client):
    payload = {"filenames": ["H200.jpg"]}
    assert client.post(MATCH_URL, json=payload).status_code == 401
    authenticated = login_client("staff")
    token = authenticated.headers.pop("X-CSRF-Token")
    assert authenticated.post(MATCH_URL, json=payload).status_code == 403
    assert (
        authenticated.post(
            MATCH_URL, json=payload, headers={"X-CSRF-Token": "wrong-token"}
        ).status_code
        == 403
    )
    authenticated.headers["X-CSRF-Token"] = token
    assert authenticated.post(MATCH_URL, json=payload).status_code == 200


@pytest.mark.postgres
def test_matching_is_exact_preserves_order_duplicates_and_original_filenames(login_client):
    client = login_client("staff")
    sas = create_pn(client, "H200-SAS", brand="新华三", category_major="存储")
    spaced = create_pn(client, "AB 12")
    unspaced = create_pn(client, "AB12")
    filenames = [
        "H200.jpg",
        "h200−sas.JPEG",
        "AB 12.png",
        "AB12.png",
        "H200-SAS (1).jpg",
        "H200-SAS.jpg",
        "h200−sas.JPEG",
        "\t ab\u00a0  12 .png",
        "unknown.PNG",
    ]
    response = client.post(MATCH_URL, json={"filenames": filenames})
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["filename"] for item in items] == filenames
    assert [item["pn"]["id"] if item["pn"] else None for item in items] == [
        None,
        sas["id"],
        spaced["id"],
        unspaced["id"],
        None,
        sas["id"],
        sas["id"],
        spaced["id"],
        None,
    ]
    assert items[1] == items[6]
    assert items[7]["raw_pn"] == "\t ab\u00a0  12 "
    assert items[7]["pn_norm"] == "AB 12"
    assert items[0]["raw_pn"] == "H200"
    assert items[4]["pn_norm"] == "H200-SAS (1)"
    assert items[1]["pn"] == {
        "id": sas["id"],
        "pn_display": "H200-SAS",
        "pn_norm": "H200-SAS",
        "brand": "新华三",
        "category_major": "存储",
    }
    assert all(set(item) == {"filename", "raw_pn", "pn_norm", "pn"} for item in items)


@pytest.mark.postgres
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"filenames": []},
        {"filenames": ["PN.jpg"] * 201},
        {"filenames": [""]},
        {"filenames": [" \t\u00a0 "]},
        {"filenames": ["a" * 256]},
        {"filenames": ["directory/PN.jpg"]},
        {"filenames": [r"directory\PN.jpg"]},
        {"filenames": ["PN\x00.jpg"]},
        {"filenames": [None]},
        {"filenames": [123]},
        {"filenames": None},
        {"filenames": ["PN.jpg"], "unknown": True},
    ],
)
def test_invalid_matching_inputs_are_rejected(login_client, payload):
    assert login_client().post(MATCH_URL, json=payload).status_code == 422


@pytest.mark.postgres
def test_batch_of_200_uses_one_pn_query_and_keeps_every_result(login_client, postgres_database):
    client = login_client()
    created = create_pn(client, "KNOWN")
    filenames = ["KNOWN.jpg", "a" * 255] + [f"UNMATCHED-{index}.png" for index in range(198)]
    pn_queries = []

    def capture_pn_queries(connection, clause, multiparams, params, execution_options):
        if isinstance(clause, Select) and any(
            source.is_derived_from(PN.__table__) for source in clause.get_final_froms()
        ):
            pn_queries.append(clause)

    event.listen(postgres_database.engine, "before_execute", capture_pn_queries)
    try:
        response = client.post(MATCH_URL, json={"filenames": filenames})
    finally:
        event.remove(postgres_database.engine, "before_execute", capture_pn_queries)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["filename"] for item in items] == filenames
    assert items[0]["pn"]["id"] == created["id"]
    assert all(item["pn"] is None for item in items[1:])
    assert len(pn_queries) == 1


@pytest.mark.postgres
def test_matching_never_creates_pn_uploads_images_or_jobs(login_client, postgres_database):
    client = login_client()
    create_pn(client, "EXISTING")
    tables = (PN, SKU, UploadSession, Image, AgentJob, AuditLog)
    with postgres_database.sessions() as session:
        before = [session.scalar(select(func.count()).select_from(model)) for model in tables]
    response = client.post(
        MATCH_URL, json={"filenames": ["EXISTING.jpg", "NEW-PN.jpg", ".png", " .jpg"]}
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items[0]["pn"] is not None
    assert all(item["pn"] is None for item in items[1:])
    assert items[2]["raw_pn"] == ""
    assert items[2]["pn_norm"] == ""
    assert items[3]["raw_pn"] == " "
    assert items[3]["pn_norm"] == ""
    with postgres_database.sessions() as session:
        after = [session.scalar(select(func.count()).select_from(model)) for model in tables]
    assert after == before


@pytest.mark.postgres
def test_invalid_unicode_filename_returns_validation_error(login_client):
    response = login_client().post(
        MATCH_URL,
        content=b'{"filenames":["\\ud800.jpg"]}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
