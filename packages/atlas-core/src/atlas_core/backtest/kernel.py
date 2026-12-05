"""日线回测内核。

成交规则（需求文档 10.3）：
- 收盘后出信号，下一交易日开盘价成交；
- 开盘涨停买不进；一字跌停卖不出，顺延到能成交的那天；停牌不能成交；
- T+1：当天买入的不能当天卖；
- 止损止盈：前一天收盘后挂好的价位，盘中碰到才成交；同一天两个都碰到按止损算；
- 100 股整数倍；佣金（最低 5 元）、印花税（按日期取当时税率）、滑点。

- 除权除息（传入 corp 时，M1）：除权日持仓按 gbbq 收到税前现金分红和送转股（配股按不参与）；
  涨跌停价按「除权参考价」算；止损止盈价随除权同比例调整。不传 corp 时按不复权价计算（只能测性能）。
- 历史 ST（传入 corp["st"] 时）：推断为 ST 的按 ±5% 涨跌停。
- 交易用不复权的真实价格；信号请用后复权价（panel 的 adj_factor），避免除权缺口造成假信号。

接口：调用方给出「评分矩阵」score[交易日, 股票]，越大越好，NaN 表示当天不可选。
内核每 rebalance_days 个交易日在收盘后取评分前 top_n 只作为目标持仓。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np


@dataclass
class BacktestConfig:
    top_n: int = 10
    rebalance_days: int = 5
    stop_loss: float | None = 0.08        # 相对买入价下跌比例
    take_profit: float | None = None
    max_hold_days: int | None = None
    commission: float = 0.00025
    min_commission: float = 5.0
    slippage: float = 0.001               # 单边
    initial_cash: float = 1_000_000.0
    lot: int = 100


@dataclass
class BacktestResult:
    dates: np.ndarray
    equity: np.ndarray
    trades: list[tuple] = field(default_factory=list)   # (日期, 代码列号, "B"/"S", 价格, 股数, 原因)
    seconds: float = 0.0

    def summary(self) -> dict:
        eq = self.equity
        if eq.size < 2:
            return {}
        ret = eq[-1] / eq[0] - 1
        years = eq.size / 244
        peak = np.maximum.accumulate(eq)
        mdd = float(((eq - peak) / peak).min())
        daily = np.diff(eq) / eq[:-1]
        sharpe = float(daily.mean() / daily.std() * np.sqrt(244)) if daily.std() > 0 else 0.0
        return {
            "total_return": float(ret),
            "annual_return": float((1 + ret) ** (1 / years) - 1) if years > 0 and ret > -1 else -1.0,
            "max_drawdown": mdd, "sharpe": sharpe,
            "trades": sum(1 for x in self.trades if x[2] in ("B", "S")), "days": int(eq.size), "seconds": round(self.seconds, 3),
        }


def stamp_tax_rate(yyyymmdd: int, side: str) -> float:
    """印花税（按当时税率）。"""
    if yyyymmdd < 20080424:
        return 0.003
    if yyyymmdd < 20080919:
        return 0.001
    if side == "B":
        return 0.0
    return 0.001 if yyyymmdd < 20230828 else 0.0005


def limit_ratio(symbols: list[str], dates: np.ndarray, st: np.ndarray | None = None) -> np.ndarray:
    """涨跌停幅度矩阵 [交易日, 股票]。st（1=推断 ST）给出时，ST 当天按 ±5%。"""
    n_d, n_s = dates.size, len(symbols)
    lim = np.full((n_d, n_s), 0.10, dtype=np.float32)
    after_gem = dates >= 20200824
    for j, s in enumerate(symbols):
        if s.startswith("sh68"):
            lim[:, j] = 0.20
        elif s.startswith("sz30"):
            lim[after_gem, j] = 0.20
        elif s.startswith("bj"):
            lim[:, j] = 0.30
    if st is not None:
        lim[np.asarray(st) == 1] = 0.05
    return lim


def _ffill(a: np.ndarray) -> np.ndarray:
    """沿时间轴前向填充 NaN（停牌日沿用前一收盘价）。"""
    out = np.array(a, dtype=np.float32, copy=True)
    n_d = out.shape[0]
    idx = np.where(~np.isnan(out), np.arange(n_d)[:, None], 0)
    np.maximum.accumulate(idx, axis=0, out=idx)
    out = out[idx, np.arange(out.shape[1])[None, :]]
    return out


def run_backtest(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray,
                 dates: np.ndarray, symbols: list[str], score: np.ndarray,
                 cfg: BacktestConfig, start: int = 0, end: int | None = None,
                 corp: dict | None = None) -> BacktestResult:
    """corp：可选的公司行为层 {"ex_ref", "cash_div", "share_mult", "st"}，形状与价格矩阵相同（见 bars/corp.py）。"""
    t0 = time.perf_counter()
    end = dates.size if end is None else end
    o, h, l, c = (np.asarray(x[start:end]) for x in (o, h, l, c))
    dates = dates[start:end]
    score = np.asarray(score[start:end])
    n_d = dates.size
    prev_raw = np.vstack([np.full((1, c.shape[1]), np.nan, dtype=np.float32), _ffill(c)[:-1]])
    if corp is not None:
        ex_ref = np.round(np.asarray(corp["ex_ref"][start:end], dtype=np.float64), 2)   # 交易所参考价保留两位
        cash_div = np.asarray(corp["cash_div"][start:end])
        share_mult = np.asarray(corp["share_mult"][start:end])
        st = corp.get("st")
        st = None if st is None else np.asarray(st[start:end])
        prev_close = np.where(np.isnan(ex_ref), prev_raw, ex_ref)
        has_ca = (cash_div != 0) | (share_mult != 1)
    else:
        prev_close, has_ca, st = prev_raw, None, None
    lim = limit_ratio(symbols, dates, st)
    up_px = np.round(prev_close * (1 + lim), 2)
    dn_px = np.round(prev_close * (1 - lim), 2)

    cash = cfg.initial_cash
    pos: dict[int, list] = {}          # 列号 -> [股数, 买入价, 买入日序号]
    pending_sell: dict[int, str] = {}  # 列号 -> 原因
    pending_buy: list[int] = []
    equity = np.empty(n_d, dtype=np.float64)
    trades: list[tuple] = []
    last_px = np.full(c.shape[1], np.nan)

    def fee(amount: float, side: str, d: int) -> float:
        return max(amount * cfg.commission, cfg.min_commission) + amount * stamp_tax_rate(d, side)

    for t in range(n_d):
        d = int(dates[t])
        ot, ht, lt, ct = o[t], h[t], l[t], c[t]
        live = ~np.isnan(ct)
        last_px[live] = ct[live]

        # 0) 除权除息：持有到昨天收盘的仓位收到分红和送转股，成本价同比例调整
        if has_ca is not None and pos:
            for j in [j for j in pos if has_ca[t, j]]:
                sh, cost, bt = pos[j]
                cash += sh * float(cash_div[t, j])
                new_sh = int(sh * float(share_mult[t, j]) + 1e-6)
                ratio = float(prev_close[t, j] / prev_raw[t, j]) if prev_raw[t, j] > 0 else 1.0
                pos[j] = [new_sh, cost * ratio, bt]
                trades.append((d, j, "X", float(cash_div[t, j]), new_sh - sh, "corporate_action"))

        # 1) 开盘：执行昨天收盘后定下的卖单
        for j in list(pending_sell):
            if j not in pos:
                pending_sell.pop(j)
                continue
            if np.isnan(ot[j]):
                continue  # 停牌：顺延
            one_word_down = ot[j] == ht[j] == lt[j] and ot[j] <= dn_px[t, j]
            if one_word_down:
                continue  # 一字跌停：顺延
            sh, _, _ = pos.pop(j)
            px = float(ot[j]) * (1 - cfg.slippage)
            amt = sh * px
            cash += amt - fee(amt, "S", d)
            trades.append((d, j, "S", px, sh, pending_sell.pop(j)))
        # 2) 开盘：执行买单（等权分配剩余资金）
        slots = cfg.top_n - len(pos)
        if pending_buy and slots > 0:
            budget = cash / slots
            for j in pending_buy[:slots]:
                if j in pos or np.isnan(ot[j]) or ot[j] >= up_px[t, j]:
                    continue  # 停牌或开盘涨停：买不进
                px = float(ot[j]) * (1 + cfg.slippage)
                sh = int(budget / px / cfg.lot) * cfg.lot
                if sh <= 0:
                    continue
                amt = sh * px
                f = fee(amt, "B", d)
                if amt + f > cash:
                    continue
                cash -= amt + f
                pos[j] = [sh, px, t]
                trades.append((d, j, "B", px, sh, "signal"))
        pending_buy = []

        # 3) 盘中：止损止盈（T+1，当天买的不卖）
        for j in list(pos):
            sh, cost, bt = pos[j]
            if bt == t or np.isnan(ot[j]):
                continue
            px = None
            if cfg.stop_loss is not None:
                sp = cost * (1 - cfg.stop_loss)
                if lt[j] <= sp:
                    px, why = min(float(ot[j]), sp), "stop_loss"
            if px is None and cfg.take_profit is not None:
                tp = cost * (1 + cfg.take_profit)
                if ht[j] >= tp:
                    px, why = max(float(ot[j]), tp), "take_profit"
            if px is not None and not (ot[j] == ht[j] == lt[j] and ot[j] <= dn_px[t, j]):
                pos.pop(j)
                pending_sell.pop(j, None)
                px *= (1 - cfg.slippage)
                amt = sh * px
                cash += amt - fee(amt, "S", d)
                trades.append((d, j, "S", px, sh, why))

        # 4) 收盘：记净值，出明天的信号
        equity[t] = cash + sum(sh * last_px[j] for j, (sh, _, _) in pos.items())
        if cfg.max_hold_days:
            for j, (_, _, bt) in pos.items():
                if t - bt + 1 >= cfg.max_hold_days:
                    pending_sell.setdefault(j, "max_hold")
        if t % cfg.rebalance_days == 0:
            s = score[t]
            ok = ~np.isnan(s) & live
            cand = np.nonzero(ok)[0]
            top = cand[:0]
            if cand.size:
                k = min(cfg.top_n, cand.size)
                top = cand[np.argpartition(-s[cand], k - 1)[:k]]
                top = top[np.argsort(-s[top])]
            target = set(top.tolist())   # 没有候选时目标为空：全部卖出
            for j in pos:
                if j not in target:
                    pending_sell.setdefault(j, "rebalance")
            pending_buy = [j for j in top.tolist() if j not in pos]

    return BacktestResult(dates, equity, trades, time.perf_counter() - t0)
