"""周、月、季线合成，以及最后一组是否走完。"""
from datetime import date, datetime

import numpy as np

from atlas_core.bars.resample import period_complete, period_end, resample
from atlas_core.calendar import TradingCalendar
from atlas_core.clock import BEIJING
from atlas_core.plugin.contract import Bars

DAYS = ["2026-09-28", "2026-09-29", "2026-09-30", "2026-10-09", "2026-10-12", "2026-10-13"]   # 国庆长假跨周、跨月、跨季


def daily():
    t = np.array([int(datetime.fromisoformat(d + "T15:00:00").replace(tzinfo=BEIJING).timestamp()) for d in DAYS])
    o = np.array([10, 11, 12, 13, 14, 15.0])
    return Bars("sh600000", "1d", t, o, o + 1, o - 1, o + 0.5, np.ones(6) * 100, np.ones(6) * 1000)


def test_weekly_monthly_quarterly():
    w = resample(daily(), "1w")
    assert len(w.t) == 3                                    # 9/28 周、10/9 周（周五）、10/12 周
    assert (w.open.tolist(), w.close.tolist()) == ([10, 13, 14], [12.5, 13.5, 15.5])
    assert w.high.tolist() == [13, 14, 16] and w.low.tolist() == [9, 12, 13] and w.volume.tolist() == [300, 100, 200]
    m = resample(daily(), "1mo")
    assert m.open.tolist() == [10, 13] and m.close.tolist() == [12.5, 15.5] and m.amount.tolist() == [3000, 3000]
    q = resample(daily(), "1q")
    assert len(q.t) == 2 and q.t[-1] == daily().t[-1]


def test_period_end_and_complete():
    assert period_end(date(2026, 10, 13), "1w") == date(2026, 10, 18)
    assert period_end(date(2026, 2, 3), "1mo") == date(2026, 2, 28)
    assert period_end(date(2026, 11, 20), "1q") == date(2026, 12, 31)
    cal = TradingCalendar.from_days(["2026-11-19", "2026-11-20", "2026-11-23", "2026-11-30", "2026-12-31"],
                                    known_from="2026-11-01", known_to="2026-12-31")
    assert period_complete(date(2026, 11, 20), "1w", cal)            # 周五收盘：本周走完
    assert not period_complete(date(2026, 11, 19), "1w", cal)        # 周四：周五还有交易
    assert not period_complete(date(2026, 11, 20), "1mo", cal)       # 本月后面还有交易日
    assert not period_complete(date(2026, 11, 20), "1w", None)       # 没有日历：不猜
    cal2 = TradingCalendar.from_days(["2026-11-20"], known_from="2026-11-01", known_to="2026-11-21")
    assert not period_complete(date(2026, 11, 20), "1mo", cal2)      # 日历只知道到 21 日：后面未知，不当走完
