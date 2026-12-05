"""跑一个策略（需求文档 10.1、10.3～10.5）：策略公式在全市场全历史上算出信号 → 信号式内核成交 → 报告。

- 信号：每只股票按**自己的** K 线（停牌日不算一根）、价格用按时点后复权（只依赖当天及以前的除权，均线、涨跌幅不受除权缺口影响），
  RAWCLOSE 是不复权收盘价，CAPITAL/TOTALCAPITAL 是当天的股本，指数按日期对齐；分块算（控制内存），再按交易日放回全市场矩阵。
- 范围按当天判断：自选范围（名单是现在的名单，报告注明）、ST（历史 ST 用推断值，报告注明）、上市不满 N 个交易日的次新股、北交所。
- 成交用不复权的真实价格，除权按公司行为层处理（kernel/signals）。
- 成交（signals.py，2026-11-29 用户定）：每个交易日 14:30 按固定价格先卖后买、当天成交。成交价用 14:30 那根 30 分钟线的收盘价
  （调用方传 px；没有 30 分钟线的更早历史用当天收盘价代替，报告注明）；信号用当天的全天日线算（实盘用 14:30 定格的日线，
  尾盘半小时的变化会让实盘和回测有差别，报告注明）。
- 策略账本每天推进一天见 live.py（只算最近 LIVE_WINDOW 个交易日，前面留 WARMUP 根给均线这类指标起算）。
- 分阶段报告（10.8）：按市场阶段表（phases.py，调用方传入平台当前版本；没传时按规则现算）切净值曲线；
  牛熊覆盖度从第一次出现买入信号算起（例如用到 2019 年才有的数据的策略，之前没有信号，不算覆盖）。
"""
from __future__ import annotations

import time

import numpy as np

from ..formula import compile_formula
from .phases import build_table, phase_report, style_exposure
from .report import by_period, drawdown_curve, round_trips, summary
from .signals import SignalConfig, run_signals

ROLE = {"买入": "buy", "BUY": "buy", "卖出": "sell", "SELL": "sell",
        "排序": "rank", "RANK": "rank", "排序2": "rank2", "RANK2": "rank2",
        "排序3": "rank3", "RANK3": "rank3", "排序4": "rank4", "RANK4": "rank4",
        "池排序": "pool_rank", "POOL_RANK": "pool_rank",
        "择时": "timing", "TIMING": "timing"}
NUM_ROLES = {"rank", "rank2", "rank3", "rank4", "pool_rank"}
BOARDS = ("all", "main", "sh", "sz", "cyb")
CHUNK = 300
ENGINE = "1430-v1"              # 回测口径：14:30 定价、当天先卖后买（之前的报告没有这个字段，是「次日开盘成交」）
LIVE_WINDOW = 750
WARMUP = 250


def in_board(symbol: str, board: str) -> bool:
    """板块判断（按代码规则，涵盖历史上已退市的股票，避免纯板块范围产生幸存者偏差）。"""
    if board == "all":
        return True
    if board == "main":
        return symbol.startswith(("sh600", "sh601", "sh603", "sh605", "sz000", "sz001", "sz002", "sz003"))
    if board == "sh":
        return symbol.startswith("sh")
    if board == "sz":
        return symbol.startswith("sz")
    if board == "cyb":
        return symbol.startswith("sz30")
    return False


def scope_col_ok(panel_symbols: list[str], universe: dict, symbols: set | None) -> np.ndarray:
    """静态股票列过滤：symbols 给了名单按名单；symbols 为 None 时按 universe.scope 里的纯板块规则筛。"""
    ex_bj = bool(universe.get("exclude_bj"))
    if symbols is not None:
        return np.array([(s in symbols) and not (ex_bj and s.startswith("bj")) for s in panel_symbols], dtype=bool)
    scope = universe.get("scope") or ["all"]
    boards = [x for x in scope if x in BOARDS]
    if not boards or "all" in boards:
        return np.array([not (ex_bj and s.startswith("bj")) for s in panel_symbols], dtype=bool)
    return np.array([any(in_board(s, b) for b in boards) and not (ex_bj and s.startswith("bj")) for s in panel_symbols],
                    dtype=bool)


