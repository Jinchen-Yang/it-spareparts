"""Alembic 使用与应用一致的配置，启动服务不会自动执行迁移。"""

from logging.config import fileConfig

from alembic import context

from app import models  # noqa: F401 -- 注册当前 ORM 元数据供自动生成迁移使用。
from app.config import get_settings
from app.db import Base, Database

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)
target_metadata = Base.metadata


def migrate(*, unified: bool) -> None:
    with context.begin_transaction():
        if unified:
            context.execute("SET LOCAL ROLE shop_owner")
            context.execute("SET LOCAL search_path TO shop")
        context.run_migrations()


def run_migrations_offline() -> None:
    settings = get_settings()
    context.configure(
        url=settings.database_url.get_secret_value(),
        version_table_schema="shop" if settings.unified_mode else None,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    migrate(unified=settings.unified_mode)


def include_unified_name(name, type_, parent_names) -> bool:
    # check 反射默认 schema 时使用 None，与显式的 shop.alembic_version 不匹配。
    return not (
        type_ == "table" and name == "alembic_version" and parent_names["schema_name"] is None
    )


def migrate_connection(connection, *, unified: bool) -> None:
    context.configure(
        connection=connection,
        version_table_schema="shop" if unified else None,
        include_name=include_unified_name if unified else None,
        target_metadata=target_metadata,
        compare_type=True,
    )
    migrate(unified=unified)


def run_migrations_online() -> None:
    # 测试可以传入独立 schema 的连接，避免改动共享测试库中的其他数据。
    connection = config.attributes.get("connection")
    if connection is not None:
        # 注入的连接由调用方指定事务和隔离 schema，绝不切到真实 shop。
        migrate_connection(connection, unified=False)
        return
    database = Database(get_settings())
    try:
        with database.engine.connect() as connection:
            migrate_connection(connection, unified=database.unified_mode)
    finally:
        database.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
