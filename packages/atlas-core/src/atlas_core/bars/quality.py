"""数据完整性检查（需求文档 14：入库时检查缺失交易日、价格异常、复权跳变，并出检查报告）。

检查项：
- 覆盖：股票数、交易日、停牌天数、疑似退市；
- 价格异常：最高 < 最低、开收超出高低范围；
- 复权跳变：当日涨跌幅（相对除权参考价）超出当天涨跌停范围。分类为
  · 合法：注册制新股前 5 天、2005–2007 年股权分置改革复牌、长期停牌后复牌（重组、恢复上市）、
    已退市股票最后 30 个交易日（退市整理期）；
  · 可疑：其余，通常是漏了除权记录（本地 gbbq 和 TDXAPI 都没有）；
- 股本连续性：上一条变动的「后总股本」与下一条的「前总股本」不一致的记录数。
"""
from __future__ import annotations

import numpy as np

from ..backtest.kernel import limit_ratio
from .store import DailyPanel

REFORM_END = 20071231          # 股权分置改革基本完成；之前复牌首日可能不设涨跌幅
LONG_SUSPENSION = 20           # 停牌超过这么多个交易日后复牌，首日可能不设涨跌幅（重组、恢复上市）
IPO_FREE_DAYS = 5              # 注册制新股上市前 5 个交易日不设涨跌幅
DELIST_WINDOW = 30             # 已退市股票最后 30 个交易日（退市整理期首日等可能不设涨跌幅）


def registration_since(symbol: str) -> int | None:
    """该板块新股「前 5 日不设涨跌幅」的起始日期。"""
    if symbol.startswith(("sh68", "bj")):
        return 0
    if symbol.startswith("sz30"):
        return 20200824
    if symbol.startswith(("sh60", "sz00")):
        return 20230410          # 全面注册制首批主板新股
    return None


def classify_jumps(p: DailyPanel) -> dict[str, np.ndarray]:
    """把「涨跌幅超出当天涨跌停范围」的股票日分类，返回各类布尔矩阵和涨跌幅矩阵。"""
    d = p.dates.astype(np.int64)
    c = np.asarray(p.field("close"), dtype=np.float64)
    ref = np.asarray(p.field("ex_ref"), dtype=np.float64)
    st = np.asarray(p.field("st_infer")) if (p.dir / "st_infer.npy").exists() else None
    n_d, n_s = c.shape
    traded = ~np.isnan(c)
    nth = np.cumsum(traded, axis=0)                          # 第几根 K 线（1 起）
    last = np.where(traded.any(0), n_d - 1 - np.argmax(traded[::-1], 0), -1)
    lim = limit_ratio(p.symbols, d, st).astype(np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret = c / ref - 1
    idx_t = np.arange(n_d)[:, None]
    pos = np.where(traded, idx_t, -1)
    prev_pos = np.maximum.accumulate(np.vstack([np.full((1, n_s), -1), pos[:-1]]), axis=0)
    gap = np.where(traded & (prev_pos >= 0), idx_t - prev_pos - 1, 0)
    beyond = traded & (nth > 1) & ~np.isnan(ret) & (np.abs(ret) > lim + 0.011)
    reg = np.array([r if (r := registration_since(s)) is not None else 10**9 for s in p.symbols])
    ipo = beyond & (nth <= IPO_FREE_DAYS) & (d[:, None] >= reg[None, :])
    reform = beyond & ~ipo & (d[:, None] <= REFORM_END)
    resume = beyond & ~ipo & ~reform & (gap >= LONG_SUSPENSION)
    delisted = (last >= 0) & (last < n_d - 30)
    delist = beyond & ~ipo & ~reform & ~resume & delisted[None, :] & (idx_t > (last - DELIST_WINDOW)[None, :])
    suspect = beyond & ~ipo & ~reform & ~resume & ~delist
    return {"beyond": beyond, "ipo": ipo, "reform": reform, "resume": resume, "delist": delist,
            "suspect": suspect, "ret": ret}


def check_panel(p: DailyPanel, events: np.ndarray | None = None, event_symbols: np.ndarray | None = None) -> dict:
    d = p.dates.astype(np.int64)
    o, h, l, c = (np.asarray(p.field(f), dtype=np.float64) for f in ("open", "high", "low", "close"))
    st = np.asarray(p.field("st_infer")) if (p.dir / "st_infer.npy").exists() else None
    n_d, n_s = c.shape
    traded = ~np.isnan(c)
    first = np.where(traded.any(0), np.argmax(traded, 0), -1)
    last = np.where(traded.any(0), n_d - 1 - np.argmax(traded[::-1], 0), -1)
    out: dict = {"symbols": n_s, "dates": int(n_d), "first_date": int(d[0]), "last_date": int(d[-1]),
                 "stock_days": int(traded.sum())}
    out["ended_before_last_30d"] = int(((last >= 0) & (last < n_d - 30)).sum())
    span = np.where(first >= 0, last - first + 1, 0)
    out["suspended_stock_days"] = int((span - traded.sum(0)).sum())
    bad_hl = traded & (h < l)
    bad_oc = traded & ((o > h + 1e-6) | (o < l - 1e-6) | (c > h + 1e-6) | (c < l - 1e-6))
    out["price_anomalies"] = {"high_lt_low": int(bad_hl.sum()), "open_close_outside_range": int(bad_oc.sum())}

    k = classify_jumps(p)
    suspect, ret = k["suspect"], k["ret"]
    inferred = np.load(p.dir / "corp_inferred.npy") if (p.dir / "corp_inferred.npy").exists() else None
    ii, jj = np.nonzero(suspect)
    out["jumps"] = {
        "beyond_limit_total": int(k["beyond"].sum()),
        "ipo_free_days": int(k["ipo"].sum()),
        "share_reform_period": int(k["reform"].sum()),
        "after_long_suspension": int(k["resume"].sum()),
        "delisting_window": int(k["delist"].sum()),
        "suspect": int(suspect.sum()),
        "suspect_symbols": int(np.unique(jj).size),
        "suspect_down": int((suspect & (ret < 0)).sum()),
        "neutralized_as_missing_event": int(inferred.sum()) if inferred is not None else 0,
        "examples": [(p.symbols[j], int(d[i]), round(float(ret[i, j]), 4)) for i, j in list(zip(ii, jj))[:40]],
    }
    if events is not None and event_symbols is not None:
        cap = np.isin(events["category"], (2, 3, 4, 5, 7, 8, 9, 10)) & (events["f4"] > 0)
        e, s = events[cap], event_symbols[cap]
        order = np.lexsort((e["date"], s))
        e, s = e[order], s[order]
        same = s[1:] == s[:-1]
        cont = np.isclose(e["f4"][:-1], e["f2"][1:], rtol=1e-4)
        out["capital_continuity"] = {"pairs": int(same.sum()), "mismatch": int((same & ~cont).sum())}
    if st is not None:
        yrs = d // 10000
        out["st_infer_by_year"] = {int(y): int((st[yrs == y] == 1).any(0).sum()) for y in np.unique(yrs)}
        out["st_uninferable_symbols"] = int((st == 2).all(0).sum())
    return out