class _Window:
    """面板库最近一段（从第 r0 个交易日起）：只读视图，接口和 DailyPanel 一样（build_signals、eligibility、指数日线用）。"""
    def __init__(self, panel, r0: int):
        self.p, self.r0 = panel, r0
        self.dates = panel.dates[r0:]
        self.symbols, self.col_of, self.dir, self.version = panel.symbols, panel.col_of, panel.dir, panel.version

    @property
    def shape(self):
        return (self.dates.size, len(self.symbols))

    def field(self, name: str):
        return self.p.field(name)[self.r0:]

    def by_symbol(self, name: str):
        return None
BENCH = (("sh000300", "沪深300"), ("sh000852", "中证1000"))


def _index_close(panel, sym: str) -> tuple[np.ndarray, np.ndarray]:
    if hasattr(panel, "index_bars"):                 # 盘中视图：上一个交易日以前 + 今天 14:30 那根
        return panel.index_bars(sym)
    if isinstance(panel, _Window):                   # 只读一段时：指数取全历史，按日期对齐
        panel = panel.p
    from ..bars.corp import panel_bars
    from datetime import datetime
    from ..clock import BEIJING
    b = panel_bars(panel, sym)
    d = np.array([int(datetime.fromtimestamp(int(x), BEIJING).strftime("%Y%m%d")) for x in b.t], dtype=np.int64)
    return d, b


