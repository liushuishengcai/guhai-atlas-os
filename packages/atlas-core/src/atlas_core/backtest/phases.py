"""市场阶段表与分阶段报告（需求文档 10.8）。

阶段划分（规则第 1 版，参数在 RULES 里，改规则要升 rules 版本）：
1. 转折点：以上证指数收盘价为准，从阶段高点回撤 ≥ 20% 确认这个高点，从阶段低点上涨 ≥ 20% 确认这个低点，高低点交替；
2. 太短的波段并掉：一段不到 MIN_PHASE 个交易日（约 4 个月）的反弹或下跌，在外侧高低点仍是更高、更低时，
   看成上一段行情里的插曲（例如 2008 年熊市里几天的急涨）；
3. 震荡：每段行情开始后，指数还在起点附近（离起点低点 / 高点不到 10%）徘徊的那一截，长度 ≥ MIN_RANGE 个交易日的
   记为震荡，之后才算牛市 / 熊市；最后一个转折点之后还在进行的一段，涨跌没超过 20% 的也记为震荡；
4. 风格：每个阶段比较沪深 300 和中证 1000 的涨跌，相差 ≥ 10 个百分点记为大盘强或小盘强，否则均衡。

分阶段报告：按阶段表切回测的净值曲线（阶段起点取前一个交易日收盘），每段的策略收益、基准收益、超额、最大回撤、交易次数；
牛市、熊市、震荡三类汇总；压力区间单列；风格暴露（持仓市值分位、行业集中度）；牛熊覆盖度。
"""
from __future__ import annotations

import hashlib
import json

import numpy as np

RULES = {"version": 1, "index": "sh000001", "threshold": 0.20, "min_phase": 80, "band": 0.10, "min_range": 40,
         "style": ["sh000300", "sh000852"], "style_gap": 0.10, "start": 20050104}
KIND_NAME = {"bull": "牛市", "bear": "熊市", "range": "震荡"}
STYLE_NAME = {"large": "大盘强", "small": "小盘强", "even": "均衡"}
DEFAULT_STRESS = [
    {"name": "2008 年熊市", "start": 20080102, "end": 20081104},
    {"name": "2015 年股灾与熔断", "start": 20150612, "end": 20160128},
    {"name": "2018 年熊市", "start": 20180124, "end": 20190103},
    {"name": "2024 年初小盘流动性冲击", "start": 20240102, "end": 20240229},
]
SMALL_PCT = 0.30            # 持仓平均市值分位低于 30%（从小到大）：依赖小盘
ONE_INDUSTRY = 0.50         # 一个行业占持仓天数一半以上：依赖单一行业


# ---------------------------------------------------------------- 划分

def turning_points(c: np.ndarray, th: float) -> list[list]:
    """20% 规则的转折点 [[下标, 'peak'|'trough'], ...]，高低点交替。"""
    pts: list[list] = []
    state = None
    hi = lo = 0
    for i in range(1, c.size):
        if c[i] > c[hi]:
            hi = i
        if c[i] < c[lo]:
            lo = i
        if state != "down" and c[i] <= c[hi] * (1 - th):
            pts.append([hi, "peak"])
            state, lo = "down", i
        elif state != "up" and c[i] >= c[lo] * (1 + th):
            pts.append([lo, "trough"])
            state, hi = "up", i
    return pts


def _valid(c, pts, a, b) -> bool:
    """去掉 pts[a]、pts[b]（相邻两个）之后，两侧的点还是更高的高点、更低的低点。"""
    if a < 0 or b >= len(pts):
        return False
    left, right = (pts[a - 1] if a > 0 else None), (pts[b + 1] if b + 1 < len(pts) else None)
    for side in (left, right):
        if side is None:
            continue
        same = pts[a] if pts[a][1] == side[1] else pts[b]
        if side[1] == "peak" and c[side[0]] < c[same[0]]:
            return False
        if side[1] == "trough" and c[side[0]] > c[same[0]]:
            return False
    return left is not None and right is not None


