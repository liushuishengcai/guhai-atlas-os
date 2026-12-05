"""交易日历（北京时间）。

来源：过去的交易日以本地日线（上证指数）为准；未来的以交易所确认的日历为准（TDXAPI trading_calendar）。
超出已知范围的日子返回 None（未知），调用方决定怎么处理，不猜。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path


def _d(x: int | str | date) -> date:
    if isinstance(x, date):
        return x
    s = str(x).replace("-", "")
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


@dataclass
class TradingCalendar:
    open_days: set[date] = field(default_factory=set)
    known_from: date | None = None
    known_to: date | None = None

    @classmethod
    def from_days(cls, open_days, known_to=None, known_from=None) -> "TradingCalendar":
        s = {_d(x) for x in open_days}
        return cls(s, _d(known_from) if known_from else (min(s) if s else None),
                   _d(known_to) if known_to else (max(s) if s else None))

    def merge(self, other: "TradingCalendar") -> "TradingCalendar":
        lo = min(x for x in (self.known_from, other.known_from) if x) if (self.known_from or other.known_from) else None
        hi = max(x for x in (self.known_to, other.known_to) if x) if (self.known_to or other.known_to) else None
        return TradingCalendar(self.open_days | other.open_days, lo, hi)

    def is_trading(self, d) -> bool | None:
        d = _d(d)
        if self.known_from is None or not (self.known_from <= d <= self.known_to):
            return None
        return d in self.open_days

    def prev_trading(self, d, inclusive: bool = False) -> date | None:
        d = _d(d) if inclusive else _d(d) - timedelta(days=1)
        while self.known_from and d >= self.known_from:
            if d in self.open_days:
                return d
            d -= timedelta(days=1)
        return None

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({"known_from": self.known_from.isoformat(), "known_to": self.known_to.isoformat(),
                                          "open_days": sorted(x.isoformat() for x in self.open_days)}), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "TradingCalendar":
        o = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls({_d(x) for x in o["open_days"]}, _d(o["known_from"]), _d(o["known_to"]))
