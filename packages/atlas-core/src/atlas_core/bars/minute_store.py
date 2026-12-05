"""全市场分钟线库（30 分钟）：每只股票一行（压缩的不复权数组，只留最近 KEEP 根），平台每天收盘后增量更新，插件只读。

- 数组：时间（北京时间这根 K 线收盘时刻的秒数）、开高低收（元）、量（股）、额（元），按时间升序、不重复；
- merge：只追加比库里最后一根更新的（同一时刻已有的不改）；接不上（中间缺天）由调用方先补断档；
- 取不到任何数据的代码（退市、长期停牌）记在 empty 表，之后不再每天去取；
- SQLite（单写入者：平台的分钟线任务）；读取方用只读连接。
"""
from __future__ import annotations

import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

import numpy as np

KEEP = 2400
FIELDS = ("t", "open", "high", "low", "close", "volume", "amount")
SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (symbol TEXT PRIMARY KEY, last INTEGER NOT NULL, n INTEGER NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS empty (symbol TEXT PRIMARY KEY, upto INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _pack(a: np.ndarray) -> bytes:
    return zlib.compress(np.ascontiguousarray(a, dtype=np.float64).tobytes(), 6)


def _unpack(blob: bytes, n: int) -> np.ndarray:
    return np.frombuffer(zlib.decompress(blob), dtype=np.float64).reshape(len(FIELDS), n)


class MinuteStore:
    def __init__(self, path: str | Path, readonly: bool = False):
        self.path = Path(path)
        self.readonly = readonly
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

    def last(self) -> dict[str, int]:
        """{代码: 已经处理到的时刻}：库里最后一根，和「取过、没有更新的数据」记下的截止时刻，取较晚的。"""
        with closing(self._db()) as db:
            out = {s: int(t) for s, t in db.execute("SELECT symbol, last FROM bars")}
            for s, t in db.execute("SELECT symbol, upto FROM empty"):
                out[s] = max(out.get(s, 0), int(t))
        return out

    def last_bar(self) -> dict[str, int]:
        """{代码: 库里最后一根的时间}（不含只记了截止时刻的）。"""
        with closing(self._db()) as db:
            return {s: int(t) for s, t in db.execute("SELECT symbol, last FROM bars")}

    def get(self, symbol: str) -> dict | None:
        """{t: int64[], open…amount: float64[]}；没有返回 None。"""
        with closing(self._db()) as db:
            row = db.execute("SELECT n, data FROM bars WHERE symbol=?", (symbol,)).fetchone()
        if not row:
            return None
        a = _unpack(row[1], int(row[0]))
        out = {f: a[i] for i, f in enumerate(FIELDS)}
        out["t"] = a[0].astype(np.int64)
        return out

    def merge(self, rows_by_symbol: dict[str, list]) -> int:
        """rows：[[t, 开, 高, 低, 收, 量, 额], …]。返回实际追加了根数的股票数。"""
        changed = 0
        with closing(self._db()) as db, db:
            for sym, rows in rows_by_symbol.items():
                if not rows:
                    continue
                new = np.asarray(sorted({int(r[0]): r for r in rows}.values(), key=lambda r: r[0]), dtype=np.float64).T
                row = db.execute("SELECT n, data FROM bars WHERE symbol=?", (sym,)).fetchone()
                if row:
                    old = _unpack(row[1], int(row[0]))
                    new = new[:, new[0] > old[0, -1]]
                    if new.shape[1] == 0:
                        continue
                    a = np.concatenate([old, new], axis=1)
                else:
                    a = new
                a = a[:, -KEEP:]
                db.execute("INSERT OR REPLACE INTO bars VALUES (?,?,?,?)", (sym, int(a[0, -1]), int(a.shape[1]), _pack(a)))
                db.execute("DELETE FROM empty WHERE symbol=? AND upto <= ?", (sym, int(a[0, -1])))
                changed += 1
        return changed

    def mark_empty(self, symbols, upto: int) -> None:
        with closing(self._db()) as db, db:
            db.executemany("INSERT OR REPLACE INTO empty VALUES (?,?)", [(s, int(upto)) for s in symbols])

    def set_meta(self, **kv) -> None:
        with closing(self._db()) as db, db:
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [(k, str(v)) for k, v in kv.items()])

    def meta(self) -> dict:
        if not self.exists():
            return {}
        with closing(self._db()) as db:
            return dict(db.execute("SELECT key, value FROM meta"))
