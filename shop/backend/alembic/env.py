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


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url.get_secret_value(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def migrate_connection(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # 测试可以传入独立 schema 的连接，避免改动共享测试库中的其他数据。
    connection = config.attributes.get("connection")
    if connection is not None:
        migrate_connection(connection)
        return
    database = Database(get_settings())
    try:
        with database.engine.connect() as connection:
            migrate_connection(connection)
    finally:
        database.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