def build_signals(panel, prog, cols: list[int], deadline: float, chunk: int = CHUNK, prior=None) -> dict:
    """策略公式 → 全市场矩阵 {buy, sell, rank, timing, bars_seen}（[交易日, 股票]，没算的列 False / NaN）。
    prior：只算最近一段时，每只股票在这段之前已经有多少根（次新股判断用）。"""
    T, N = panel.shape
    roles = {}
    for i, st in enumerate([s for s in prog.stmts if s.kind in ("output", "expr")]):
        if st.kind == "output" and st.key in ROLE:
            roles[ROLE[st.key]] = i
    if "buy" not in roles:
        raise ValueError("策略公式要有「买入」输出")
    out = {"buy": np.zeros((T, N), dtype=bool), "seen": np.zeros((T, N), dtype=np.int32)}
    if "sell" in roles:
        out["sell"] = np.zeros((T, N), dtype=bool)
    if "timing" in roles:
        out["timing"] = np.zeros((T, N), dtype=bool)
    for k in NUM_ROLES:
        if k in roles:
            out[k] = np.full((T, N), np.nan, dtype=np.float32)
    pd = panel.dates.astype(np.float64)
    refs = {}
    for key in prog.needs:
        if key.startswith("ref:"):
            _, sym, fld = key.split(":")
            if sym not in refs:
                d, b = _index_close(panel, sym)
                refs[sym] = (d.astype(np.float64), {"open": b.open, "high": b.high, "low": b.low, "close": b.close,
                                                    "vol": np.asarray(b.volume) / 100.0, "amount": b.amount})
    # 纯指数语句按全市场交易日历先算一次，避免个股停牌导致 MA("SH000300$CLOSE",20) / MA("SMALL10$CLOSE",20) 等指数均线失真
    idx_pre: dict[int, np.ndarray] = {}
    if getattr(prog, "index_only_stmts", None):
        cal_frame = {"close": np.ones(T, dtype=np.float64), "date": pd}
        for sym, (d, cols_) in refs.items():
            pos = np.clip(np.searchsorted(d, pd), 0, d.size - 1)
            ok = d[pos] == pd
            for fld, src in cols_.items():
                cal_frame[f"ref:{sym}:{fld}"] = np.where(ok, np.asarray(src, dtype=np.float64)[pos], np.nan)
        idx_pre = prog.run_index_only(cal_frame, timeout=max(1.0, deadline - time.monotonic()))
    adj = panel.field("adj_factor")
    fields = {f: panel.field(f) for f in ("open", "high", "low", "close", "volume", "amount")}
    caps = {k: panel.field(src) for k, src in (("capital", "shares_float"), ("totalcapital", "shares_total")) if k in prog.needs}
    for k0 in range(0, len(cols), chunk):
        part = cols[k0:k0 + chunk]
        n = len(part)
        frame = {k: np.full((T, n), np.nan) for k in ("open", "high", "low", "close", "vol", "amount", "date", "rawclose",
                                                      *caps)}
        pre_chunk = {idx: np.full((T, n), np.nan, dtype=np.float64) for idx in idx_pre} if idx_pre else None
        rows_of = []
        for jj, j in enumerate(part):
            cl = np.asarray(fields["close"][:, j], dtype=np.float64)
            rows = np.nonzero(~np.isnan(cl))[0]
            rows_of.append(rows)
            if rows.size == 0:
                continue
            dst = slice(T - rows.size, T)
            f_ = np.asarray(adj[rows, j], dtype=np.float64)
            for f in ("open", "high", "low", "close"):
                frame[f][dst, jj] = np.round(np.asarray(fields[f][rows, j], dtype=np.float64), 2) * f_
            frame["vol"][dst, jj] = np.round(np.asarray(fields["volume"][rows, j], dtype=np.float64), 0) / 100.0
            frame["amount"][dst, jj] = np.round(np.asarray(fields["amount"][rows, j], dtype=np.float64), 0)
            frame["date"][dst, jj] = pd[rows]
            frame["rawclose"][dst, jj] = np.round(cl[rows], 2)
            for k, a in caps.items():
                frame[k][dst, jj] = np.asarray(a[rows, j], dtype=np.float64) * 100.0
            if pre_chunk is not None:
                for idx, arr1d in idx_pre.items():
                    pre_chunk[idx][dst, jj] = arr1d[rows]
        for sym, (d, cols_) in refs.items():
            dates = frame["date"]
            pos = np.clip(np.searchsorted(d, np.nan_to_num(dates, nan=-1)), 0, d.size - 1)
            ok = ~np.isnan(dates) & (d[pos] == dates)
            for fld, src in cols_.items():
                frame[f"ref:{sym}:{fld}"] = np.where(ok, np.asarray(src, dtype=np.float64)[pos], np.nan)
        res = prog.run(frame, timeout=max(1.0, deadline - time.monotonic()), precomputed=pre_chunk)
        for jj, j in enumerate(part):
            rows = rows_of[jj]
            if rows.size == 0:
                continue
            src = slice(T - rows.size, T)
            for role, i in roles.items():
                v = res.outputs[i].values[src, jj]
                if role in NUM_ROLES:
                    out[role][rows, j] = v
                else:
                    out[role][rows, j] = np.isfinite(v) & (v != 0)
            # 上市第几根：面板第一天就有数据的，是面板开始前就上市的老股，不能当成次新股
            if prior is not None:
                out["seen"][rows, j] = np.arange(1, rows.size + 1) + int(prior[j])
            else:
                out["seen"][rows, j] = np.arange(1, rows.size + 1) + (100000 if rows[0] == 0 else 0)
    return out


def eligibility(panel, universe: dict, symbols: set | None, seen: np.ndarray, timing: np.ndarray | None) -> np.ndarray:
    """当天能不能买：范围、ST（推断）、次新、北交所、择时（timing 为 None 时返回不含择时的基础合格池）。"""
    T, N = panel.shape
    col_ok = scope_col_ok(panel.symbols, universe, symbols)
    ok = np.broadcast_to(col_ok, (T, N)).copy()
    if universe.get("exclude_st"):
        try:
            ok &= np.asarray(panel.field("st_infer")) != 1
        except FileNotFoundError:
            pass
    nd = int(universe.get("exclude_new_days") or 0)
    if nd:
        ok &= seen > nd
    if timing is not None:
        ok &= timing
    return ok


