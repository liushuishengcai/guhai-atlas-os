"""波段高低点（示例插件的引擎）。

- 波段高点：这根的最高价是它前后各 K 根里最高的（并列时取最早的一根）；低点同理。要等后面 K 根走完才确认，
  所以最近 K 根里不会出现新的点——已经确认的点以后也不会变（不重画）。
- 最近一段的区间：最近 RANGE 根 K 线的最高价、最低价，以及这段从哪根开始。

同样的 K 线输入必须得到逐字节相同的结果：不用系统时钟、随机数，浮点数统一保留 2 位小数（金样测试比对）。
"""
from __future__ import annotations

from atlas_core.plugin import Bars, Context

K = 5               # 左右各看几根
RANGE = 60          # 区间看最近几根
KEEP = 40           # 只给最近的几个波段点（前端画太多看不清）


def swings(high: list[float], low: list[float], k: int = K) -> list[tuple[int, str, float]]:
    """→ [(下标, "high"|"low", 价格)]，按下标排序。"""
    n = len(high)
    out = []
    for i in range(k, n - k):
        win_h = high[i - k: i + k + 1]
        if high[i] == max(win_h) and high[i] > max(high[i - k: i], default=float("-inf")):
            out.append((i, "high", high[i]))
        win_l = low[i - k: i + k + 1]
        if low[i] == min(win_l) and low[i] < min(low[i - k: i], default=float("inf")):
            out.append((i, "low", low[i]))
    return out


def compute(bars: Bars, ctx: Context) -> dict:
    high = [float(x) for x in bars.high]
    low = [float(x) for x in bars.low]
    t = [int(x) for x in bars.t]
    pts = swings(high, low)[-KEEP:]
    n = min(RANGE, len(t))
    seg_h, seg_l = high[-n:], low[-n:]
    hi_i = len(t) - n + seg_h.index(max(seg_h))
    lo_i = len(t) - n + seg_l.index(min(seg_l))
    return {
        "k": K,
        "swings": [{"t": t[i], "kind": kind, "p": round(p, 2)} for i, kind, p in pts],
        "range": {"n": n, "t0": t[-n], "t1": t[-1], "hi": round(high[hi_i], 2), "hi_t": t[hi_i],
                  "lo": round(low[lo_i], 2), "lo_t": t[lo_i]},
    }
