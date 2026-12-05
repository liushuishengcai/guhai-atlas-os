"""回测报告的指标（需求文档 10.4）：收益曲线和基准、年化、最大回撤、夏普、胜率、盈亏比、换手率、平均持有天数、
逐年逐月收益、交易明细（一买一卖配成一笔）。分段独立回测、随机对照由调用方多跑几遍内核再汇总。"""
from __future__ import annotations

import numpy as np

DAYS_PER_YEAR = 244


def _mdd(eq: np.ndarray) -> float:
    if eq.size == 0:
        return 0.0
    peak = np.maximum.accumulate(eq)
    return float(((eq - peak) / peak).min())


def _avg_year_mdd(dates: np.ndarray, eq: np.ndarray) -> float:
    """年均回撤：每个自然年单独算当年的最大回撤（从上一年最后一天的净值起算），再取平均；头尾不满一年的也算一年。"""
    years = dates // 10000
    out, prev = [], None
    for y in np.unique(years):
        idx = np.nonzero(years == y)[0]
        seg = eq[idx] if prev is None else np.concatenate(([eq[prev]], eq[idx]))
        out.append(_mdd(seg))
        prev = idx[-1]
    return float(np.mean(out)) if out else 0.0


def summary(dates: np.ndarray, eq: np.ndarray, trips: list[dict], buy_amount: float) -> dict:
    if eq.size < 2:
        return {"days": int(eq.size)}
    ret = eq[-1] / eq[0] - 1
    years = eq.size / DAYS_PER_YEAR
    daily = np.diff(eq) / eq[:-1]
    sd = daily.std()
    wins = [t["pnl_pct"] for t in trips if t["pnl_pct"] > 0]
    losses = [t["pnl_pct"] for t in trips if t["pnl_pct"] <= 0]
    return {
        "total_return": float(ret),
        "annual_return": float((1 + ret) ** (1 / years) - 1) if ret > -1 else -1.0,
        "max_drawdown": _mdd(eq),
        "avg_year_drawdown": _avg_year_mdd(dates, eq),
        "sharpe": float(daily.mean() / sd * np.sqrt(DAYS_PER_YEAR)) if sd > 0 else 0.0,
        "win_rate": len(wins) / len(trips) if trips else None,
        "pl_ratio": (float(np.mean(wins)) / abs(float(np.mean(losses)))) if wins and losses and np.mean(losses) != 0 else None,
        "turnover": float(buy_amount / float(eq.mean()) / years) if years > 0 else None,      # 每年买入金额 ÷ 平均总资产
        "avg_hold_days": float(np.mean([t["hold_days"] for t in trips])) if trips else None,
        "trades": len(trips), "days": int(eq.size),
        "start": int(dates[0]), "end": int(dates[-1]), "final_equity": float(eq[-1]),
    }


def round_trips(trades: list, dates_index: dict, symbols: list[str]) -> tuple[list[dict], float]:
    """成交记录 → 一笔一笔的买卖（按买入先后配对；送转股算在这一笔里），和总买入金额。"""
    open_: dict[int, dict] = {}
    out, buy_amt = [], 0.0
    for d, j, side, px, sh, why in trades:
        if side == "B":
            open_[j] = {"symbol": symbols[j], "buy_date": d, "buy_px": round(px, 4), "shares": sh, "cost": px * sh, "cash": 0.0}
            buy_amt += px * sh
        elif side == "X" and j in open_:
            open_[j]["cash"] += px * (open_[j]["shares"])           # 分红（按除权前股数）
            open_[j]["shares"] += sh
        elif side == "S" and j in open_:
            t = open_.pop(j)
            value = px * sh + t["cash"]
            out.append({"symbol": t["symbol"], "buy_date": t["buy_date"], "buy_px": t["buy_px"], "sell_date": d, "sell_px": round(px, 4),
                        "shares": sh, "pnl_pct": round((value / t["cost"] - 1) * 100, 2),
                        "hold_days": dates_index[d] - dates_index[t["buy_date"]], "reason": why})   # 14:30 买、14:30 卖：过了几个交易日
    for j, t in open_.items():                                       # 回测结束还拿着的
        out.append({"symbol": t["symbol"], "buy_date": t["buy_date"], "buy_px": t["buy_px"], "sell_date": None, "sell_px": None,
                    "shares": t["shares"], "pnl_pct": None, "hold_days": None, "reason": "holding"})
    return out, buy_amt


def by_period(dates: np.ndarray, eq: np.ndarray, bench: dict[str, np.ndarray] | None = None) -> dict:
    """逐年、逐月收益（期末对期初，期初取上一期最后一天）；bench 同长度的基准净值。"""
    years = dates // 10000
    months = dates // 100
    def table(keys):
        out = []
        prev = None
        for k in np.unique(keys):
            idx = np.nonzero(keys == k)[0]
            base = prev if prev is not None else idx[0]
            row = {"period": int(k), "return": float(eq[idx[-1]] / eq[base] - 1)}
            for name, b in (bench or {}).items():
                row[name] = float(b[idx[-1]] / b[base] - 1) if np.isfinite(b[idx[-1]]) and np.isfinite(b[base]) else None
            out.append(row)
            prev = idx[-1]
        return out
    return {"yearly": table(years), "monthly": table(months)}


def drawdown_curve(eq: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(eq)
    return (eq - peak) / peak
