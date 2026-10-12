"""时间工具。业务日期一律按北京时间计算（I-06），禁止直接用 date.today()。"""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

BIZ_TZ = ZoneInfo("Asia/Shanghai")


def utcnow() -> datetime:
    return datetime.now(UTC)


def biz_date(at: datetime | None = None) -> date:
    """业务日期（run_date）：给定时刻在北京时间是哪一天。"""
    at = at or utcnow()
    if at.tzinfo is None:
        raise ValueError("biz_date 只接受带时区的 datetime")
    return at.astimezone(BIZ_TZ).date()


def month_start(d: date) -> date:
    return d.replace(day=1)
