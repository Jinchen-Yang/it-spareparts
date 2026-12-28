"""跨系统写请求的幂等留档；外部调用不写 shop 用户身份。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now_utc() -> datetime:
    return datetime.now(UTC)


class IntegrationRequestLog(Base):
    """同一 X-Request-Id 只保存首次成功结果；与业务写入同事务提交。"""

    __tablename__ = "integration_request_log"

    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_system: Mapped[str] = mapped_column(String(16))
    actor_user: Mapped[str] = mapped_column(String(64))
    method: Mapped[str] = mapped_column(String(8))
    path: Mapped[str] = mapped_column(String(512))
    status_code: Mapped[int] = mapped_column(Integer)
    response_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