def _pct_rank_sum(mats: list[np.ndarray], t: int, cols: np.ndarray, desc: bool) -> np.ndarray:
    """把多条排序因子在 cols 上各自转成 [0, 1] 百分位排名（0 最优）并等权求和，缺值记中性 0.5。"""
    m = cols.size
    if m == 0:
        return np.empty(0, dtype=np.float32)
    tot = np.zeros(m, dtype=np.float64)
    for arr in mats:
        v = np.asarray(arr[t, cols], dtype=np.float64)
        ok = np.isfinite(v)
        rk = np.full(m, 0.5, dtype=np.float64)
        cnt = int(ok.sum())
        if cnt > 1:
            idx = np.nonzero(ok)[0]
            key = -v[idx] if desc else v[idx]
            ord_i = np.lexsort((cols[idx], key))
            pos = np.empty(cnt, dtype=np.float64)
            pos[ord_i] = np.arange(cnt, dtype=np.float64) / (cnt - 1)
            rk[idx] = pos
        elif cnt == 1:
            rk[ok] = 0.0
        tot += rk
    return (tot / len(mats)).astype(np.float32)


def apply_ranking(sig: dict, elig_base: np.ndarray, definition: dict, *, row_start: int = 0, row_end: int | None = None):
    """处理两阶段池排序（池排序 → 池内排序）、多因子排名和（排序 + 排序2~4）以及跌出前 K 名卖出（sell.rank_exit）。
    elig_base：不含择时和买入过滤的基础合格池（用于池排序和跌出前 K 名排名，避免择时或短期过滤导致误卖）。
    返回 (buy_eff, rank_eff, rank_exit_mask, rank_desc_eff)。"""
    T, N = sig["buy"].shape
    row_end = T if row_end is None else row_end
    rk_cfg = definition.get("rank") or {}
    rank_exit_k = (definition.get("sell") or {}).get("rank_exit")
    pool_rank = sig.get("pool_rank")
    rank_mats = [sig[k] for k in ("rank", "rank2", "rank3", "rank4") if k in sig]
    rank_desc = rk_cfg.get("order", "desc") != "asc"
    pool_desc = rk_cfg.get("pool_order", "desc") != "asc"

    if pool_rank is None and len(rank_mats) <= 1 and rank_exit_k is None:
        return sig["buy"], sig.get("rank"), None, rank_desc

    buy_eff = sig["buy"].copy() if pool_rank is not None else sig["buy"]
    rx_mask = np.zeros((T, N), dtype=bool) if rank_exit_k is not None else None
    if len(rank_mats) > 1:
        rank_eff = np.full((T, N), np.nan, dtype=np.float32)
        rank_desc_eff = False                                  # 百分位排名和：0 最优，始终升序
    elif len(rank_mats) == 1:
        rank_eff = rank_mats[0]
        rank_desc_eff = rank_desc
    else:
        rank_eff = pool_rank
        rank_desc_eff = pool_desc

    pool_top = int(rk_cfg.get("pool_top") or rk_cfg.get("top") or 30)
    for t in range(row_start, row_end):
        if pool_rank is not None:
            cols = np.nonzero(elig_base[t] & np.isfinite(pool_rank[t]))[0]
            if cols.size == 0:
                buy_eff[t, :] = False
                continue
            pv = np.asarray(pool_rank[t, cols], dtype=np.float64)
            sorted_cols = cols[np.lexsort((cols, -pv if pool_desc else pv))]
            pool_cols = sorted_cols[:pool_top]
            in_pool = np.zeros(N, dtype=bool)
            in_pool[pool_cols] = True
            buy_eff[t] &= in_pool
            if rx_mask is not None:
                keep = np.zeros(N, dtype=bool)
                keep[sorted_cols[:rank_exit_k]] = True
                rx_mask[t] = ~keep
            if len(rank_mats) > 1:
                rank_eff[t, pool_cols] = _pct_rank_sum(rank_mats, t, pool_cols, rank_desc)
        else:
            if len(rank_mats) > 1:
                cols = np.nonzero(elig_base[t] & np.isfinite(rank_mats[0][t]))[0]
                if cols.size:
                    rank_eff[t, cols] = _pct_rank_sum(rank_mats, t, cols, rank_desc)
            if rx_mask is not None and rank_eff is not None:
                cols = np.nonzero(elig_base[t] & np.isfinite(rank_eff[t]))[0]
                if cols.size:
                    rv = np.asarray(rank_eff[t, cols], dtype=np.float64)
                    sorted_cols = cols[np.lexsort((cols, -rv if rank_desc_eff else rv))]
                    keep = np.zeros(N, dtype=bool)
                    keep[sorted_cols[:rank_exit_k]] = True
                    rx_mask[t] = ~keep
    return buy_eff, rank_eff, rx_mask, rank_desc_eff


