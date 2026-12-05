"""14:30 定格的日线（需求文档 10.9；2026-11-29 用户定：策略每天按 14:30 的固定价格决定买卖）。

- 由当天 30 分钟线 10:00、10:30、11:00、11:30、13:30、14:00、14:30 这 7 根合成：开取第一根的开、高低取极值、
  收取 14:30 那根的收、量（股）额（元）累计；7 根不齐的不合成（当作这天没有，不拿别的数据凑）；价格不复权；
- 库：每个交易日一行（SQLite，单写入者），记来源：intraday（盘中 14:31 起向 TDXAPI 取当天 30 分钟线合成，推送用的就是它）、
  m30（收盘后从 30 分钟线库合成：盘中没取成的那天、和历史回补）。一天写定后已有的代码不再改（账本是按它成交的），盘中缺的代码收盘后可以补（add_missing）；
- 回测用 matrix() 取 14:30 的收盘价矩阵当成交价，没有的格子 NaN（回测用当天收盘价代替并注明）。
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime
from pathlib import Path

import numpy as np

from ..clock import BEIJING

SLOTS = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30")
FIELDS = ("open", "high", "low", "close", "volume", "amount")
SCHEMA = """
CREATE TABLE IF NOT EXISTS days (day INTEGER PRIMARY KEY, source TEXT NOT NULL, n INTEGER NOT NULL, symbols TEXT NOT NULL,
                                 data BLOB NOT NULL, created TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
"""


def slot_times(day: int) -> np.ndarray:
    """这天 7 根 30 分钟线的收线时刻（北京时间，秒）。"""
    y, m, d = day // 10000, day // 100 % 100, day % 100
    return np.array([int(datetime(y, m, d, int(s[:2]), int(s[3:]), tzinfo=BEIJING).timestamp()) for s in SLOTS], dtype=np.int64)


def synth(bars: np.ndarray, day: int) -> list[float] | None:
    """一只股票的 30 分钟线（[根, (t, 开, 高, 低, 收, 量, 额)]）→ 这天 14:30 定格的日线 [开, 高, 低, 收, 量, 额]；7 根不齐返回 None。"""
    if bars is None or len(bars) == 0:
        return None
    a = np.asarray(bars, dtype=np.float64)
    want = slot_times(day)
    t = a[:, 0].astype(np.int64)
    idx = np.searchsorted(t, want)
    if (idx >= t.size).any() or not (t[np.minimum(idx, t.size - 1)] == want).all():
        return None
    x = a[idx]
    if not np.isfinite(x[:, 1:5]).all() or (x[:, 1:5] <= 0).any():
        return None
    return [float(x[0, 1]), float(x[:, 2].max()), float(x[:, 3].min()), float(x[-1, 4]), float(np.nansum(x[:, 5])), float(np.nansum(x[:, 6]))]


class Bar1430Store:
    def __init__(self, path: str | Path, readonly: bool = False):
        self.path = Path(path)
        self.readonly = readonly
        self._cache: tuple | None = None
        if not readonly:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._db()) as db, db:
                db.executescript(SCHEMA)

    def _db(self):
        if self.readonly:
            return sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True, timeout=30)
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def exists(self) -> bool:
        return self.path.is_file()

    def days(self) -> dict[int, str]:
        """{交易日: 来源}"""
        if not self.exists():
            return {}
        with closing(self._db()) as db:
            return {int(d): s for d, s in db.execute("SELECT day, source FROM days ORDER BY day")}

    def put(self, day: int, source: str, bars: dict[str, list], note: str = "") -> bool:
        """写一天（已经有的不改，返回 False）。bars {代码: [开, 高, 低, 收, 量, 额]}。"""
        syms = sorted(bars)
        data = np.array([bars[s] for s in syms], dtype=np.float64).reshape(len(syms), len(FIELDS)).T
        from ..clock import MarketClock
        with closing(self._db()) as db, db:
            cur = db.execute("INSERT OR IGNORE INTO days (day, source, n, symbols, data, created, note) VALUES (?,?,?,?,?,?,?)",
                             (int(day), source, len(syms), json.dumps(syms), zlib.compress(np.ascontiguousarray(data).tobytes(), 6),
                              MarketClock().now().isoformat(timespec="seconds"), note[:500]))
            return cur.rowcount == 1

    def add_missing(self, day: int, bars: dict[str, list]) -> int:
        """给已有的一天补上它没有的代码（例如回补时后取的指数；已有的不改）。返回补了几只。"""
        got = self.get(day)
        if got is None:
            return 0
        src, have = got
        new = {s: v for s, v in bars.items() if s not in have}
        if not new:
            return 0
        allb = {**have, **new}
        syms = sorted(allb)
        data = np.array([allb[s] for s in syms], dtype=np.float64).reshape(len(syms), len(FIELDS)).T
        with closing(self._db()) as db, db:
            db.execute("UPDATE days SET n=?, symbols=?, data=? WHERE day=?",
                       (len(syms), json.dumps(syms), zlib.compress(np.ascontiguousarray(data).tobytes(), 6), int(day)))
        return len(new)

    def get(self, day: int) -> tuple[str, dict[str, list]] | None:
        if not self.exists():
            return None
        with closing(self._db()) as db:
            r = db.execute("SELECT source, n, symbols, data FROM days WHERE day=?", (int(day),)).fetchone()
        if not r:
            return None
        syms = json.loads(r[2])
        a = np.frombuffer(zlib.decompress(r[3]), dtype=np.float64).reshape(len(FIELDS), int(r[1]))
        return r[0], {s: a[:, k].tolist() for k, s in enumerate(syms)}

    def matrix(self, dates, symbols: list[str], field: str = "close") -> np.ndarray:
        """[交易日, 股票] 的某个字段（float32，没有的 NaN），按文件修改时间缓存。"""
        out = np.full((len(dates), len(symbols)), np.nan, dtype=np.float32)
        if not self.exists():
            return out
        key = (self.path.stat().st_mtime_ns, (self.path.with_name(self.path.name + "-wal").stat().st_mtime_ns
                                             if self.path.with_name(self.path.name + "-wal").exists() else 0), field)
        if self._cache is None or self._cache[0] != key:
            k = FIELDS.index(field)
            rows = {}
            with closing(self._db()) as db:
                for d, n, syms, data in db.execute("SELECT day, n, symbols, data FROM days"):
                    a = np.frombuffer(zlib.decompress(data), dtype=np.float64).reshape(len(FIELDS), int(n))
                    rows[int(d)] = (json.loads(syms), a[k])
            self._cache = (key, rows)
        rows = self._cache[1]
        col_of = {s: j for j, s in enumerate(symbols)}
        for i, d in enumerate(np.asarray(dates).astype(np.int64)):
            x = rows.get(int(d))
            if x is None:
                continue
            js = np.array([col_of.get(s, -1) for s in x[0]], dtype=np.int64)
            ok = js >= 0
            out[i, js[ok]] = x[1][ok]
        return out
