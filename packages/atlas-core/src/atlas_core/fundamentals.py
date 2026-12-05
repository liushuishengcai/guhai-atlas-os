"""财报的「何时可用」（需求文档第 14 节「财报及公告日」，10.3 回测不偷看未来）。

- 有公告日的按公告日；公告日当天盘后才发布的情况很多，所以**从公告日的下一个自然日起可用**；
- 没有公告日（或公告日不合理）的，按法定披露截止日：一季报 4 月 30 日、半年报 8 月 31 日、
  三季报 10 月 31 日、年报次年 4 月 30 日，也从截止日的下一天起可用。只会晚、不会早；
- 通达信专业财务的公告日字段（FN314）是 YYMMDD 数字，例如 261031 = 2026-10-31，1231 = 2000-12-31。

已知限制：数据源只保存每个报告期的**最新数值**，事后更正会覆盖原值（不是逐版本的时点数据），报告里注明。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

DEADLINES = {(3, 31): (0, 4, 30), (6, 30): (0, 8, 31), (9, 30): (0, 10, 31), (12, 31): (1, 4, 30)}
MAX_LAG_DAYS = 550          # 公告日晚于报告期末一年半以上视为不合理（字段错位或录入错误）


def _d(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def _i(d: date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def statutory_deadline(period: int) -> int:
    """报告期（YYYYMMDD）的法定披露截止日。"""
    p = _d(period)
    if (p.month, p.day) not in DEADLINES:
        raise ValueError(f"不是标准报告期：{period}")
    dy, m, d = DEADLINES[(p.month, p.day)]
    return _i(date(p.year + dy, m, d))


def parse_tdx_announce(v, period: int) -> int | None:
    """FN314（YYMMDD 数字）→ YYYYMMDD；缺失或不合理（早于报告期末、晚于一年半）返回 None。"""
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    yy, mm, dd = n // 10000, n // 100 % 100, n % 100
    year = 1900 + yy if yy >= 90 else 2000 + yy
    try:
        a = date(year, mm, dd)
    except ValueError:
        return None
    p = _d(period)
    if not (p < a <= p + timedelta(days=MAX_LAG_DAYS)):
        return None
    return _i(a)


def usable_from(period: int, announce: int | None) -> tuple[int, str]:
    """这期财报从哪天起可以使用（YYYYMMDD），以及依据（announce / deadline）。"""
    if announce:
        return _i(_d(announce) + timedelta(days=1)), "announce"
    return _i(_d(statutory_deadline(period)) + timedelta(days=1)), "deadline"


@dataclass
class Financials:
    """一批财报记录（每行一只证券的一个报告期）。values[:, j] 对应字段 fields[j]（通达信 FN 编号）。"""

    symbols: np.ndarray      # str，如 sh600519
    period: np.ndarray       # int32 YYYYMMDD
    announce: np.ndarray     # int32 YYYYMMDD，0 = 没有
    usable: np.ndarray       # int32 YYYYMMDD
    fields: np.ndarray       # int16 FN 编号
    values: np.ndarray       # float32 [n, len(fields)]

    def asof(self, symbol: str, day: int, field: int) -> tuple[int, float] | None:
        """day 那天能看到的最新一期（按 usable ≤ day，同时取报告期最晚的）：(报告期, 数值)；没有返回 None。"""
        j = int(np.nonzero(self.fields == field)[0][0])
        m = (self.symbols == symbol) & (self.usable <= day)
        if not m.any():
            return None
        idx = np.nonzero(m)[0]
        k = idx[np.argmax(self.period[idx])]
        return int(self.period[k]), float(self.values[k, j])
