"""已接管单库的升级入口。由各服务镜像执行自己的 Alembic 链。"""

import os
import sys


def installed_revision(connection, schema):
    # SQL 固定在两套已知 schema，查询也用于拒绝空 PGDATA 和错库。
    versions = {
        "public": "SELECT version_num FROM public.alembic_version",
        "shop": "SELECT version_num FROM shop.alembic_version",
    }
    if connection.exec_driver_sql("SELECT current_database()").scalar_one() != "itsp_unified":
        raise SystemExit("Expected the existing itsp_unified database")
    if connection.exec_driver_sql("SELECT count(*) FROM unified.cycle_cutover").scalar_one() != 1:
        raise SystemExit("The initial cutover must already be complete")
    current = connection.exec_driver_sql(versions[schema]).scalars().all()
    if len(current) != 1 or not current[0]:
        raise SystemExit(f"{schema} needs exactly one current revision")
    return current[0]


def upgrade(schema):
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    if os.environ.get("UNIFIED_MODE") != "true":
        raise SystemExit("Expected unified mode")
    config = Config("alembic.ini")
    scripts = ScriptDirectory.from_config(config)
    head = scripts.get_current_head()
    if not head:
        raise SystemExit("Expected a single migration head")

    engine = create_engine(os.environ["DATABASE_URL"], poolclass=NullPool)
    with engine.connect() as conn:
        previous = installed_revision(conn, schema)
    if previous != head:
        # 剔除跨链或无法从当前已装版本向前升级的候选。
        revisions = list(scripts.iterate_revisions(head, previous))
        if not revisions:
            raise SystemExit(f"{schema} has no upgrade path")
        command.upgrade(config, head)
    with engine.connect() as conn:
        if installed_revision(conn, schema) != head:
            raise SystemExit(f"{schema} did not reach its migration head")
    print(f"{schema}: {previous} -> {head}")


if __name__ == "__main__":
    if sys.argv[1:] not in (["public"], ["shop"]):
        raise SystemExit("Expected public or shop")
    upgrade(sys.argv[1])
