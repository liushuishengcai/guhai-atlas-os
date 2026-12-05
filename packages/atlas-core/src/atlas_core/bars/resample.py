"""日线合成周、月、季线（需求文档 9.2「多周期：季、月、周、日」）。

- 开 = 第一根的开，高 = 最高，低 = 最低，收 = 最后一根的收，量、额 = 合计；
- 周按自然周（周一到周日），月按自然月，季按自然季度；t 取这一组最后一根日线的 t；
- 先复权再合成（传入已经前复权的日线），和通达信的做法一致；
- 最后一组是否已经走完：看交易日历里这一周期后面还有没有交易日（period_complete）；日历不知道就当没走完，不猜。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np

from ..calendar import TradingCalendar
from ..clock import BEIJING
from ..plugin.contract import Bars

PERIODS = {"1w": "周", "1mo": "月", "1q": "季"}


def _day(t: int) -> date:
    return datetime.fromtimestamp(int(t), BEIJING).date()


def _key(d: date, period: str) -> tuple:
    if period == "1w":
        y, w, _ = d.isocalendar()
        return (y, w)
    if period == "1mo":
        return (d.year, d.month)
    if period == "1q":
        return (d.year, (d.month - 1) // 3)
    raise ValueError(f"不支持的周期：{period}")


def period_end(d: date, period: str) -> date:
    if period == "1w":
        return d + timedelta(days=6 - d.weekday())
    if period == "1mo":
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        return nxt - timedelta(days=1)
    if period == "1q":
        q_end_month = ((d.month - 1) // 3 + 1) * 3
        nxt = date(d.year + (q_end_month == 12), q_end_month % 12 + 1, 1)
        return nxt - timedelta(days=1)
    raise ValueError(f"不支持的周期：{period}")


def resample(daily: Bars, period: str) -> Bars:
    if len(daily.t) == 0:
        return Bars(daily.symbol, period, *(np.array([]) for _ in range(7)))
    keys = [_key(_day(t), period) for t in daily.t]
    starts = [0] + [i for i in range(1, len(keys)) if keys[i] != keys[i - 1]]
    ends = starts[1:] + [len(keys)]
    sl = list(zip(starts, ends))
    pick = lambda a, f: np.array([f(a[s:e]) for s, e in sl], dtype=np.float64)
    return Bars(daily.symbol, period,
                np.array([daily.t[e - 1] for _, e in sl], dtype=np.int64),
                pick(daily.open, lambda x: x[0]), pick(daily.high, np.max), pick(daily.low, np.min),
                pick(daily.close, lambda x: x[-1]), pick(daily.volume, np.sum), pick(daily.amount, np.sum))


def period_complete(last_day: date, period: str, cal: TradingCalendar | None) -> bool:
    """last_day 所在的周期是否已经走完：这一周期里 last_day 之后再没有交易日。日历不知道 → False（不猜）。"""
    if cal is None:
        return False
    end = period_end(last_day, period)
    d = last_day + timedelta(days=1)
    while d <= end:
        t = cal.is_trading(d)
        if t is None:
            return False
        if t:
            return False
        d += timedelta(days=1)
    return True