def merge_short(c: np.ndarray, pts: list[list], min_len: int) -> list[list]:
    """反复并掉最短的、不到 min_len 个交易日的波段（只并确认了的、两侧都有转折点的）。"""
    pts = [list(p) for p in pts]
    while True:
        best = None
        for k in range(len(pts) - 1):
            n = pts[k + 1][0] - pts[k][0]
            if n >= min_len:
                continue
            for a in (k, k - 1, k + 1):
                if _valid(c, pts, a, a + 1):
                    if best is None or n < best[0]:
                        best = (n, a)
                    break
        if best is None:
            return pts
        del pts[best[1]:best[1] + 2]


def _style(dates, idx_close: dict, s: int, e: int, rules) -> dict:
    """阶段内大盘（沪深 300）和小盘（中证 1000）的涨跌。"""
    a, b = rules["style"]
    out = {}
    for k, sym in (("large", a), ("small", b)):
        d, c = idx_close.get(sym, (None, None))
        if d is None:
            out[k] = None
            continue
        i0 = int(np.searchsorted(d, s)) - 1          # 前一个交易日收盘
        i1 = int(np.searchsorted(d, e, side="right")) - 1
        out[k] = float(c[i1] / c[max(i0, 0)] - 1) if i1 > max(i0, 0) else None
    if out["large"] is None or out["small"] is None:
        style = "even"
    else:
        gap = out["large"] - out["small"]
        style = "large" if gap >= rules["style_gap"] else "small" if gap <= -rules["style_gap"] else "even"
    return {"style": style, "large_return": out["large"], "small_return": out["small"]}


def compute_phases(dates: np.ndarray, close: np.ndarray, idx_close: dict, rules: dict = RULES) -> list[dict]:
    """dates/close：上证指数全部历史（从 1990 年起，起点之前的行情用来定 2005 年时所处的阶段）。
    idx_close：{symbol: (dates, close)} 风格用。返回从 rules.start 起、连续覆盖到最后一个交易日的阶段列表。"""
    d = np.asarray(dates, dtype=np.int64)
    c = np.asarray(close, dtype=np.float64)
    pts = merge_short(c, turning_points(c, rules["threshold"]), rules["min_phase"])
    # 行情段：[起点下标, 终点下标, 方向]；最后一个转折点之后是进行中的一段
    legs = []
    for k in range(len(pts) - 1):
        legs.append([pts[k][0], pts[k + 1][0], "bull" if pts[k][1] == "trough" else "bear", False])
    if pts:
        legs.append([pts[-1][0], d.size - 1, "bull" if pts[-1][1] == "trough" else "bear", True])
    raw = []
    for i0, i1, kind, ongoing in legs:
        seg = c[i0:i1 + 1]
        base = c[i0]
        if kind == "bull":
            near = np.nonzero(seg <= base * (1 + rules["band"]))[0]
            reached = seg.max() >= base * (1 + rules["threshold"])
        else:
            near = np.nonzero(seg >= base * (1 - rules["band"]))[0]
            reached = seg.min() <= base * (1 - rules["threshold"])
        cut = i0 + int(near[-1]) if near.size else i0       # 最后一次还在起点附近的那天
        if ongoing and not reached:
            raw.append([i0, i1, "range"])
            continue
        if cut - i0 >= rules["min_range"] and cut < i1:
            raw.append([i0, cut, "range"])
            raw.append([cut, i1, kind])
        else:
            raw.append([i0, i1, kind])
    # 段与段首尾相接：前一段结束在转折点当天，下一段从第二天开始
    out = []
    for k, (i0, i1, kind) in enumerate(raw):
        s = i0 + 1 if k > 0 else i0
        if i1 < s:
            continue
        if out and out[-1]["kind"] == kind:                  # 相邻同类并成一段
            out[-1]["_i1"] = i1
            continue
        out.append({"_i0": s, "_i1": i1, "kind": kind})
    if out:
        out[-1]["ongoing"] = True
    first = int(np.searchsorted(d, rules["start"]))
    res = []
    for p in out:
        if p["_i1"] < first:
            continue
        i0, i1 = max(p["_i0"], first), p["_i1"]
        prev = c[i0 - 1] if i0 > 0 else c[i0]
        row = {"start": int(d[i0]), "end": int(d[i1]), "kind": p["kind"], "ongoing": bool(p.get("ongoing")),
               "index_from": round(float(prev), 2), "index_to": round(float(c[i1]), 2),
               "index_return": float(c[i1] / prev - 1), "days": int(i1 - i0 + 1)}
        row.update(_style(d, idx_close, row["start"], row["end"], rules))
        res.append(row)
    return res


