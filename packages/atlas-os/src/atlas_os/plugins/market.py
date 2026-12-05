"""插件用的全市场数据（atlas_core.plugin.job.MarketData 的本机实现）：从本地面板库和通达信目录读，只读。

trading_days、symbols、raw_daily（含常驻指数）、dividend_events、share_changes 拷自平台 atlas_platform/compute/market.py
（提交 2d95cad）的 PanelMarket；名称、行业、ST 读本机业务库的证券表；分钟线读通达信本地的 5 分钟线（合成 30 分钟）。
本机没有的（板块、估值、基本面、研究资料、财务三表、快讯、港美股、龙虎榜、板块指数）抛 ValueError 写明没有——
插件按「数据还没有」处理（界面显示这句话）；以后由数据源插件（O2 第 3 批）补。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np

from . import sandbox

LOCAL_MISSING = "开源版本机没有{}（以后可以由数据源插件提供）"


class LocalMarket:
    def __init__(self, panel, bars=None, db_path: Path | None = None):
        self.panel = panel
        self.bars = bars                  # atlas_os.bars.BarService（分钟线）
        self.db_path = Path(db_path) if db_path else None
        self._ev = None
        self._sec = None

    # ---------------------------------------------------------------- 拷自平台 PanelMarket
    def trading_days(self, start: int = 0) -> list[int]:
        d = self.panel.dates.astype(np.int64)
        return [int(x) for x in d[d >= start]]

    def symbols(self) -> list[str]:
        return list(self.panel.symbols)

    def raw_daily(self, symbol: str, start: int = 0) -> dict | None:
        """不复权日线（面板是 float32，开高低收还原成到分的原始价）；没有成交的日子不给。常驻指数（上证指数等）也能取。"""
        with sandbox.host():
            p = self.panel
            j = p.col_of.get(symbol)
            if j is None:
                return self._raw_index(symbol, start)
            col = lambda f: (p.by_symbol(f)[j] if p.by_symbol(f) is not None else p.field(f)[:, j])  # noqa: E731
            c = np.asarray(col("close"), dtype=np.float64)
            d = p.dates.astype(np.int64)
            rows = np.nonzero(~np.isnan(c) & (d >= start))[0]
            if rows.size == 0:
                return None
            out = {"d": d[rows]}
            for f, k in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c")):
                out[k] = np.round(np.asarray(col(f)[rows], dtype=np.float64), 2)
            out["v"] = np.asarray(col("volume")[rows], dtype=np.float64)
            out["amt"] = np.asarray(col("amount")[rows], dtype=np.float64)
            return out

    def _raw_index(self, symbol: str, start: int) -> dict | None:
        from atlas_core.bars.corp import _index_bars
        from atlas_core.clock import BEIJING
        b = _index_bars(self.panel, symbol, None)
        if b is None or not len(b.t):
            return None
        d = np.array([int(datetime.fromtimestamp(int(t), BEIJING).strftime("%Y%m%d")) for t in b.t], dtype=np.int64)
        keep = d >= start
        if not keep.any():
            return None
        out = {"d": d[keep]}
        for f, k in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c")):
            out[k] = np.round(np.asarray(getattr(b, f), dtype=np.float64)[keep], 2)
        out["v"] = np.asarray(b.volume, dtype=np.float64)[keep]
        out["amt"] = np.asarray(b.amount, dtype=np.float64)[keep]
        return out

    def index_history(self, symbol: str, start: int = 0) -> dict | None:
        with sandbox.host():
            return self._raw_index(symbol, start)

    def _events(self) -> dict:
        if self._ev is None:
            from atlas_core.bars.gbbq import symbols_of
            f = self.panel.dir / "corp_events.npy"
            out: dict = {}
            if f.exists():
                ev = np.load(f)
                for s, r in zip(symbols_of(ev).tolist(), ev):
                    out.setdefault(s, []).append(r)
            self._ev = out
        return self._ev

    def dividend_events(self, symbol: str) -> list[tuple]:
        with sandbox.host():
            return [(int(r["date"]), float(r["f1"]), float(r["f2"]), float(r["f3"]), float(r["f4"]))
                    for r in self._events().get(symbol, []) if int(r["category"]) == 1]

    def share_changes(self, symbol: str) -> list[tuple]:
        with sandbox.host():
            return [(int(r["date"]), float(r["f3"]), float(r["f4"]))
                    for r in self._events().get(symbol, []) if int(r["category"]) != 1]

    # ---------------------------------------------------------------- 本机证券表
    def _securities(self) -> dict:
        if self._sec is None:
            self._sec = {}
            if self.db_path is not None and self.db_path.exists():
                with sandbox.host():
                    c = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True)
                    try:
                        for sym, name, ind, st, status in c.execute(
                                "SELECT symbol, name, industry, is_st, status FROM securities WHERE kind='stock'"):
                            self._sec[sym] = (name, ind, bool(st), status)
                    finally:
                        c.close()
        return self._sec

    def names(self) -> dict:
        return {s: v[0] for s, v in self._securities().items()}

    def industries(self) -> dict:
        return {s: v[1] for s, v in self._securities().items() if v[1]}

    def st_symbols(self) -> set | None:
        sec = self._securities()
        if not sec:
            return None
        return {s for s, v in sec.items() if v[2] or "退" in v[0] or v[3] == "delisting"}

    # ---------------------------------------------------------------- 分钟线（通达信本地 5 分钟线）
    def minute_day(self) -> int | None:
        return None                       # 本机没有「全市场分钟线算到哪天」这个统一的日子：按只取 minute()

    def minute(self, symbol: str, period: str = "30m", adjust: str = "qfq", limit: int = 2000) -> dict | None:
        if self.bars is None or period not in ("5m", "30m"):
            return None
        from atlas_core.errors import DataError
        with sandbox.host():
            try:
                d = self.bars.minute(symbol, period, adjust, limit)
            except DataError:
                return None
        return {k: d[k] for k in ("t", "open", "high", "low", "close", "volume", "amount")}

    # ---------------------------------------------------------------- 本机没有的
    def _missing(self, what: str):
        raise ValueError(LOCAL_MISSING.format(what))

    def sectors(self, day: int | None = None):
        return None

    def longhu(self, day: int | None = None, exact: bool = False):
        return None

    def board_daily(self, code: str, start: int = 0):
        return None

    def valuation(self, code: str, price: float | None = None) -> dict:
        self._missing("估值数据")

    def fundamental(self, code: str, name: str = "", refresh: bool = False) -> dict:
        self._missing("公司基本面资料")

    def risk_check(self, code: str, name: str = "") -> dict:
        self._missing("排雷体检")

    def research_rows(self, dataset: str, code: str = "", params: dict | None = None, max_age: int = 3600) -> dict:
        self._missing("研究资料")

    def financials(self, code: str, max_age: int = 43200) -> dict:
        self._missing("财务三表")

    def news_search(self, keywords: list[str], days: int = 14, limit: int = 30) -> list[dict]:
        self._missing("快讯")

    def overseas_quote(self, market: str, code: str) -> dict:
        self._missing("港美股报价")
