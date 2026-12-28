from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

from app.config import get_settings
from app.db import Base
import app.models  # noqa: F401 —— 触发所有模型注册到 Base.metadata

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# 连接串取自应用配置（环境变量 / .env），不写死在 alembic.ini
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
version_schema = "public" if settings.unified_mode else None

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# autogenerate 的目标 schema
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def include_unified_name(name, type_, parent_names) -> bool:
    # check 反射默认 schema 时使用 None，与显式的 public.alembic_version 不匹配。
    return not (
        type_ == "table" and name == "alembic_version" and parent_names["schema_name"] is None
    )


def migrate() -> None:
    with context.begin_transaction():
        if settings.unified_mode:
            # 旧迁移以 public 检查存量，再按未限定名操作，二者必须指向同一张表。
            # d8f6a2c4b9e7 并发建索引会中途提交，必须跨事务保持属主和搜索路径。
            # 在线迁移独占 NullPool 连接，异常时也会物理关闭，不返回业务连接池。
            context.execute("SET ROLE itsp_owner")
            context.execute("SET search_path TO public")
        context.run_migrations()
        if settings.unified_mode:
            context.execute("RESET search_path")
            context.execute("RESET ROLE")


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        version_table_schema=version_schema,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    migrate()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata,
            version_table_schema=version_schema,
            include_name=include_unified_name if settings.unified_mode else None,
            # 除历史并发索引的显式 autocommit_block 外，各 revision 共用一个事务。
            # 生产迁移在维护窗口执行；锁持有时间由发布前副本演练与 lock_timeout 控制。
            transaction_per_migration=False,
        )

        migrate()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
