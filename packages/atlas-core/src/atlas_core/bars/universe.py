"""近似指数成分（需求文档 14）：没有历史成分，按当时的总市值排名近似。

- 市值 = 当天不复权收盘价 × 当天总股本（gbbq 股本按变动日生效，不偷看未来）；
- 用最近 WINDOW 个交易日的日均市值排名（接近中证指数「过去一段时间日均总市值」的做法，减少每天进出）；
- 排除：推断为 ST 的、上市不满 MIN_LISTED 个交易日的、当天停牌的；
- 排名 1–300 近似大盘（沪深 300），301–800 中盘（中证 500），801–1800 小盘（中证 1000）。
结果 cap_rank.npy（uint16）：名次，0 表示当天不参与排名。只是近似，报告里要注明。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .st import ST
from .store import DailyPanel

WINDOW = 20
MIN_LISTED = 60
BUCKETS = {"large": (1, 300), "mid": (301, 800), "small": (801, 1800)}
UNIVERSE_VERSION = 1


def build_cap_rank(panel_dir: str | Path) -> dict:
    import time
    t0 = time.perf_counter()
    p = DailyPanel(panel_dir)
    close = np.asarray(p.field("close"), dtype=np.float64)
    shares = np.asarray(p.field("shares_total"), dtype=np.float64)
    st = np.asarray(p.field("st_infer"))
    n_d, n_s = close.shape
    traded = ~np.isnan(close)
    cap = np.where(traded, close * shares, np.nan)                # 万元
    # 最近 WINDOW 个交易日的日均市值（只用有交易的日子）
    filled = np.nan_to_num(cap)
    cs = np.cumsum(filled, axis=0)
    cn = np.cumsum(traded, axis=0)
    lag_s = np.vstack([np.zeros((WINDOW, n_s)), cs[:-WINDOW]])
    lag_n = np.vstack([np.zeros((WINDOW, n_s)), cn[:-WINDOW]])
    cnt = cn - lag_n
    with np.errstate(invalid="ignore", divide="ignore"):
        avg = (cs - lag_s) / cnt
    listed_days = np.cumsum(traded, axis=0)
    ok = traded & (listed_days >= MIN_LISTED) & (st != ST) & ~np.isnan(avg) & (avg > 0)
    rank = np.zeros((n_d, n_s), dtype=np.uint16)
    for t in range(n_d):
        idx = np.nonzero(ok[t])[0]
        if idx.size:
            order = idx[np.argsort(-avg[t, idx], kind="stable")]
            rank[t, order] = np.arange(1, idx.size + 1, dtype=np.uint16)
    d = Path(panel_dir)
    np.save(d / ".cap_rank.tmp.npy", rank)
    (d / ".cap_rank.tmp.npy").replace(d / "cap_rank.npy")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta["cap_rank"] = {"version": UNIVERSE_VERSION, "window": WINDOW, "min_listed": MIN_LISTED, "buckets": BUCKETS,
                        "note": "近似成分：按当时日均总市值排名，排除推断 ST、新股、停牌；不是真实指数成分"}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {"seconds": round(time.perf_counter() - t0, 1), "ranked_last_day": int((rank[-1] > 0).sum())}
