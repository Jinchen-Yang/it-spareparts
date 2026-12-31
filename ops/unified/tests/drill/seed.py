"""Bootstrap only a fresh, private drill database at the unified r2 heads."""

import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit


R2_PUBLIC = "c54a04bb4419"
R2_SHOP = "0042_xgj_multi_shop_listings"

EMPTY = """
SELECT current_database() = 'itsp_unified' AND current_user = 'installer'
   AND current_setting('server_version_num')::int / 10000 = 15
   AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname IN ('unified', 'shop'))
   AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace)
   AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname IN
     ('itsp_owner', 'shop_owner', 'unified_owner', 'itsp_app', 'shop_app'))
"""

# Both password hashes are invalid. The fixture exercises the real matching function.
MEMBER = """
BEGIN;
INSERT INTO public.sys_user(username, password_hash, role, display_name)
VALUES ('drill_member', '!', 'readonly', 'Drill member');
INSERT INTO shop.users(id, username, password_hash, display_name, role,
                       active, can_view_purchase, created_at)
VALUES ('53454544-0000-4000-8000-000000000001', 'drill_member', '!', 'Drill member',
        'user', true, false, now());
SET LOCAL ROLE itsp_app;
SELECT unified.ensure_default_shop_membership(id)
  FROM public.sys_user WHERE username = 'drill_member';
COMMIT;
"""

MEMBER_CHECK = """
SELECT count(*) = 1 FROM unified.memberships m
JOIN public.sys_user u ON u.id = m.user_id
JOIN shop.users s ON s.id = m.shop_user_id
WHERE u.username = 'drill_member' AND u.role = 'readonly' AND u.is_active
  AND m.itsp AND m.shop AND NOT m.pending
  AND s.id = '53454544-0000-4000-8000-000000000001'
  AND s.username = u.username AND s.active AND s.role = 'user' AND NOT s.can_view_purchase
"""


def _run(base: Path, stage: str, cmd: list[str], data: str = "") -> str:
    # Never forward interpolated Compose output, database errors or connection strings.
    try:
        result = subprocess.run(
            cmd, cwd=base, input=data, text=True, encoding="utf-8", capture_output=True,
            check=True, timeout=600,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError(f"Drill database preparation failed at {stage}") from None
    return result.stdout.strip()


def _verify_target(base: Path, db: str, project: str, compose: list[str]) -> dict:
    marker = base / ".drill"
    if (
        not re.fullmatch(r"itsp-drill-[a-z0-9][a-z0-9_-]*", project)
        or not re.fullmatch(r"[a-f0-9]{64}", db)
        or base.resolve() != base
        or marker.is_symlink() or not marker.is_file()
        or marker.read_text("utf-8").strip() != project
        or compose[:2] != ["docker", "compose"]
    ):
        raise ValueError("Expected a marked rehearsal directory and an exact container ID")
    labels = (
        '{{.Id}}|{{index .Config.Labels "com.docker.compose.project"}}|'
        '{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}'
    )
    found = _run(base, "identity", ["docker", "inspect", "--type", "container", "-f", labels, db])
    if found != f"{db}|{project}|db|true":
        raise ValueError("Database identity or state differs from this drill")
    config = json.loads(_run(base, "configuration", [*compose, "config", "--format", "json"]))
    query = [*compose, "ps", "--no-trunc", "-q", "db"]
    if config["name"] != project or _run(base, "database", query) != db:
        raise ValueError("Compose project and database do not match")
    for service in ("migrate-itsp", "migrate-shop"):
        env = config["services"][service]["environment"]
        url = urlsplit(env["DATABASE_URL"])
        if (env["UNIFIED_MODE"] != "true" or url.hostname != "db" or url.port != 5432
                or url.username != "installer" or url.path != "/itsp_unified" or url.query):
            raise ValueError("Unexpected drill migration target")
    credentials = config["services"]["db-check"]["environment"]
    for key in ("ITSP_PASSWORD", "SHOP_PASSWORD"):
        if not re.fullmatch(r"[A-Za-z0-9_.~-]+", credentials[key]):
            raise ValueError("Expected a URL-safe temporary drill password")
    return credentials


def seed(base: Path, db: str, project: str, compose: list[str]) -> None:
    """Prepare the pre-upgrade sample once. Never reset or reuse an existing database."""
    migration = [*compose, "--profile", "migrate"]
    env = _verify_target(base, db, project, migration)
    sql = base / "repo/ops/unified/sql"
    psql = ["docker", "exec", "-i", db, "psql", "-XwAtq", "-v", "ON_ERROR_STOP=1",
            "-U", "installer", "-d", "itsp_unified"]
    if _run(base, "empty database", [*psql, "-c", EMPTY]) != "t":
        raise ValueError("Refusing to seed a nonempty or unexpected database")
    _run(base, "bootstrap", psql, (sql / "00_bootstrap.sql").read_text("utf-8"))
    for role, key in (("itsp_app", "ITSP_PASSWORD"), ("shop_app", "SHOP_PASSWORD")):
        password = env[key]
        # Non-interactive psql reads both prompts from stdin and sends a verifier.
        _run(base, role, [*psql, "-c", rf"\password {role}"], f"{password}\n{password}\n")

    job = [*migration, "run", "--rm", "--no-deps", "--pull", "never", "-T",
           "--entrypoint", "python"]
    for service, head in (("migrate-itsp", R2_PUBLIC), ("migrate-shop", R2_SHOP)):
        _run(base, service, [*job, service, "-B", "-m", "alembic", "upgrade", head])
    for path in (sql / "10_identity.sql", sql / "90_grants.sql", sql.parent / "tests/database.sql",
                 sql / "95_cycle_cutover.sql"):
        _run(base, path.name, psql, path.read_text("utf-8"))
    _run(base, "synthetic member", psql, MEMBER)
    checks = f"""
        SELECT (SELECT version_num FROM public.alembic_version) = '{R2_PUBLIC}'
           AND (SELECT version_num FROM shop.alembic_version) = '{R2_SHOP}'
           AND (SELECT count(*) FROM unified.cycle_cutover WHERE itsp_count=0 AND shop_count=0) = 1
           AND ({MEMBER_CHECK})
    """
    if _run(base, "r2 checks", [*psql, "-c", checks]) != "t":
        raise RuntimeError("Drill r2 sample verification failed")