def run_strategy(panel, definition: dict, symbols: set | None = None, *, start: int | None = None, end: int | None = None,
                 cash: float = 1_000_000.0, fees: dict | None = None, segments: bool = True, random_runs: int = 3,
                 timeout: float = 240.0, phases: dict | None = None, industry: dict | None = None, px=None) -> dict:
    """definition：atlas_core.strategy.clean 规范化过的策略定义。start/end：YYYYMMDD（含）。
    phases：市场阶段表 {version, hash, phases, stress}；industry：{symbol: 行业}（现在的分类，风格暴露用）。
    px：14:30 的成交价 [交易日, 股票]（和面板库对齐，没有的格子 NaN，用收盘价代替）；None = 全部用收盘价代替。"""
    t0 = time.monotonic()
    deadline = t0 + timeout
    prog = compile_formula(definition["formula"])
    T, N = panel.shape
    dates = panel.dates.astype(np.int64)
    i0 = int(np.searchsorted(dates, start)) if start else 0
    i1 = int(np.searchsorted(dates, end, side="right")) if end else T
    if i1 - i0 < 20:
        raise ValueError("回测区间太短（至少 20 个交易日）")
    col_ok = scope_col_ok(panel.symbols, definition["universe"], symbols)
    cols = [j for j in range(N) if col_ok[j]]
    if not cols:
        raise ValueError("股票范围里没有股票")
    sig = build_signals(panel, prog, cols, deadline)
    t_sig = time.monotonic() - t0
    elig_base = eligibility(panel, definition["universe"], symbols, sig["seen"], None)
    elig = (elig_base & sig["timing"]) if "timing" in sig else elig_base
    buy_eff, rank_eff, rx_mask, rank_desc_eff = apply_ranking(sig, elig_base, definition, row_start=i0, row_end=i1)
    cfg = _config(definition, cash, fees, rank_desc=rank_desc_eff)
    o, h, l, c, amt = (panel.field(f) for f in ("open", "high", "low", "close", "amount"))
    corp, last_valid = _corp(panel)

    def once(a, b, seed=None):
        return run_signals(o, h, l, c, amt, dates, panel.symbols, buy_eff, cfg, sell=sig.get("sell"), rank=rank_eff,
                           eligible=elig, rank_exit=rx_mask, start=a, end=b, corp=corp, last_valid=last_valid,
                           random_seed=seed, px=px)
    sig_rep = {**sig, "buy": buy_eff}
    out = _report(panel, definition, symbols, sig_rep, elig, once, i0, i1, cash, t0, t_sig, deadline, segments, random_runs,
                  phases, industry)
    out["symbols_total"] = len(cols)
    out["engine"] = ENGINE
    have = None if px is None else np.isfinite(np.asarray(px[i0:i1])).any(axis=1)
    first = int(dates[i0 + int(np.argmax(have))]) if have is not None and have.any() else None
    out["exec"] = {"rule": "14:30 定价，先卖后买，当天成交", "px_from": first, "approx_trades": out.pop("_approx", 0)}
    if first is None:
        out["notes"].insert(0, "成交价：没有 14:30 的价格（30 分钟线），全部按当天收盘价代替")
    elif first > int(dates[i0]):
        out["notes"].insert(0, f"成交价：{_ymd(first)} 起按 14:30 的价格；更早没有 30 分钟线，按当天收盘价代替")
    else:
        out["notes"].insert(0, "成交价：按 14:30 的价格（30 分钟线 14:30 那根的收盘价）")
    out["notes"].insert(1, "每天 14:30 先判断卖出（止盈止损也按 14:30 的价格，不看盘中最高最低），卖完再买，当天成交；"
                           "14:30 涨停的买不进、顺次买下一只，跌停或停牌的卖不出、第二天接着卖")
    out["notes"].insert(2, "信号用当天的全天日线算；实盘用 14:30 定格的日线，尾盘半小时的变化会让实盘和回测有差别")
    return out


