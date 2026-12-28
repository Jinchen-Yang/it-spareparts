"""统一业务日口径。

生产容器可能使用 UTC；所有面向甲方的“今天”必须按中国标准时间判断，
不能依赖宿主机或容器的本地时区。
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


def business_today(now: datetime | None = None) -> date:
    """返回中国标准时间下的业务日期；可注入时刻以测试跨日边界。"""
    current = now or datetime.now(BUSINESS_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BUSINESS_TZ)
    return current.astimezone(BUSINESS_TZ).date()


def recent_days(days: int, *, as_of: date | None = None) -> tuple[date, date]:
    """近 N 个自然日的闭区间，含截止日。多窗口查询可共用一个业务日。"""
    if days < 1:
        raise ValueError("近 N 天的天数必须为正数")
    end = as_of or business_today()
    return end - timedelta(days=days - 1), end
