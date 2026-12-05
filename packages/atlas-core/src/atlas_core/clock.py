"""北京时间市场时钟（需求文档附录 B 第 1 条）。

本机时区不是北京时间，任何业务代码都不得直接读系统本地时间，
统一通过 MarketClock 取「现在」。中国不实行夏令时，固定 UTC+8 即可，
不依赖系统时区库（Windows 上 zoneinfo 缺 tzdata）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

BEIJING = timezone(timedelta(hours=8), "Asia/Shanghai")

# A 股连续竞价时段（北京时间）
MORNING = (time(9, 30), time(11, 30))
AFTERNOON = (time(13, 0), time(15, 0))


@dataclass(frozen=True)
class MarketClock:
    """可注入的时钟；测试和回测时传入固定时刻。"""

    fixed: datetime | None = None

    def now(self) -> datetime:
        if self.fixed is not None:
            return self.fixed.astimezone(BEIJING)
        return datetime.now(timezone.utc).astimezone(BEIJING)

    def today(self) -> date:
        return self.now().date()

    def in_session(self, at: datetime | None = None) -> bool:
        t = (at or self.now()).astimezone(BEIJING)
        if t.weekday() >= 5:
            return False
        hm = t.time()
        return MORNING[0] <= hm < MORNING[1] or AFTERNOON[0] <= hm < AFTERNOON[1]


def to_beijing(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("不接受无时区的时间：无法判断是不是北京时间")
    return dt.astimezone(BEIJING)


def yyyymmdd_to_date(v: int) -> date:
    return date(v // 10000, (v // 100) % 100, v % 100)
