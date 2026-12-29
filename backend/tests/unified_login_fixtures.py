"""D-0088 合成双端人员。在 test_unified_identity.site 的独占库内安装真实收口脚本。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import auth
from app.models.system import SysUser
from tests.test_unified_identity import COOKIE, PASSWORD

LOGIN = "/api/auth/login"
ACK = "/api/unified/login-notice/ack"
SHOP_PASSWORD = "shop-synthetic-password"
CUTOVER = datetime.fromisoformat("2026-12-29T00:55:00+08:00")
HISTORIC = CUTOVER - timedelta(days=3)
SQL = Path(__file__).parents[2] / "ops/unified/sql/12_login_transition.sql"


@dataclass(frozen=True)
class Pair:
    uid: int
    sid: UUID
    username: str


def old_pair(
    db, *, username="member", display="陈示例", shop_password=SHOP_PASSWORD,
    shop_role="user", shop_name=None, shop_username=None,
) -> Pair:
    user = db.scalar(select(SysUser).where(SysUser.username == username))
    if not user:
        user = SysUser(username=username, role="readonly", password_hash=auth.hash_password(PASSWORD))
        db.add(user)
    user.display_name = display
    user.created_at = HISTORIC
    user.last_login_at = HISTORIC
    db.flush()
    pair = Pair(user.id, uuid4(), username)
    db.execute(text("""
        INSERT INTO shop.users(id, username, password_hash, display_name, role,
                               active, can_view_purchase, created_at)
        VALUES (:id, :login, :verifier, :name, :role, true, :purchase, :created)
    """), {
        "id": pair.sid, "login": shop_username or username,
        "verifier": PasswordHasher().hash(shop_password),
        "name": display if shop_name is None else shop_name, "role": shop_role,
        "purchase": shop_role == "user", "created": HISTORIC,
    })
    db.execute(text("INSERT INTO shop.auth_session(user_id) VALUES (:id)"), {"id": pair.sid})
    db.execute(text("""
        INSERT INTO unified.memberships(user_id, shop_user_id, itsp, shop)
        VALUES (:uid, :sid, true, true)
    """), {"uid": pair.uid, "sid": pair.sid})
    db.commit()
    return pair


def install(db) -> None:
    """独占库不创建集群级角色。DDL 与登记在同一事务中执行。"""
    sql = SQL.read_text("utf-8").replace("SET LOCAL ROLE unified_owner;", "")
    for name in ("unified_owner", "itsp_app", "shop_app"):
        sql = sql.replace(f" TO {name};", " TO CURRENT_USER;")
    db.flush()
    with db.connection().connection.driver_connection.cursor() as cursor:
        cursor.execute(sql.replace("BEGIN;", "").replace("COMMIT;", ""))
    db.commit()


def transition(db, pair: Pair):
    return db.execute(text("""
        SELECT source, verifier IS NULL, resolved_at IS NOT NULL, acknowledged_at IS NOT NULL
        FROM unified.login_transition WHERE user_id=:uid
    """), {"uid": pair.uid}).one_or_none()


def state(db, pair: Pair):
    return db.execute(text("""
        SELECT token_version, failed_attempts, locked_until IS NOT NULL
        FROM public.sys_user WHERE id=:uid
    """), {"uid": pair.uid}).one()


def attempt(site, pair: Pair, password: str) -> int:
    with TestClient(site, base_url="https://testserver") as client:
        return client.post(LOGIN, json={"username": pair.username, "password": password}).status_code


def signed_in(site, pair: Pair, password=PASSWORD) -> TestClient:
    client = TestClient(site, base_url="https://testserver")
    response = client.post(LOGIN, json={"username": pair.username, "password": password})
    assert response.status_code == 200
    assert client.cookies.get(COOKIE)
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    return client
