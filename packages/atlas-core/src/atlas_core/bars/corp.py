"""公司行为层：除权除息、股本（来自 gbbq），按面板库的「交易日 × 股票」对齐（需求文档 14、10.3）。

原始价格面板保持不复权、不改动；这里另存几张矩阵（都在面板库目录里，float32，内存映射）：

| 文件 | 含义 |
|---|---|
| `ex_ref.npy` | 当天的「前收盘参考价」：平时 = 上一根收盘价；除权除息日 = 除权参考价。涨跌停价、当日涨跌幅都以它为基准 |
| `cash_div.npy` | 除权日每股（除权前的 1 股）派现（元，税前），持有到前一天收盘的人在当天收到 |
| `share_mult.npy` | 除权日每股变成多少股（送转、扩缩股），没有为 1 |
| `adj_factor.npy` | 后复权因子（按时点）：只用当天及以前已经发生的除权，后复权价 = 原始价 × 因子，可直接做信号 |
| `shares_total.npy`、`shares_float.npy` | 当天的总股本、流通股本（万股），按变动日期生效，之前的不回填 |

除权参考价 = (前收 − 每股派现 + 配股价 × 每股配股) ÷ (1 + 每股送转 + 每股配股)，与交易所、通达信、旧系统一致。
配股按「不参与」处理：股数不变，价值损失体现在参考价里。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .gbbq import symbols_of
from .store import DailyPanel

CAPITAL_CATEGORIES = (2, 3, 4, 5, 7, 8, 9, 10)      # f1..f4 = 前流通、前总、后流通、后总（万股）
SPLIT_CATEGORY = 11                                  # 扩缩股：f3 = 每 1 股变为 f3 股
LAYERS = ("ex_ref", "cash_div", "share_mult", "adj_factor", "shares_total", "shares_float")
CORP_VERSION = 1


@dataclass
class CorpReport:
    events_used: int
    events_unmatched: int          # 除权日不在面板范围内或之后再无交易
    split_events: int
    capital_events: int
    stocks_with_capital: int
    seconds: float


def _events_by_symbol(rec: np.ndarray, syms: np.ndarray, want: set[str]):
    o = np.lexsort((rec["date"], syms))
    rec, syms = rec[o], syms[o]
    out: dict[str, np.ndarray] = {}
    if rec.size == 0:
        return out
    cut = np.nonzero(syms[1:] != syms[:-1])[0] + 1
    for a, b in zip(np.r_[0, cut], np.r_[cut, rec.size]):
        s = str(syms[a])
        if s in want:
            out[s] = rec[a:b]
    return out


def build_corp_layers(panel_dir: str | Path, gbbq_rec: np.ndarray) -> CorpReport:
    import time
    t0 = time.perf_counter()
    panel = DailyPanel(panel_dir)
    dates = panel.dates.astype(np.int64)
    close = np.asarray(panel.field("close"))
    n_d, n_s = close.shape
    ev = _events_by_symbol(gbbq_rec, symbols_of(gbbq_rec), set(panel.symbols))

    ex_ref = np.full((n_d, n_s), np.nan, dtype=np.float32)
    cash = np.zeros((n_d, n_s), dtype=np.float32)
    mult = np.ones((n_d, n_s), dtype=np.float32)
    adj = np.full((n_d, n_s), np.nan, dtype=np.float32)
    tot = np.full((n_d, n_s), np.nan, dtype=np.float32)
    flo = np.full((n_d, n_s), np.nan, dtype=np.float32)
    used = unmatched = splits = caps = with_cap = 0

    for j, sym in enumerate(panel.symbols):
        c = close[:, j].astype(np.float64)
        rows = np.nonzero(~np.isnan(c))[0]
        if rows.size == 0:
            continue
        prev = np.full(n_d, np.nan)
        prev[rows[1:]] = c[rows[:-1]]                 # 上一根（跨停牌）的收盘价
        ref = prev.copy()
        cash_j = np.zeros(n_d)
        mult_j = np.ones(n_d)
        e = ev.get(sym)
        if e is not None:
            px = e[(e["category"] == 1) | (e["category"] == SPLIT_CATEGORY)]
            for x in px:
                k = np.searchsorted(dates[rows], int(x["date"]))   # 除权日或之后的第一根 K 线
                if k >= rows.size or k == 0:
                    unmatched += 1
                    continue
                t = rows[k]
                if int(x["category"]) == 1:
                    bonus, allotp, share, allot = (float(x[f]) / (10.0 if f != "f2" else 1.0)
                                                   for f in ("f1", "f2", "f3", "f4"))
                    if 1 + share + allot <= 0:
                        unmatched += 1
                        continue
                    # 同一天多条：依次叠加（派现按此前已送转后的股数折回 1 股）
                    cash_j[t] += bonus * mult_j[t]
                    mult_j[t] *= 1 + share
                    ref[t] = (ref[t] - bonus + allotp * allot) / (1 + share + allot)
                else:
                    r = float(x["f3"])
                    if r <= 0:
                        unmatched += 1
                        continue
                    mult_j[t] *= r
                    ref[t] = ref[t] / r
                    splits += 1
                used += 1
            # 股本：变动日起生效（之前的状态从更早的记录带入）
            cap = e[np.isin(e["category"], CAPITAL_CATEGORIES) & (e["f4"] > 0)]
            if cap.size:
                with_cap += 1
                caps += cap.size
                k = np.searchsorted(dates, cap["date"].astype(np.int64))   # 生效的第一个交易日
                tj = np.full(n_d, np.nan)
                fj = np.full(n_d, np.nan)
                for kk, x in zip(k, cap):
                    if kk < n_d:
                        tj[kk] = x["f4"]
                        fj[kk] = x["f3"]
                before = cap[k == 0]
                if before.size:                                           # 面板起点之前的最新状态
                    tj[0], fj[0] = before[-1]["f4"], before[-1]["f3"]
                for a in (tj, fj):
                    idx = np.where(~np.isnan(a), np.arange(n_d), 0)
                    np.maximum.accumulate(idx, out=idx)
                    a[:] = np.where(np.isnan(a[idx]) & (idx == 0), np.nan, a[idx])
                tot[:, j], flo[:, j] = tj, fj
        # 后复权因子：第一根 = 1；之后每根 × 前收 / 参考价（只在除权日不等于 1）
        step = np.ones(n_d)
        r1 = rows[1:]
        step[r1] = prev[r1] / ref[r1]
        f = np.full(n_d, np.nan)
        f[rows] = np.cumprod(step[rows])
        ex_ref[:, j] = ref
        cash[:, j] = cash_j
        mult[:, j] = mult_j
        adj[:, j] = f

    d = Path(panel_dir)
    for name, a in zip(LAYERS, (ex_ref, cash, mult, adj, tot, flo)):
        tmp = d / f".{name}.tmp.npy"
        np.save(tmp, a)
        tmp.replace(d / f"{name}.npy")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta["corp"] = {"version": CORP_VERSION, "layers": list(LAYERS), "source": "gbbq",
                    "note": "按时点：除权和股本只在发生日及之后生效；配股按不参与处理"}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return CorpReport(used, unmatched, splits, caps, with_cap, time.perf_counter() - t0)


def qfq_affine(raw: np.ndarray, dates: np.ndarray, events: np.ndarray, as_of: int) -> np.ndarray:
    """前复权（等差口径，与通达信和旧系统 qfq.affine 一致）：只用 as_of 当天及以前的除权事件。

    events 为 gbbq 类别 1 的记录（date, f1 派现/10 股, f2 配股价, f3 送转/10 股, f4 配股/10 股）。
    """
    mul = np.ones(dates.size)
    add = np.zeros(dates.size)
    for x in sorted(events, key=lambda e: int(e["date"])):      # 从早到晚依次作用
        d = int(x["date"])
        if d > as_of:
            continue
        den = 1 + (float(x["f3"]) + float(x["f4"])) / 10
        cash = (float(x["f1"]) - float(x["f4"]) * float(x["f2"])) / 10
        m = dates < d
        add[m] = (add[m] - cash) / den
        mul[m] = mul[m] / den
    return raw * mul + add


def merge_events(local: np.ndarray, extra: np.ndarray | None) -> tuple[np.ndarray, np.ndarray]:
    """本地 gbbq 为主，extra（同结构，例如 TDXAPI 的除权记录）只补本地没有的「同股同日同类别」记录。

    返回 (合并后的记录, 来源数组：'gbbq' 或 'extra')。两边同日都有时用本地（本地数值更精确）。
    """
    src = np.full(local.size, "gbbq", dtype="<U5")
    if extra is None or extra.size == 0:
        return local, src
    key = lambda r: np.char.add(np.char.add(symbols_of(r), r["date"].astype("U8")), r["category"].astype("U3"))
    have = set(key(local).tolist())
    keep = np.array([k not in have for k in key(extra).tolist()], dtype=bool)
    add = extra[keep]
    return np.concatenate([local, add]), np.concatenate([src, np.full(add.size, "extra", dtype="<U5")])


def neutralize_missing_events(panel_dir: str | Path, mask: np.ndarray) -> int:
    """把疑似漏记除权的日子（mask，只取下跌的）当作一次未知比例的除权：当天涨跌幅记为 0，持仓价值不变。

    做法：参考价 := 当天收盘价；每股变成 原参考价 ÷ 收盘价 股；后复权因子随之连续。
    误差最多是当天真实涨跌幅（≤ 涨跌停幅度），远小于假暴跌。处理过的格子记在 corp_inferred.npy（推断标记）。
    """
    d = Path(panel_dir)
    p = DailyPanel(d)
    close = np.asarray(p.field("close"), dtype=np.float64)
    ex_ref = np.load(d / "ex_ref.npy").astype(np.float64)
    mult = np.load(d / "share_mult.npy").astype(np.float64)
    down = mask & (close < ex_ref)
    ii, jj = np.nonzero(down)
    mult[ii, jj] *= ex_ref[ii, jj] / close[ii, jj]
    ex_ref[ii, jj] = close[ii, jj]
    # 后复权因子按新的参考价重算
    adj = np.full_like(close, np.nan)
    for j in np.unique(jj):
        rows = np.nonzero(~np.isnan(close[:, j]))[0]
        step = np.ones(rows.size)
        step[1:] = close[rows[:-1], j] / ex_ref[rows[1:], j]
        adj[rows, j] = np.cumprod(step)
    old_adj = np.load(d / "adj_factor.npy")
    cols = np.unique(jj)
    new_adj = np.array(old_adj, copy=True)
    new_adj[:, cols] = adj[:, cols].astype(np.float32)
    for name, a in (("ex_ref", ex_ref.astype(np.float32)), ("share_mult", mult.astype(np.float32)),
                    ("adj_factor", new_adj), ("corp_inferred", down)):
        tmp = d / f".{name}.tmp.npy"
        np.save(tmp, a)
        tmp.replace(d / f"{name}.npy")
    return int(down.sum())


def panel_bars(panel: DailyPanel, symbol: str, limit: int | None = None, adjust: str = "qfq"):
    """从面板库取一只股票的日线，返回插件契约的 Bars（t 为北京时间 15:00）。

    adjust：none 不复权；qfq 前复权（等差口径，与通达信、旧系统一致，截至最后一根）；hfq 后复权（按时点因子）。
    """
    from datetime import datetime

    from ..clock import BEIJING
    from ..errors import NotFound
    from ..plugin.contract import Bars

    j = panel.col_of.get(symbol)
    if j is None:
        b = _index_bars(panel, symbol, limit)          # 8 个常驻指数单独存在 index_daily.npz（指数不复权）
        if b is not None:
            return b
        raise NotFound(f"面板库里没有 {symbol}", "panel", symbol=symbol)
    col = lambda f: (panel.by_symbol(f)[j] if panel.by_symbol(f) is not None else panel.field(f)[:, j])
    c = np.asarray(col("close"), dtype=np.float64)
    rows = np.nonzero(~np.isnan(c))[0]
    if limit:
        rows = rows[-limit:]
    if rows.size == 0:
        raise NotFound(f"{symbol} 没有日线", "panel", symbol=symbol)
    dates = panel.dates[rows].astype(np.int64)
    cols = {f: np.asarray(col(f)[rows], dtype=np.float64) for f in ("open", "high", "low", "close", "volume", "amount")}
    for f in ("open", "high", "low", "close"):
        cols[f] = np.round(cols[f], 2)          # 面板是 float32，还原成精确到分的原始价
    if adjust == "qfq":
        e = events_for(panel, symbol)
        if e is not None and e.size:
            for f in ("open", "high", "low", "close"):
                cols[f] = np.round(qfq_affine(cols[f], dates, e, int(dates[-1])), 4)
    elif adjust == "hfq":
        f_ = np.asarray(panel.field("adj_factor")[rows, j], dtype=np.float64)
        for f in ("open", "high", "low", "close"):
            cols[f] = cols[f] * f_
    elif adjust != "none":
        raise ValueError(f"未知复权方式 {adjust}")
    t = np.array([int(datetime(d // 10000, d // 100 % 100, d % 100, 15, 0, tzinfo=BEIJING).timestamp()) for d in dates],
                 dtype=np.int64)
    return Bars(symbol, "1d", t, cols["open"], cols["high"], cols["low"], cols["close"], cols["volume"], cols["amount"])


_events_cache: dict[str, dict] = {}


_index_cache: dict[str, dict] = {}
_small10_cache: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}


def _small10_series(panel: DailyPanel) -> tuple[np.ndarray, np.ndarray]:
    """面板内置小盘等权10%指数（严格因果）：t日涨幅 = t-1日合格股中总市值最小10%在t日的等权对数收益（截断±25%），基点 1000。
    合格股（A股全市场）：非北交所、非ST（推断）、当日有成交、上市满250个交易日、20日均额>=3000万、收盘>=2元、有有效总市值。
    测试用的极小面板（股票数<100）在严格合格股为空时退化为非北交所/非ST/有总市值的全部股票。"""
    key = (str(panel.dir), panel.version, panel.shape)
    hit = _small10_cache.get(key)
    if hit is not None:
        return hit
    c = np.asarray(panel.field("close"), dtype=np.float64)
    T, N = c.shape
    dates = panel.dates.astype(np.int64)
    if T == 0 or N == 0:
        out = (dates, np.full(T, np.nan, dtype=np.float64))
        return out
    try:
        adj = np.asarray(panel.field("adj_factor"), dtype=np.float64)
    except FileNotFoundError:
        adj = np.ones_like(c)
    try:
        sh_tot = np.asarray(panel.field("shares_total"), dtype=np.float64)
    except FileNotFoundError:
        sh_tot = np.ones_like(c)
    try:
        amt = np.asarray(panel.field("amount"), dtype=np.float64)
    except FileNotFoundError:
        amt = np.full_like(c, 1e8)
    try:
        not_st = np.asarray(panel.field("st_infer")) != 1
    except FileNotFoundError:
        not_st = np.ones((T, N), dtype=bool)

    live = np.isfinite(c) & (c > 0)
    hfq = np.where(live & np.isfinite(adj) & (adj > 0), c * adj, np.nan)
    # 跨停牌前向填充（计算当日相对上一有效收盘的收益时，停牌日收益为 0，与面板回测口径一致）
    idx = np.where(live, np.arange(T)[:, None], 0)
    np.maximum.accumulate(idx, axis=0, out=idx)
    hfq_ff = np.take_along_axis(hfq, idx, axis=0)

    cap = np.where(live & np.isfinite(sh_tot) & (sh_tot > 0), c * sh_tot * 1e-4, np.nan)
    seen = np.cumsum(live, axis=0)
    if T > 0:
        seen = np.where(live[0:1, :], seen + 10000, seen)
    amt_z = np.where(live & np.isfinite(amt), amt, 0.0)
    cs = np.cumsum(amt_z, axis=0)
    amt20 = np.empty_like(amt_z)
    for t in range(T):
        amt20[t] = cs[t] / (t + 1) if t < 20 else (cs[t] - cs[t - 20]) / 20.0
    not_bj = np.array([not s.startswith("bj") for s in panel.symbols], dtype=bool)[None, :]
    elig = not_bj & not_st & live & (seen > 250) & (amt20 >= 3e7) & (c >= 2.0) & np.isfinite(cap) & (cap > 0)
    fallback = (not_bj & not_st & live & np.isfinite(cap) & (cap > 0)) if N < 100 else None

    out_c = np.full(T, 1000.0, dtype=np.float64)
    val = 1000.0
    for t in range(1, T):
        m = elig[t - 1]
        cnt = int(m.sum())
        if cnt == 0 and fallback is not None:
            m = fallback[t - 1]
            cnt = int(m.sum())
        if cnt > 0:
            cols = np.nonzero(m)[0]
            k = max(1, int(cnt * 0.10))
            if k < cnt:
                part = np.argpartition(cap[t - 1, cols], k - 1)[:k]
                sel = cols[part]
            else:
                sel = cols
            p0 = hfq_ff[t - 1, sel]
            p1 = hfq_ff[t, sel]
            ok = np.isfinite(p0) & (p0 > 0) & np.isfinite(p1) & (p1 > 0)
            if ok.any():
                lr = np.clip(np.log(p1[ok] / p0[ok]), -0.25, 0.25)
                val *= float(np.exp(np.mean(lr)))
        out_c[t] = val
    _small10_cache.clear()
    _small10_cache[key] = (dates, out_c)
    return dates, out_c


def small10_today_close(base: DailyPanel, r1: int, row: dict, prev_val: float) -> float:
    """盘中/实盘 LivePanel 用：按上一个交易日（r1-1）的底10%小盘合格股，用今日 14:30 定格价格推进小盘指数一步。"""
    if r1 <= 0:
        return prev_val
    c_prev_all = np.asarray(base.field("close")[:r1], dtype=np.float64)
    T0, N = c_prev_all.shape
    c_prev = c_prev_all[-1]
    live_prev = np.isfinite(c_prev) & (c_prev > 0)
    try:
        adj_prev = np.asarray(base.field("adj_factor")[r1 - 1], dtype=np.float64)
    except FileNotFoundError:
        adj_prev = np.ones(N, dtype=np.float64)
    try:
        sh_prev = np.asarray(base.field("shares_total")[r1 - 1], dtype=np.float64)
    except FileNotFoundError:
        sh_prev = np.ones(N, dtype=np.float64)
    try:
        not_st = np.asarray(base.field("st_infer")[r1 - 1]) != 1
    except FileNotFoundError:
        not_st = np.ones(N, dtype=bool)
    try:
        a_win = np.asarray(base.field("amount")[max(0, r1 - 20):r1], dtype=np.float64)
        c_win = c_prev_all[max(0, T0 - 20):T0]
        amt20 = np.mean(np.where(np.isfinite(c_win) & (c_win > 0) & np.isfinite(a_win), a_win, 0.0), axis=0)
    except FileNotFoundError:
        amt20 = np.full(N, 1e8, dtype=np.float64)

    seen = np.sum(np.isfinite(c_prev_all) & (c_prev_all > 0), axis=0)
    seen = np.where(np.isfinite(c_prev_all[0]) & (c_prev_all[0] > 0), seen + 10000, seen)
    cap = np.where(live_prev & np.isfinite(sh_prev) & (sh_prev > 0), c_prev * sh_prev * 1e-4, np.nan)
    not_bj = np.array([not s.startswith("bj") for s in base.symbols], dtype=bool)
    m = not_bj & not_st & live_prev & (seen > 250) & (amt20 >= 3e7) & (c_prev >= 2.0) & np.isfinite(cap) & (cap > 0)
    cnt = int(m.sum())
    if cnt == 0 and N < 100:
        m = not_bj & not_st & live_prev & np.isfinite(cap) & (cap > 0)
        cnt = int(m.sum())
    if cnt == 0:
        return prev_val
    cols = np.nonzero(m)[0]
    k = max(1, int(cnt * 0.10))
    sel = cols[np.argpartition(cap[cols], k - 1)[:k]] if k < cnt else cols
    p0 = c_prev[sel] * adj_prev[sel]
    c_now = np.asarray(row["close"], dtype=np.float64)[sel]
    adj_now = np.asarray(row.get("adj_factor", np.ones(N)), dtype=np.float64)[sel]
    p1 = np.where(np.isfinite(c_now) & (c_now > 0) & np.isfinite(adj_now) & (adj_now > 0), c_now * adj_now, p0)
    ok = np.isfinite(p0) & (p0 > 0) & np.isfinite(p1) & (p1 > 0)
    if not ok.any():
        return prev_val
    lr = np.clip(np.log(p1[ok] / p0[ok]), -0.25, 0.25)
    return prev_val * float(np.exp(np.mean(lr)))


def _index_bars(panel: DailyPanel, symbol: str, limit: int | None):
    """指数日线（index_daily.npz 或内置合成指数 small10）。成交量换成股（文件里是 vipdoc 原样的「手」，见 vipdoc.index_day_volume_mult），
    和个股日线、盘中报价同一单位，周月季线由它汇总也是股。旧版本库没有成交量时给 NaN（不拿 0 冒充）。"""
    from datetime import datetime

    from ..clock import BEIJING
    from ..plugin.contract import Bars
    from .vipdoc import index_day_volume_mult

    if symbol == "small10":
        dates, out_c = _small10_series(panel)
        if limit:
            dates, out_c = dates[-limit:], out_c[-limit:]
        if dates.size == 0:
            return None
        t = np.array([int(datetime(d // 10000, d // 100 % 100, d % 100, 15, 0, tzinfo=BEIJING).timestamp()) for d in dates],
                     dtype=np.int64)
        nan = np.full(dates.size, np.nan, dtype=np.float64)
        return Bars("small10", "1d", t, out_c.copy(), out_c.copy(), out_c.copy(), out_c.copy(), nan, nan.copy())

    f = panel.dir / "index_daily.npz"
    if not f.exists():
        return None
    z = _index_cache.get(str(f))
    if z is None:
        with np.load(f) as raw:
            z = {k: raw[k] for k in raw.files}
        _index_cache.clear()
        _index_cache[str(f)] = z
    syms = list(z["symbols"])
    if symbol not in syms:
        return None
    k = syms.index(symbol)
    c = z["close"][:, k]
    rows = np.nonzero(~np.isnan(c))[0]
    if limit:
        rows = rows[-limit:]
    if rows.size == 0:
        return None
    dates = panel.dates[rows].astype(np.int64)
    col = lambda n: (z[n][rows, k].astype(np.float64) if n in z else np.full(rows.size, np.nan))
    t = np.array([int(datetime(d // 10000, d // 100 % 100, d % 100, 15, 0, tzinfo=BEIJING).timestamp()) for d in dates],
                 dtype=np.int64)
    return Bars(symbol, "1d", t, col("open"), col("high"), col("low"), col("close"),
                col("volume") * index_day_volume_mult(z), col("amount"))


def events_for(panel: DailyPanel, symbol: str):
    """这只股票的除权除息事件（gbbq 类别 1，已合并 TDXAPI 补缺）；按面板版本缓存。没有返回 None。"""
    ev_path = panel.dir / "corp_events.npy"
    if not ev_path.exists():
        return None
    ev = _events_cache.get(str(ev_path))
    if ev is None:
        allev = np.load(ev_path)
        allev = allev[allev["category"] == 1]
        ev = _events_by_symbol(allev, symbols_of(allev), set(panel.symbols))
        _events_cache.clear()                       # 只留当前版本，旧版本的不占内存
        _events_cache[str(ev_path)] = ev
    return ev.get(symbol)