def _ymd(d: int) -> str:
    return f"{d // 10000}-{d // 100 % 100:02d}-{d % 100:02d}"


def _config(definition: dict, cash: float, fees: dict | None, *, rank_desc: bool | None = None) -> SignalConfig:
    fees = fees or {}
    s, p = definition["sell"], definition["position"]
    rk = definition.get("rank") or {}
    rdesc = (rk.get("order", "desc") != "asc") if rank_desc is None else bool(rank_desc)
    return SignalConfig(mode=p["mode"], n=int(p.get("n") or 10), ratio=float(p.get("ratio") or 10) / 100, max_n=int(p.get("max_n") or 10),
                       rank_top=rk.get("top"), rank_desc=rdesc,
                       take_profit=s["take_profit"] / 100 if s.get("take_profit") else None,
                       stop_loss=s["stop_loss"] / 100 if s.get("stop_loss") else None, max_hold=s.get("max_hold"),
                       commission=float(fees.get("commission", 0.00025)), min_commission=float(fees.get("min_commission", 5.0)),
                       slippage=float(fees.get("slippage", 0.001)), initial_cash=float(cash))


def _corp(panel):
    T = panel.shape[0]
    corp = {k: panel.field(k) for k in ("ex_ref", "cash_div", "share_mult")}
    try:
        corp["st"] = panel.field("st_infer")
    except FileNotFoundError:
        pass
    cl = np.asarray(panel.field("close"))
    last_valid = np.where(np.isnan(cl).all(axis=0), -1, T - 1 - np.argmax(~np.isnan(cl[::-1]), axis=0))
    last_valid = np.where(last_valid >= T - 1, T + 10, last_valid)          # 还在交易的：不算退市
    return corp, last_valid