def table_hash(phases: list[dict], stress: list[dict], rules: dict) -> str:
    """阶段表的内容指纹（进行中那段的终点不算：每天延长一天不算换版本）。"""
    key = [[p["start"], None if p.get("ongoing") else p["end"], p["kind"], None if p.get("ongoing") else p["style"]] for p in phases]
    raw = json.dumps({"p": key, "s": [[s["name"], s["start"], s["end"]] for s in stress], "r": rules}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def load_index(panel_dir) -> dict:
    """面板库里的常驻指数全历史 {symbol: (dates, close)}。"""
    from pathlib import Path
    f = Path(panel_dir) / "index_history.npz"
    with np.load(f) as z:
        return {str(s): (z[f"{s}_d"].astype(np.int64), z[f"{s}_close"].astype(np.float64)) for s in z["symbols"]}


def build_table(panel_dir, rules: dict = RULES, stress: list[dict] | None = None) -> dict:
    idx = load_index(panel_dir)
    d, c = idx[rules["index"]]
    ph = compute_phases(d, c, idx, rules)
    st = list(stress if stress is not None else DEFAULT_STRESS)
    return {"rules": rules, "phases": ph, "stress": st, "hash": table_hash(ph, st, rules), "data_end": int(d[-1])}


# ---------------------------------------------------------------- 报告

def _ret(eq, i0, i1):
    base = eq[i0 - 1] if i0 > 0 else eq[i0]
    return float(eq[i1] / base - 1)


def _mdd(x):
    peak = np.maximum.accumulate(x)
    return float(((x - peak) / peak).min()) if x.size else 0.0


def _slice(dates, s, e):
    i0 = int(np.searchsorted(dates, s))
    i1 = int(np.searchsorted(dates, e, side="right")) - 1
    return i0, i1


def phase_report(dates: np.ndarray, eq: np.ndarray, bench: np.ndarray | None, sells: np.ndarray, table: dict,
                 bench_name: str = "沪深300", eff_start: int | None = None) -> dict:
    """dates/eq：回测的交易日和净值；bench：同长度的基准净值（可有 NaN）；sells：每个交易日卖出的笔数。
    eff_start：第一次出现买入信号的日子（牛熊覆盖度从这天算；None 表示从来没有信号）。"""
    dates = np.asarray(dates, dtype=np.int64)
    eq = np.asarray(eq, dtype=np.float64)
    b = None if bench is None else np.asarray(bench, dtype=np.float64)

    def piece(s, e):
        i0, i1 = _slice(dates, s, e)
        if i1 < i0 or i1 < 0 or i0 >= dates.size:
            return None
        full = dates[0] <= s and dates[-1] >= e and eff_start is not None and eff_start <= s
        seg = eq[max(i0 - 1, 0):i1 + 1]
        r = {"return": _ret(eq, i0, i1), "max_drawdown": _mdd(seg), "trades": int(sells[i0:i1 + 1].sum()),
             "days": int(i1 - i0 + 1), "covered": "full" if full else "part",
             "from": int(dates[i0]), "to": int(dates[i1])}
        if b is not None:
            bb = b[max(i0 - 1, 0):i1 + 1]
            r["bench"] = float(bb[-1] / bb[0] - 1) if np.isfinite(bb[[0, -1]]).all() else None
            r["excess"] = r["return"] - r["bench"] if r["bench"] is not None else None
        return r

    rows = []
    for p in table["phases"]:
        r = piece(p["start"], p["end"])
        if r is None:
            continue
        rows.append({"start": p["start"], "end": p["end"], "kind": p["kind"], "style": p["style"], "ongoing": p.get("ongoing", False),
                     "note": p.get("note", ""), "index_return": p["index_return"], **r})
    kinds = {}
    for k in ("bull", "bear", "range"):
        rs = [r for r in rows if r["kind"] == k]
        if not rs:
            kinds[k] = None
            continue
        g = float(np.prod([1 + r["return"] for r in rs]) - 1)
        bs = [r.get("bench") for r in rs]
        gb = float(np.prod([1 + x for x in bs]) - 1) if bs and all(x is not None for x in bs) else None
        days = sum(r["days"] for r in rs)
        kinds[k] = {"phases": len(rs), "days": days, "return": g, "bench": gb, "excess": (g - gb) if gb is not None else None,
                    "annual": float((1 + g) ** (244 / days) - 1) if days and g > -1 else None,
                    "win_phases": sum(1 for r in rs if r.get("excess") is not None and r["excess"] > 0)}
    stress = []
    for s in table.get("stress") or []:
        r = piece(s["start"], s["end"])
        stress.append({"name": s["name"], "start": s["start"], "end": s["end"], **(r or {"covered": "none"})})
    full = {k: any(r["kind"] == k and r["covered"] == "full" and not r["ongoing"] for r in rows) for k in ("bull", "bear")}
    makes = [k for k in ("bull", "bear", "range") if kinds.get(k) and kinds[k]["return"] > 0]
    return {"version": table.get("version"), "hash": table.get("hash"), "bench_name": bench_name, "phases": rows, "kinds": kinds,
            "stress": stress, "coverage": {"bull": full["bull"], "bear": full["bear"], "ok": full["bull"] and full["bear"],
                                           "effective_start": eff_start},
            "only_one": len(makes) == 1 and all(kinds.get(k) for k in ("bull", "bear", "range")), "making": makes}


def style_exposure(trades: list, dates: np.ndarray, cap_rank: np.ndarray | None, symbols: list[str],
                   industry: dict | None) -> dict:
    """持仓的平均市值分位（0 最小、1 最大，按持有天数平均）和行业集中度（按持有天数）。
    trades：内核成交记录 (日期, 列号, B/S/X, …)；cap_rank：[交易日, 股票] 名次（1 最大，0 不参与排名），和 dates 对齐。"""
    di = {int(x): i for i, x in enumerate(dates)}
    open_, spans = {}, []
    for d, j, side, *_ in trades:
        if side == "B":
            open_[j] = di[int(d)]
        elif side == "S" and j in open_:
            spans.append((j, open_.pop(j), di[int(d)]))
    spans += [(j, i, len(dates)) for j, i in open_.items()]
    if not spans:
        return {"hold_days": 0}
    pct_sum = pct_n = 0.0
    ind: dict[str, int] = {}
    total = 0
    if cap_rank is not None:
        n_ranked = (np.asarray(cap_rank) > 0).sum(axis=1)
    for j, a, e in spans:
        if e <= a:
            continue
        total += e - a
        name = (industry or {}).get(symbols[j]) or "未分类"
        ind[name] = ind.get(name, 0) + (e - a)
        if cap_rank is not None:
            rk = np.asarray(cap_rank[a:e, j], dtype=np.float64)
            nn = n_ranked[a:e].astype(np.float64)
            ok = (rk > 0) & (nn > 1)
            pct = 1 - (rk[ok] - 1) / (nn[ok] - 1)
            pct_sum += float(pct.sum())
            pct_n += int(ok.sum())
    top = sorted(ind.items(), key=lambda x: -x[1])
    shares = [(k, v / total) for k, v in top] if total else []
    avg = pct_sum / pct_n if pct_n else None
    hhi = float(sum(s * s for _, s in shares)) if shares else None
    known = [s for k, s in shares if k != "未分类"]
    return {"hold_days": int(total), "cap_pct": avg, "cap_coverage": (pct_n / total) if total else None,
            "industries": [{"name": k, "share": s} for k, s in shares[:8]], "industry_count": len(shares), "hhi": hhi,
            "small": avg is not None and avg < SMALL_PCT, "one_industry": bool(known) and max(known) >= ONE_INDUSTRY}
