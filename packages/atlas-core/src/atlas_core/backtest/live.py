"""策略账本推进一天（需求文档 10.9；2026-11-29 用户定：每个交易日 14:30 定价，先卖后买，当天成交）。

- 盘中（14:40）：面板库只到上一个交易日，今天那根用 14:30 定格的日线（当天 30 分钟线 10:00～14:30 合成：开取第一根、
  高低取极值、收取 14:30 那根、量额累计）接在后面（LivePanel），策略公式在这上面算出今天的信号，
  账本按 signals.Book 的规则（和回测同一套）推进今天：14:30 的价格判断卖出、再买入；
- 收盘后补算（盘中没算成的那天）：面板库已经有今天的全天日线，但信号和成交仍然用 14:30 那根（从 30 分钟线库合成），
  结果和盘中算的一样；
- 今天的除权除息：面板库里还没有今天这一行，按面板库带的除权事件（corp_events.npy，gbbq + TDXAPI 补缺）现算参考价、
  派现、送转和复权因子；股本、ST（推断）、市值分位沿用上一个交易日；
- 只算最近 window 个交易日（前面留够指标起算），和 run_strategy 的全历史结果在递归类指标上可能有很小的差别。
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np

from ..errors import DataError
from ..formula import compile_formula
from .kernel import _ffill, limit_ratio
from .signals import Book, Day
from .strategy import LIVE_WINDOW, _config, apply_ranking, build_signals, eligibility, scope_col_ok

BAR_FIELDS = ("open", "high", "low", "close", "volume", "amount")
CARRY = ("shares_total", "shares_float", "st_infer", "cap_rank")          # 沿用上一个交易日的


class LivePanel:
    """面板库第 r0～r1-1 行，后面接一行（今天 14:30 定格的日线）：接口和 DailyPanel 一样（build_signals、eligibility 用）。"""

    def __init__(self, base, r0: int, r1: int, day: int, row: dict, index_rows: dict | None = None):
        self.base, self.r0, self.r1, self.row = base, r0, r1, row
        self.dates = np.concatenate([np.asarray(base.dates[r0:r1]), np.array([day], dtype=np.asarray(base.dates).dtype)])
        self.symbols, self.col_of, self.dir, self.version = base.symbols, base.col_of, base.dir, base.version
        self.index_rows = index_rows or {}
        self._f: dict = {}

    @property
    def shape(self):
        return (self.dates.size, len(self.symbols))

    def field(self, name: str):
        if name not in self._f:
            if name not in self.row:
                raise FileNotFoundError(f"今天这一行没有 {name}")
            head = np.asarray(self.base.field(name)[self.r0:self.r1])
            self._f[name] = np.vstack([head, np.asarray(self.row[name], dtype=head.dtype)[None, :]])
        return self._f[name]

    def by_symbol(self, name: str):
        return None

    def index_bars(self, sym: str):
        """指数日线（不复权）到上一个交易日 + 今天 14:30 定格的那根；内置 small10 直接由面板合成，其余没取到的报数据缺失。"""
        if sym == "small10":
            from ..bars.corp import _small10_series, small10_today_close
            d, c_hist = _small10_series(self.base)
            keep = d < int(self.dates[-1])
            d_k, c_k = d[keep], c_hist[keep]
            prev_val = float(c_k[-1]) if c_k.size else 1000.0
            today_val = small10_today_close(self.base, self.r1, self.row, prev_val)
            out_c = np.append(c_k, today_val)
            nan = np.full(out_c.size, np.nan, dtype=np.float64)
            return np.append(d_k, int(self.dates[-1])), SimpleNamespace(
                open=out_c.copy(), high=out_c.copy(), low=out_c.copy(), close=out_c.copy(), volume=nan, amount=nan.copy()
            )
        from ..bars.corp import panel_bars
        from ..clock import BEIJING
        from datetime import datetime
        b = panel_bars(self.base, sym, adjust="none")
        d = np.array([int(datetime.fromtimestamp(int(x), BEIJING).strftime("%Y%m%d")) for x in b.t], dtype=np.int64)
        keep = d < int(self.dates[-1])
        x = self.index_rows.get(sym)
        if x is None:
            raise DataError("missing", f"今天 14:30 没有取到指数 {sym} 的数据", "intraday", {"symbol": sym})
        cols = {f: np.append(np.asarray(getattr(b, f), dtype=np.float64)[keep], float(x[f])) for f in BAR_FIELDS}
        return np.append(d[keep], int(self.dates[-1])), SimpleNamespace(**cols)


def today_row(panel, day: int, bars: dict[str, list]) -> tuple[dict, int]:
    """今天这一行（[股票]）：bars {代码: [开, 高, 低, 收, 量(股), 额(元)]}（14:30 定格），没有的股票当停牌（NaN）。
    返回 (行, r1)：r1 = 面板库里早于 day 的行数（今天这一行接在它后面）。"""
    dates = np.asarray(panel.dates).astype(np.int64)
    r1 = int(np.searchsorted(dates, day))
    if r1 == 0:
        raise DataError("missing", f"面板库里没有 {day} 以前的日线", "panel")
    n = len(panel.symbols)
    row = {f: np.full(n, np.nan) for f in BAR_FIELDS}
    for s, v in bars.items():
        j = panel.col_of.get(s)
        if j is not None:
            for k, f in enumerate(BAR_FIELDS):
                row[f][j] = float(v[k])
    close = np.asarray(panel.field("close")[:r1])
    prev = np.asarray(_ffill(close[-min(r1, 400):])[-1], dtype=np.float64)   # 上一根（跨停牌）的收盘价
    if r1 < dates.size and dates[r1] == day:              # 收盘后补算：面板库已经有今天，除权按它
        for k in ("ex_ref", "cash_div", "share_mult", "adj_factor"):
            row[k] = np.asarray(panel.field(k)[r1], dtype=np.float64)
    else:
        ref, cash, mult = _today_corp(panel, day, dates[r1 - 1], prev)
        adj_prev = np.asarray(_ffill(np.asarray(panel.field("adj_factor")[max(0, r1 - 400):r1]))[-1], dtype=np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            step = np.where(np.isfinite(ref) & (ref > 0), prev / ref, 1.0)
        row["ex_ref"], row["cash_div"], row["share_mult"] = np.where(np.isfinite(ref), ref, prev), cash, mult
        row["adj_factor"] = adj_prev * step
    for k in CARRY:
        try:
            a = np.asarray(panel.field(k)[max(0, r1 - 400):r1])
        except FileNotFoundError:
            continue
        row[k] = np.asarray(a[-1]) if k in ("st_infer", "cap_rank") else np.asarray(_ffill(a.astype(np.float32))[-1])
    return row, r1


def _today_corp(panel, day: int, prev_day: int, prev: np.ndarray):
    """今天（上一个交易日之后、到今天为止）的除权除息：参考价、每股派现、每股变成多少股。"""
    from ..bars.corp import SPLIT_CATEGORY
    from ..bars.gbbq import symbols_of
    n = len(panel.symbols)
    ref = prev.copy()
    cash = np.zeros(n)
    mult = np.ones(n)
    p = panel.dir / "corp_events.npy"
    if not p.exists():
        return ref, cash, mult
    ev = np.load(p)
    ev = ev[(ev["date"] > prev_day) & (ev["date"] <= day) & ((ev["category"] == 1) | (ev["category"] == SPLIT_CATEGORY))]
    if not ev.size:
        return ref, cash, mult
    syms = symbols_of(ev)
    for x, s in sorted(zip(ev, syms), key=lambda t: (str(t[1]), int(t[0]["date"]))):
        j = panel.col_of.get(str(s))
        if j is None or not np.isfinite(ref[j]):
            continue
        if int(x["category"]) == 1:
            bonus, allotp, share, allot = (float(x[f]) / (10.0 if f != "f2" else 1.0) for f in ("f1", "f2", "f3", "f4"))
            if 1 + share + allot <= 0:
                continue
            cash[j] += bonus * mult[j]
            mult[j] *= 1 + share
            ref[j] = (ref[j] - bonus + allotp * allot) / (1 + share + allot)
        else:
            r = float(x["f3"])
            if r > 0:
                mult[j] *= r
                ref[j] = ref[j] / r
    return np.round(ref, 2), cash, mult


def run_day(panel, definition: dict, symbols: set | None, *, day: int, row: dict, r1: int, state: dict | None,
            index_rows: dict | None = None, cash: float = 1_000_000.0, fees: dict | None = None, timeout: float = 120.0,
            window: int = LIVE_WINDOW) -> dict:
    """账本推进一天：state 是上一个交易日收盘后的账（None = 今天开账），返回今天 14:30 成交之后的账、今天的成交、持仓。"""
    t0 = time.monotonic()
    prog = compile_formula(definition["formula"])
    r0 = max(0, r1 - (window - 1))
    view = LivePanel(panel, r0, r1, day, row, index_rows)
    prior = (~np.isnan(np.asarray(panel.field("close")[:r0]))).sum(axis=0) if r0 else None
    col_ok = scope_col_ok(panel.symbols, definition["universe"], symbols)
    cols = [j for j in range(len(panel.symbols)) if col_ok[j]]
    if not cols:
        raise ValueError("股票范围里没有股票")
    sig = build_signals(view, prog, cols, t0 + timeout, prior=prior)
    elig_base = eligibility(view, definition["universe"], symbols, sig["seen"], None)
    elig = (elig_base & sig["timing"]) if "timing" in sig else elig_base
    T_v = view.shape[0]
    buy_eff, rank_eff, rx_mask, rank_desc_eff = apply_ranking(sig, elig_base, definition, row_start=T_v - 1, row_end=T_v)
    cfg = _config(definition, cash, fees, rank_desc=rank_desc_eff)
    close = np.asarray(view.field("close"), dtype=np.float64)
    prev_raw = np.asarray(_ffill(close[-min(close.shape[0], 400):-1])[-1], dtype=np.float64)
    ex_ref = np.round(np.asarray(row["ex_ref"], dtype=np.float64), 2)
    prev_close = np.where(np.isnan(ex_ref), prev_raw, ex_ref)
    st = row.get("st_infer")
    lim = limit_ratio(panel.symbols, np.array([day]), None if st is None else np.asarray(st)[None, :])[0]
    px = np.asarray(row["close"], dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = prev_close / prev_raw
    d = Day(day, px, px, np.round(prev_close * (1 + lim), 2), np.round(prev_close * (1 - lim), 2), buy_eff[-1],
            sell=sig["sell"][-1] if "sell" in sig else None, rank=rank_eff[-1] if rank_eff is not None else None,
            eligible=elig[-1], amount=np.asarray(row["amount"], dtype=np.float64),
            cash_div=np.asarray(row["cash_div"], dtype=np.float64), share_mult=np.asarray(row["share_mult"], dtype=np.float64),
            ratio=ratio, rank_exit=rx_mask[-1] if rx_mask is not None else None)
    book = Book.load(cfg, state, panel.col_of)
    book.corporate(d)
    book.at_1430(d)
    last = np.where(np.isfinite(px), px, prev_raw)
    syms = panel.symbols
    hold = []
    for j, (sh, cost, held) in sorted(book.pos.items(), key=lambda kv: -kv[1][2]):
        p = float(last[j]) if np.isfinite(last[j]) else None
        hold.append({"symbol": syms[j], "shares": int(sh), "cost": round(float(cost), 3), "days": int(held),
                     "price": round(p, 2) if p else None, "pnl_pct": round((p / cost - 1) * 100, 2) if p else None,
                     "blocked": book.blocked.get(j)})
    trades = [{"symbol": syms[j], "side": side, "price": round(float(p), 3), "shares": int(sh), "reason": why}
              for _d, j, side, p, sh, why in book.trades]
    cand = np.nonzero(buy_eff[-1] & elig[-1] & np.isfinite(px))[0]       # 今天「买入」成立的（不论买没买上）
    return {"day": day, "state": book.dump(syms), "trades": trades, "holdings": hold, "cash": round(book.cash, 2),
            "equity": round(book.equity(last), 2), "slots": cfg.slots, "candidates": int(cand.size),
            "seconds": round(time.monotonic() - t0, 2)}


def mark(state: dict, close: dict[str, float]) -> float:
    """收盘后记净值：close {代码: 收盘价}（停牌的由调用方给最近一个收盘价；都没有的按成本）。"""
    eq = float(state["cash"])
    for s, (sh, cost, _held) in (state.get("pos") or {}).items():
        p = close.get(s)
        eq += sh * (p if p is not None and np.isfinite(p) else cost)
    return eq
