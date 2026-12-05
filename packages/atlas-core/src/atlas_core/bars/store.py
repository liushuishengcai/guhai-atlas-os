"""全市场日线面板库：按「交易日 × 股票」对齐的列式矩阵，内存映射只读共享。

用途：回测、截面计算、全市场预算（需求文档 10.5、6.3）。
- 每个字段一个 .npy（float32，形状 [交易日数, 股票数]），缺失（未上市、停牌、已退市）为 NaN；
- 多个进程用 np.load(mmap_mode="r") 打开同一份文件，操作系统共享页缓存，不重复占内存；
- 只追加写：每天收盘后重建或追加（M1 做增量），M0 先整库重建。
交易日历用上证指数（sh000001）的日线日期。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..errors import NotFound
from .vipdoc import VipdocReader

FIELDS = ("open", "high", "low", "close", "volume", "amount")
FORMAT_VERSION = 1


@dataclass
class BuildReport:
    symbols: int
    dates: int
    first_date: int
    last_date: int
    delisted_like: int     # 最后交易日早于日历最后一天 30 个交易日以上的股票数
    skipped_empty: int
    seconds: float


def build_daily_panel(vipdoc_root: str | os.PathLike, out_dir: str | os.PathLike,
                      start: int = 20050101, reader=None) -> BuildReport:
    """reader：默认直读 vipdoc；传 SupplementedReader 时 vipdoc 还没有的交易日用补充数据（meta 里记来源）。"""
    t0 = time.perf_counter()
    reader = reader or VipdocReader(vipdoc_root)
    cal = reader.daily("sh000001").date
    cal = cal[cal >= start]
    symbols_all = reader.a_share_symbols()
    out = Path(out_dir)
    tmp = out.with_name(out.name + ".building")
    tmp.mkdir(parents=True, exist_ok=True)

    n_d = cal.size
    kept: list[str] = []
    cols: dict[str, list[np.ndarray]] = {f: [] for f in FIELDS}
    skipped = 0
    for sym in symbols_all:
        bars = reader.daily(sym)
        m = bars.date >= start
        if not m.any():
            skipped += 1
            continue
        idx = np.searchsorted(cal, bars.date[m])
        inside = (idx < n_d)
        idx = idx[inside]
        hit = cal[idx] == bars.date[m][inside]   # 只放进日历里存在的日期
        idx = idx[hit]
        kept.append(sym)
        for f in FIELDS:
            col = np.full(n_d, np.nan, dtype=np.float32)
            col[idx] = getattr(bars, f)[m][inside][hit].astype(np.float32)
            cols[f].append(col)

    n_s = len(kept)
    for f in FIELDS:
        arr = np.lib.format.open_memmap(tmp / f"{f}.npy", mode="w+", dtype=np.float32, shape=(n_d, n_s))
        for j, col in enumerate(cols[f]):
            arr[:, j] = col
        arr.flush()
        del arr
        # 按股票连续存一份（[股票, 交易日]）：取单只股票历史时一个字段只读一段连续内存，
        # 不必跨 5000 多行各读一个数（多进程同时读时差别很大，M1 实测）
        np.save(tmp / f"bysym_{f}.npy", np.stack(cols[f]) if cols[f] else np.zeros((0, n_d), np.float32))
        cols[f] = []
    np.save(tmp / "dates.npy", cal.astype(np.int32))
    close = np.load(tmp / "close.npy", mmap_mode="r")
    valid = ~np.isnan(close)
    last_idx = np.where(valid.any(axis=0), n_d - 1 - np.argmax(valid[::-1], axis=0), -1)
    delisted_like = int(((last_idx >= 0) & (last_idx < n_d - 30)).sum())
    del close
    meta = {
        "format_version": FORMAT_VERSION, "source": "vipdoc+tdxapi" if getattr(reader, "days", None) else "vipdoc",
        "vipdoc_root": str(vipdoc_root), "vipdoc_last": int(getattr(reader, "vipdoc_last", 0) or cal[-1]),
        "supplement_days": [int(d) for d in getattr(reader, "days", None) or []],
        "start": int(start), "symbols": kept, "fields": list(FIELDS),
        "adjust": "none", "built_at_unix": time.time(),
        "note": "不复权原始价；按时点复权在 M1 用 gbbq 实现",
    }
    (tmp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    # 原子替换：先建好再改名，读的人永远看不到半成品
    if out.exists():
        old = out.with_name(out.name + ".old")
        if old.exists():
            for p in old.iterdir():
                p.unlink()
            old.rmdir()
        out.rename(old)
    tmp.rename(out)
    return BuildReport(n_s, n_d, int(cal[0]), int(cal[-1]), delisted_like, skipped, time.perf_counter() - t0)


class DailyPanel:
    """只读打开面板库。打开很快（内存映射），可以在每个计算进程里各开一份。"""

    def __init__(self, store_dir: str | os.PathLike):
        root = Path(store_dir)
        self.root = root
        self.version = current_version(root)          # 版本化库：root/CURRENT 指向 root/<版本>/
        d = root / self.version if self.version else root
        if not (d / "meta.json").exists():
            raise NotFound(f"日线面板库不存在：{d}（先运行 tools/build_store.py）", "panel", path=str(d))
        self.dir = d
        self.meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        self.symbols: list[str] = self.meta["symbols"]
        self.col_of = {s: i for i, s in enumerate(self.symbols)}
        self.dates: np.ndarray = np.load(d / "dates.npy")
        self._f: dict[str, np.ndarray] = {}

    def by_symbol(self, name: str) -> np.ndarray | None:
        """[股票, 交易日] 布局的副本（只有 OHLCV）；旧版本库没有时返回 None。"""
        key = "bysym_" + name
        if key not in self._f:
            p = self.dir / f"{key}.npy"
            self._f[key] = np.load(p, mmap_mode="r") if p.exists() else None
        return self._f[key]

    def field(self, name: str) -> np.ndarray:
        if name not in self._f:
            self._f[name] = np.load(self.dir / f"{name}.npy", mmap_mode="r")
        return self._f[name]

    @property
    def shape(self) -> tuple[int, int]:
        return (self.dates.size, len(self.symbols))

    def series(self, symbol: str, limit: int | None = None) -> dict:
        """单只股票的日线，去掉缺失日。"""
        j = self.col_of.get(symbol)
        if j is None:
            raise NotFound(f"面板库里没有 {symbol}", "panel", symbol=symbol)
        col = lambda f: (self.by_symbol(f)[j] if self.by_symbol(f) is not None else self.field(f)[:, j])
        c = np.asarray(col("close"))
        rows = np.nonzero(~np.isnan(c))[0]
        if limit:
            rows = rows[-limit:]
        out = {"symbol": symbol, "date": self.dates[rows].tolist()}
        for f in FIELDS:
            out[f] = np.asarray(col(f)[rows], dtype=np.float64).round(4).tolist()
        return out


# --------------------------------------------------------------------------- #
# 版本化发布（每日增量更新）
# Windows 上被内存映射的文件不能替换或删除，所以不原地覆盖：
#   1) 新数据写进 root/<版本>/；2) 原子替换 root/CURRENT（几十字节的文本，读的人读完即关）；
#   3) 读的进程发现版本变了就打开新版本（DailyPanel.reopen_if_changed）；4) 旧版本过后再删，删不掉就下次再删。
# --------------------------------------------------------------------------- #
def current_version(root: str | os.PathLike) -> str:
    f = Path(root) / "CURRENT"
    try:
        return f.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def new_version_dir(root: str | os.PathLike, last_date: int | str) -> Path:
    import datetime as _dt
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
    return Path(root) / f"v{last_date}-{stamp}"          # 由 build_daily_panel 先写 .building 再改名到这里


def publish(root: str | os.PathLike, version_dir: str | os.PathLike) -> str:
    """把 version_dir 设为当前版本（原子）。"""
    root, v = Path(root), Path(version_dir).name
    if not (root / v / "meta.json").exists():
        raise NotFound(f"要发布的版本不完整：{v}", "panel", path=str(root / v))
    tmp = root / ".CURRENT.tmp"
    tmp.write_text(v, encoding="utf-8")
    os.replace(tmp, root / "CURRENT")
    return v


def prune(root: str | os.PathLike, keep: int = 2) -> list[str]:
    """删除旧版本（保留当前和最近 keep 个）。还被别的进程映射着的删不掉，跳过，下次再删。"""
    import shutil
    root = Path(root)
    cur = current_version(root)
    vers = sorted((p for p in root.iterdir() if p.is_dir() and p.name.startswith("v")), key=lambda p: p.name)
    removed = []
    for p in vers[:-keep] if keep else vers:
        if p.name == cur:
            continue
        try:
            shutil.rmtree(p)
            removed.append(p.name)
        except OSError:
            pass
    return removed


def _reopen_if_changed(self: "DailyPanel") -> "DailyPanel":
    """版本变了返回新打开的面板，否则返回自己。调用方负责清掉依赖旧版本的缓存。"""
    v = current_version(self.root)
    return DailyPanel(self.root) if v and v != self.version else self


DailyPanel.reopen_if_changed = _reopen_if_changed
