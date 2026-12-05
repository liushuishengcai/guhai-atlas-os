"""K 线（接口形状和平台 /api/v1/bars/{period}/{symbol} 一样，前端共用）。

- 1d / 1w / 1mo / 1q：本地面板库日线（默认前复权）→ 合成周、月、季；last_complete 按随面板带的交易日历判断；
- 5m / 30m：通达信本地分钟线（vipdoc/*/fzline/*.lc5，盘后下载的），30 分钟由 5 分钟合成；按面板库的除权事件逐根前复权。
  本地分钟线只有通达信下载过的部分，没有盘中正在走的那根（forming 恒为空）；实时数据以后由数据源插件提供；
- 选了插件数据源（3b）时：分钟线、场内基金日线读数据源的本机缓存（source_dir，见 sources/plugin.py），不读通达信；
- 取不到就抛 DataError（结构化错误），不返回空数组冒充「没有数据」。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from atlas_core.bars.corp import events_for, panel_bars, qfq_affine
from atlas_core.bars.resample import period_complete, resample
from atlas_core.bars.store import DailyPanel
from atlas_core.bars.vipdoc import read_min_file
from atlas_core.calendar import TradingCalendar
from atlas_core.clock import BEIJING
from atlas_core.errors import NotFound
from atlas_core.plugin.contract import Bars

from .tdx import is_fund, read_fund_day

DAILY_BASED = ("1d", "1w", "1mo", "1q")
MINUTE = ("5m", "30m")
ALL = 20000
MINUTE_MAX = 2000
CACHE_BYTES = 64 << 20
PANEL_CHECK_SECONDS = 30
# 30 分钟线的收线时刻（分钟数）：10:00 10:30 11:00 11:30 13:30 14:00 14:30 15:00
M30_ENDS = np.array([600, 630, 660, 690, 810, 840, 870, 900])


def parse_limit(raw: str | None, default: int = 600) -> int:
    if raw is None or raw == "":
        return default
    if raw == "all":
        return ALL
    return max(1, min(int(raw), ALL))


def _day_of(t: int) -> int:
    d = datetime.fromtimestamp(int(t), BEIJING)
    return d.year * 10000 + d.month * 100 + d.day


def resample_30m(b: Bars) -> Bars:
    """5 分钟 → 30 分钟：按北京时间每根的收线时刻归到所在的 30 分钟段（段内开 = 第一根开，收 = 最后一根收）。"""
    if len(b.t) == 0:
        return Bars(b.symbol, "30m", *(np.array([]) for _ in range(7)))
    local = b.t + 8 * 3600
    day = local // 86400
    mins = (local % 86400) // 60
    k = np.searchsorted(M30_ENDS, mins, side="left")
    k = np.minimum(k, M30_ENDS.size - 1)
    key = day * 10 + k
    starts = np.r_[0, np.nonzero(key[1:] != key[:-1])[0] + 1]
    ends = np.r_[starts[1:], key.size]
    t = (day[starts] * 86400 + M30_ENDS[k[starts]] * 60 - 8 * 3600).astype(np.int64)
    return Bars(b.symbol, "30m", t,
                b.open[starts], np.maximum.reduceat(b.high, starts), np.minimum.reduceat(b.low, starts),
                b.close[ends - 1], np.add.reduceat(b.volume, starts), np.add.reduceat(b.amount, starts))


class BarService:
    def __init__(self, panel_dir: Path, vipdoc: Path | None, source_dir: Path | None = None):
        self.panel_dir = Path(panel_dir)
        self.vipdoc = Path(vipdoc) if vipdoc else None
        self.source_dir = Path(source_dir) if source_dir else None    # 插件数据源的本机缓存（daily/、minute/）
        self._panel: DailyPanel | None = None
        self._checked = 0.0
        self._cache: dict = {}
        self._bytes = 0
        self._cal: dict = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- 面板库（发布了新版本自动切换）
    def panel(self) -> DailyPanel:
        now = time.monotonic()
        with self._lock:
            if self._panel is None:
                self._panel, self._checked = DailyPanel(self.panel_dir), now
            elif now - self._checked > PANEL_CHECK_SECONDS:
                self._checked = now
                fresh = self._panel.reopen_if_changed()
                if fresh is not self._panel:
                    self._panel = fresh
                    self._cache.clear()
                    self._bytes = 0
                    self._cal.clear()
            return self._panel

    def reload(self) -> None:
        with self._lock:
            self._panel = None
            self._cache.clear()
            self._bytes = 0
            self._cal.clear()

    def calendar(self, p: DailyPanel) -> TradingCalendar | None:
        key = str(p.dir)
        if key not in self._cal:
            f = p.dir / "calendar.json"
            self._cal[key] = TradingCalendar.load(f) if f.exists() else None
        return self._cal[key]

    # ---------------------------------------------------------------- 取数
    @staticmethod
    def _pack(b: Bars, limit: int) -> dict:
        s = slice(max(0, len(b.t) - limit), len(b.t))
        r = lambda a, k=4: np.round(np.asarray(a[s], dtype=np.float64), k).tolist()
        return {"t": np.asarray(b.t[s], dtype=np.int64).tolist(), "open": r(b.open), "high": r(b.high), "low": r(b.low),
                "close": r(b.close), "volume": r(b.volume, 0), "amount": r(b.amount, 0)}

    @property
    def source(self) -> str:
        return "datasource" if self.source_dir else "tdx-local"

    def _cached(self, path: Path, kind: str):
        try:
            st = path.stat()
        except OSError:
            return None
        key = (kind, str(path), st.st_mtime_ns, st.st_size)
        hit = self._cache.get(key)
        if hit is None:
            hit = np.load(path)
            with self._lock:
                self._cache[key] = hit
        return hit

    def fund_daily(self, symbol: str) -> Bars:
        """场内基金日线：面板库只有股票和常驻指数，基金直接读通达信的日线文件（不复权）。"""
        if self.source_dir is not None:
            a = self._cached(self.source_dir / "daily" / f"{symbol}.npy", "fund")
            if a is None or not a.size:
                raise NotFound(f"数据源没有 {symbol} 的日线", "datasource")
            t = np.array([int(datetime(int(d) // 10000, int(d) // 100 % 100, int(d) % 100, 15, tzinfo=BEIJING).timestamp())
                          for d in a["date"]], dtype=np.int64)
            return Bars(symbol, "1d", t, a["open"], a["high"], a["low"], a["close"], a["volume"], a["amount"])
        if self.vipdoc is None:
            raise NotFound("还没有设置通达信目录", "tdx-local")
        f = self.vipdoc / symbol[:2] / "lday" / f"{symbol}.day"
        try:
            st = f.stat()
        except OSError:
            raise NotFound(f"通达信里没有 {symbol} 的日线（先在通达信里下载盘后数据）", "tdx-local", path=str(f)) from None
        key = ("fund", symbol, st.st_mtime_ns, st.st_size)
        hit = self._cache.get(key)
        if hit is None:
            hit = read_fund_day(f, symbol)
            with self._lock:
                self._cache[key] = hit
        return hit

    def daily_bars(self, symbol: str, adjust: str) -> tuple[Bars, str]:
        """日线 + 实际的复权方式（基金只有不复权）。"""
        if is_fund(symbol):
            return self.fund_daily(symbol), "none"
        return panel_bars(self.panel(), symbol, adjust=adjust), adjust

    def daily_based(self, symbol: str, period: str, adjust: str, limit: int) -> dict:
        p = self.panel()
        key = (symbol, period, adjust, limit, str(p.dir))
        hit = self._cache.get(key) if not is_fund(symbol) else None
        if hit is not None:
            return hit
        b, adjust = self.daily_bars(symbol, adjust)
        if period != "1d":
            b = resample(b, period)
        last_day = datetime.fromtimestamp(int(b.t[-1]), BEIJING).date()
        complete = True if period == "1d" else period_complete(last_day, period, self.calendar(p))
        out = {"symbol": symbol, "period": period, "adjust": adjust, **self._pack(b, limit), "last_complete": complete,
               "source": self.source, "panel_version": p.version, "as_of": last_day.isoformat()}
        size = len(out["t"]) * 60
        with self._lock:
            if len(self._cache) > 3000 or self._bytes + size > CACHE_BYTES:
                self._cache.clear()
                self._bytes = 0
            self._cache[key] = out
            self._bytes += size
        return out

    def minute5(self, symbol: str) -> Bars:
        """5 分钟线（不复权）：插件数据源的缓存，或通达信本地的盘后分钟线。"""
        if self.source_dir is not None:
            a = self._cached(self.source_dir / "minute" / f"{symbol}.5m.npy", "m5")
            if a is None or not a.size:
                raise NotFound(f"数据源还没有给 {symbol} 的 5 分钟线", "datasource")
            return Bars(symbol, "5m", a["t"], a["open"], a["high"], a["low"], a["close"], a["volume"], a["amount"])
        if self.vipdoc is None:
            raise NotFound("还没有设置通达信目录，没有分钟线", "tdx-local")
        f = self.vipdoc / symbol[:2] / "fzline" / f"{symbol}.lc5"
        b = read_min_file(f, symbol, "5m")
        if not len(b.t):
            raise NotFound(f"{symbol} 没有 5 分钟线（通达信里先下载盘后分钟线数据）", "tdx-local", path=str(f))
        return b

    def minute(self, symbol: str, period: str, adjust: str, limit: int) -> dict:
        b = self.minute5(symbol)
        if period == "30m":
            b = resample_30m(b)
        limit = min(limit, MINUTE_MAX)
        n = len(b.t)
        s = slice(max(0, n - limit), n)
        cols = {f_: np.asarray(getattr(b, f_)[s], dtype=np.float64) for f_ in ("open", "high", "low", "close")}
        t = np.asarray(b.t[s], dtype=np.int64)
        if adjust == "qfq":
            try:
                e = events_for(self.panel(), symbol)
            except NotFound:
                e = None                                  # 还没建库：只能给不复权
            if e is not None and e.size:
                dates = np.array([_day_of(x) for x in t])
                as_of = int(dates.max())
                for f_ in cols:
                    cols[f_] = np.round(qfq_affine(cols[f_], dates, e, as_of), 4)
        return {"symbol": symbol, "period": period, "adjust": adjust, "t": t.tolist(),
                **{k: np.round(v, 4).tolist() for k, v in cols.items()},
                "volume": np.round(np.asarray(b.volume[s], dtype=np.float64), 0).tolist(),
                "amount": np.round(np.asarray(b.amount[s], dtype=np.float64), 0).tolist(),
                "forming": None, "last_complete": True, "source": self.source,
                "as_of": datetime.fromtimestamp(int(t[-1]), BEIJING).isoformat()}

    def load(self, symbol: str, period: str, adjust: str, limit: int) -> dict:
        if period in MINUTE:
            return self.minute(symbol, period, adjust, limit)
        return self.daily_based(symbol, period, adjust, limit)

    def status(self) -> dict:
        try:
            p = self.panel()
        except NotFound:
            return {"ready": False}
        return {"ready": True, "version": p.version, "symbols": len(p.symbols),
                "first_day": int(p.dates[0]), "last_day": int(p.dates[-1])}