def _report(panel, definition, symbols, sig, elig, once, i0, i1, cash, t0, t_sig, deadline, segments, random_runs, phases, industry):
    main = once(i0, i1)
    approx = main.approx
    di = {int(d): i for i, d in enumerate(main.dates)}
    trips, buy_amt = round_trips(main.trades, di, panel.symbols)
    eq = main.equity
    bench = {}
    for sym, name in BENCH:
        d, b = _index_close(panel, sym)
        pos = np.searchsorted(d, main.dates)
        pos = np.clip(pos, 0, d.size - 1)
        ok = d[pos] == main.dates
        v = np.where(ok, np.asarray(b.close, dtype=np.float64)[pos], np.nan)
        first = v[np.isfinite(v)][0] if np.isfinite(v).any() else np.nan
        bench[name] = v / first * cash
    out = {"summary": summary(main.dates, eq, [t for t in trips if t["pnl_pct"] is not None], buy_amt),
           "dates": main.dates.tolist(), "equity": np.round(eq, 2).tolist(),
           "drawdown": np.round(drawdown_curve(eq), 5).tolist(),
           "bench": {k: [None if not np.isfinite(x) else round(float(x), 2) for x in v] for k, v in bench.items()},
           "bench_return": {k: (float(v[np.isfinite(v)][-1] / v[np.isfinite(v)][0] - 1) if np.isfinite(v).sum() > 1 else None)
                            for k, v in bench.items()},
           "trades": trips[-3000:], "trades_total": len(trips), **by_period(main.dates, eq, bench)}
    # 分阶段报告、风格暴露、牛熊覆盖度
    if phases is None:
        try:
            phases = {**build_table(panel.dir), "version": None}
        except (FileNotFoundError, KeyError):                     # 面板库没有指数全历史：不出分阶段报告
            phases = None
    sells = np.zeros(main.dates.size, dtype=np.int64)
    for d_, _j, side, *_r in main.trades:
        if side == "S":
            sells[di[int(d_)]] += 1
    hits = (sig["buy"][i0:i1] & elig[i0:i1]).any(axis=1)
    eff = int(main.dates[int(np.argmax(hits))]) if hits.any() else None
    out["phases"] = phase_report(main.dates, eq, bench.get("沪深300"), sells, phases, eff_start=eff) if phases else None
    try:
        cap = panel.field("cap_rank")[i0:i1]
    except FileNotFoundError:
        cap = None
    out["style"] = style_exposure(main.trades, main.dates, cap, panel.symbols, industry)
    if segments:                                                     # 分段独立回测：每年从同一笔资金重新起步
        segs = []
        years = main.dates // 10000
        for y in np.unique(years):
            idx = np.nonzero(years == y)[0]
            if idx.size < 20 or time.monotonic() > deadline:
                continue
            r = once(i0 + int(idx[0]), i0 + int(idx[-1]) + 1)
            segs.append({"year": int(y), "return": float(r.equity[-1] / r.equity[0] - 1),
                         "max_drawdown": float(drawdown_curve(r.equity).min()),
                         "trades": sum(1 for x in r.trades if x[2] == "S")})
        out["segments"] = segs
    if random_runs:                                                  # 随机对照
        rr = []
        for seed in range(1, random_runs + 1):
            if time.monotonic() > deadline:
                break
            r = once(i0, i1, seed)
            rr.append({"seed": seed, "total_return": float(r.equity[-1] / r.equity[0] - 1),
                       "max_drawdown": float(drawdown_curve(r.equity).min())})
        if rr:
            med = float(np.median([x["total_return"] for x in rr]))
            out["random"] = {"runs": rr, "median_return": med, "beats_random": out["summary"]["total_return"] > med}
    out["seconds"] = {"signals": round(t_sig, 2), "total": round(time.monotonic() - t0, 2)}
    out["_approx"] = approx
    out["approx"] = ["历史 ST：按价格涨跌幅推断（没有现成的历史名单），涨跌停幅度和排除 ST 可能和实际有出入",
                     "风格暴露：市值分位按当天近 20 日平均总市值排名（近似）；行业用现在的行业分类，没有历史归属，已退市的股票记为未分类"]
    if symbols is not None:
        out["approx"].append("股票范围：自选的名单是现在的名单，历史上不一定都在，存在幸存者偏差")
    out["notes"] = ["历史 ST 按价格涨跌幅推断（没有现成的历史名单），可能和实际有出入",
                    "股票退市前最后一个交易日还持有的，按当天收盘价卖出",
                    "成交价含滑点；每笔收益按成交价算，不含佣金和印花税（净值里扣了）"]
    if symbols is not None:
        out["notes"].append("自选的股票范围用的是现在的名单，历史上不一定都在，存在幸存者偏差")
    return out
