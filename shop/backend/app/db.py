"""商城专用连接池。统一模式只在 shop 中解析未限定的业务对象。"""

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import Settings
from app.stock_guard import set_inventory_mode


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Database:
    def __init__(self, settings: Settings) -> None:
        self.unified_mode = settings.unified_mode
        options = "-c timezone=UTC -c statement_timeout=5000"
        if self.unified_mode:
            # 在驱动连接时设置，覆盖 URL 的 options，并让方言首次探测就看到 shop。
            options += " -c search_path=shop"
        # 建引擎不会发起连接；数据库故障不影响进程存活检查。
        self.engine = create_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_timeout=5,
            connect_args={
                "connect_timeout": 5,
                "options": options,
            },
        )
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        event.listen(self.sessions, "after_begin", set_inventory_mode)
        self.configure_inventory(settings)

    def configure_inventory(self, settings: Settings) -> None:
        self.sessions.configure(
            info={
                "unified_mode": settings.unified_mode,
                "nocodb_bridge_actor_id": settings.nocodb_bridge_actor_id,
                "inventree_enabled": settings.inventree_enabled,
                "inventree_backend": settings.inventree_backend,
            }
        )

    def ping(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def dispose(self) -> None:
        self.engine.dispose()


def get_database(request: Request) -> Database:
    return request.app.state.database


def get_session(request: Request) -> Iterator[Session]:
    # 写操作由业务服务显式提交；异常或未提交的事务在关闭会话时回滚。
    with get_database(request).sessions() as session:
        yield session
