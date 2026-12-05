"""公式函数库：数组形状 [股票, 根数]（每只股票一行、时间连续），每个函数沿最后一维（时间）计算。

约定（文档站从这里的说明生成）：
- 数值都是 float64；条件为真记 1、假记 0；无效值（数据不够、除数为 0、DRAWNULL）记 NaN，不画；
- 和无效值比较的结果是 0（不成立）；四则运算碰到无效值，结果也无效；
- 窗口类函数（MA、SUM、HHV、COUNT 等）要窗口里 N 根都有效才有值，前 N-1 根无效；N=0 表示从第一根算起；
- EMA、SMA、DMA 这类递推函数第一根等于原值，遇到无效值沿用上一根的结果（和平台常规指标一致）；
- 只收「只看当时及以前」的函数：会改写过去的（ZIG、PEAK、TROUGH、BACKSET、REFX、CONST、ISLASTBAR 等）一律不收。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

NAN = float("nan")
MAX_WINDOW = 5000            # 变量周期（例如 REF(C,BARSLAST(…))）和慢函数的窗口上限


@dataclass
class Func:
    name: str
    impl: object
    nargs: tuple                     # (最少, 最多)
    cat: str
    usage: str
    desc: str
    example: str = ""
    const: tuple = ()                # 第几个参数（从 0 起）必须是常数
    draw: str = ""                   # 绘图函数：text icon stick number polyline
    aliases: tuple = ()


FUNCS: dict[str, Func] = {}
CATEGORIES = ("引用", "统计", "逻辑", "数学", "绘图")


def reg(name, nargs, cat, usage, desc, example="", const=(), draw="", aliases=()):
    def deco(fn):
        f = Func(name, fn, nargs if isinstance(nargs, tuple) else (nargs, nargs), cat, usage, desc, example, const, draw, aliases)
        FUNCS[name] = f
        for a in aliases:
            FUNCS[a] = f
        return fn
    return deco


# ------------------------------------------------------------------ 工具
def shift(x: np.ndarray, k: int) -> np.ndarray:
    """往后移 k 根（REF）：前 k 根补无效值。"""
    if k <= 0:
        return x
    out = np.full_like(x, np.nan)
    if k < x.shape[-1]:
        out[..., k:] = x[..., :-k]
    return out


def truth(x: np.ndarray) -> np.ndarray:
    """条件成立：非 0 且有效。"""
    with np.errstate(invalid="ignore"):
        return np.abs(x) > 0                   # NaN 比较为假：一次就同时排除 0 和无效值


def b2f(m: np.ndarray) -> np.ndarray:
    return m.astype(np.float64)


def win(n, shape_t: int) -> int:
    n = int(n)
    if n < 0:
        raise ValueError("周期不能是负数")
    return n


def rolling_sum(x: np.ndarray, n: int) -> np.ndarray:
    """窗口和：窗口里有无效值就无效（与平台 MA 同一算法，逐位一致）；n=0 从第一根累加（跳过无效值）。"""
    isn = np.isnan(x)
    c = np.cumsum(np.where(isn, 0.0, x), axis=-1)
    if n == 0:
        return np.where(np.cumsum(~isn, axis=-1) > 0, c, np.nan)
    t = x.shape[-1]
    out = np.full_like(x, np.nan)
    if t >= n:
        m = np.cumsum(isn, axis=-1, dtype=np.int32)
        # 第 n-1 根：c - 0（与「前面补 0 的累加数组相减」逐位相同）
        out[..., n - 1] = c[..., n - 1]
        np.subtract(c[..., n:], c[..., :-n], out=out[..., n:])
        bad = np.empty(m.shape[:-1] + (t - n + 1,), dtype=bool)
        bad[..., 0] = m[..., n - 1] > 0
        np.greater(m[..., n:], m[..., :-n], out=bad[..., 1:])
        out[..., n - 1:][bad] = np.nan
    return out


def full_window(x: np.ndarray, n: int) -> np.ndarray:
    """每一根的窗口里 n 根是否都有效。"""
    if n == 0:
        return np.cumsum(~np.isnan(x), axis=-1) > 0
    return ~np.isnan(rolling_sum(np.where(np.isnan(x), np.nan, 0.0), n))


def window_reduce(x: np.ndarray, n: int, op) -> np.ndarray:
    """窗口最大 / 最小（op = np.fmax / np.fmin，忽略无效值），倍增法 O(T·log n)；有效性另外判断。"""
    if n == 0:
        return op.accumulate(x, axis=-1)
    t = x.shape[-1]
    if n == 1 or t == 0:
        return x.copy()
    k, cur = 1, x.copy()
    while k * 2 <= n:                         # cur = 长度 k 的窗口结果
        cur = op(cur, shift(cur, k))
        k *= 2
    if k < n:
        cur = op(cur, shift(cur, n - k))
    return cur


def recursive(x: np.ndarray, step) -> np.ndarray:
    """递推：y = step(x, y_prev)；第一根有效值等于 x；x 无效时沿用上一根。

    按时间一行一行算（先转成 [根数, 股票] 让每一行在内存里连续）；常见情况（只有开头是无效值）每根只做一次选择。"""
    xt = np.ascontiguousarray(np.moveaxis(x, -1, 0))
    out = np.empty_like(xt)
    isn = np.isnan(xt)
    seen = np.cumsum(~isn, axis=0) > 0
    with np.errstate(invalid="ignore"):
        if not (isn & seen).any():                 # 中间没有无效值：开头那一根取原值，之后递推
            first = seen & ~np.vstack([np.zeros((1,) + xt.shape[1:], dtype=bool), seen[:-1]])
            y = np.full(xt.shape[1:], np.nan)
            for i in range(xt.shape[0]):
                y = np.where(first[i], xt[i], step(xt[i], y))
                out[i] = y
        else:
            y = np.full(xt.shape[1:], np.nan)
            for i in range(xt.shape[0]):
                v = xt[i]
                y = np.where(isn[i], y, np.where(np.isnan(y), v, step(v, y)))
                out[i] = y
    return np.moveaxis(out, 0, -1)


def periods(n, x: np.ndarray) -> np.ndarray:
    """变量周期 → 每根一个整数（无效记 -1）。"""
    a = np.broadcast_to(np.asarray(n, dtype=np.float64), x.shape)
    out = np.where(np.isnan(a), -1, np.floor(a)).astype(np.int64)
    if (out > MAX_WINDOW).any():
        raise ValueError(f"周期太大（最多 {MAX_WINDOW}）")
    return out


def gather_back(x: np.ndarray, k: np.ndarray) -> np.ndarray:
    """每根取往前 k 根的值（k 是每根一个整数；无效或越界记无效值）。"""
    t = x.shape[-1]
    rows = np.arange(t) - k
    ok = (k >= 0) & (rows >= 0)
    got = np.take_along_axis(x, np.clip(rows, 0, max(t - 1, 0)), axis=-1) if t else x
    return np.where(ok, got, np.nan)


# ------------------------------------------------------------------ 引用
@reg("REF", 2, "引用", "REF(X,N)", "N 根以前的 X；N 可以是变量（例如 REF(C,BARSLAST(条件))）。前 N 根无效。",
     "REF(CLOSE,1) 昨收")
def f_ref(x, n):
    if np.ndim(n) == 0:
        return shift(x, win(n, x.shape[-1]))
    return gather_back(x, periods(n, x))


@reg("MA", 2, "引用", "MA(X,N)", "X 的 N 日简单平均。", "MA(CLOSE,5)", const=(1,))
def f_ma(x, n):
    n = win(n, x.shape[-1])
    if n == 0:
        raise ValueError("MA 的周期要大于 0")
    return rolling_sum(x, n) / n


@reg("EMA", 2, "引用", "EMA(X,N)", "指数平均：Y = (2·X + (N-1)·Y') / (N+1)，第一根等于 X。", "EMA(CLOSE,12)", const=(1,),
     aliases=("EXPMA",))
def f_ema(x, n):
    n = win(n, x.shape[-1])
    if n == 0:
        raise ValueError("EMA 的周期要大于 0")
    return recursive(x, lambda v, y: (2 * v + (n - 1) * y) / (n + 1))


@reg("SMA", (2, 3), "引用", "SMA(X,N,M)", "移动平均：Y = (M·X + (N-M)·Y') / N，第一根等于 X；M 不写默认 1，要小于 N。",
     "SMA(CLOSE,3,1)", const=(1, 2))
def f_sma(x, n, m=1.0):
    n, m = float(n), float(m)
    if n <= 0 or m <= 0 or m > n:
        raise ValueError("SMA 要求 0 < M ≤ N")
    return recursive(x, lambda v, y: (m * v + (n - m) * y) / n)


@reg("DMA", 2, "引用", "DMA(X,A)", "动态平均：Y = A·X + (1-A)·Y'，A 在 0 到 1 之间，可以是变量。", "DMA(CLOSE,0.1)")
def f_dma(x, a):
    a = np.broadcast_to(np.asarray(a, dtype=np.float64), x.shape)
    out = np.full_like(x, np.nan)
    y = np.full(x.shape[:-1], np.nan)
    for i in range(x.shape[-1]):
        v, ai = x[..., i], np.clip(a[..., i], 0.0, 1.0)
        with np.errstate(invalid="ignore"):
            nxt = ai * v + (1 - ai) * y
        y = np.where(np.isnan(v) | np.isnan(ai), y, np.where(np.isnan(y), v, nxt))
        out[..., i] = y
    return out


@reg("WMA", 2, "引用", "WMA(X,N)", "加权平均：越近的权重越大（1、2、…、N），前 N-1 根无效。", "WMA(CLOSE,10)", const=(1,))
def f_wma(x, n):
    n = win(n, x.shape[-1])
    if n == 0:
        raise ValueError("WMA 的周期要大于 0")
    acc = np.zeros_like(x)
    for k in range(n):
        acc = acc + (n - k) * shift(x, k)
    return np.where(full_window(x, n), acc / (n * (n + 1) / 2), np.nan)


@reg("HHV", 2, "引用", "HHV(X,N)", "N 根内 X 的最高值；N=0 从第一根算起。", "HHV(HIGH,20)", const=(1,))
def f_hhv(x, n):
    n = win(n, x.shape[-1])
    return np.where(full_window(x, n), window_reduce(x, n, np.fmax), np.nan)


@reg("LLV", 2, "引用", "LLV(X,N)", "N 根内 X 的最低值；N=0 从第一根算起。", "LLV(LOW,20)", const=(1,))
def f_llv(x, n):
    n = win(n, x.shape[-1])
    return np.where(full_window(x, n), window_reduce(x, n, np.fmin), np.nan)


def _bars_to_extreme(x, n, better):
    n = win(n, x.shape[-1])
    if n == 0:
        n = x.shape[-1]
    n = min(n, MAX_WINDOW, max(x.shape[-1], 1))
    best = x.copy()
    pos = np.zeros_like(x)
    for k in range(1, n):
        cand = shift(x, k)
        with np.errstate(invalid="ignore"):
            upd = better(cand, best)
        best = np.where(upd, cand, best)
        pos = np.where(upd, float(k), pos)
    return pos


@reg("HHVBARS", 2, "引用", "HHVBARS(X,N)", "N 根内最高值到现在隔了几根（同样高的取最近一根）；N=0 从第一根算起。",
     "HHVBARS(HIGH,20)", const=(1,))
def f_hhvbars(x, n):
    ok = full_window(x, win(n, x.shape[-1]))
    return np.where(ok, _bars_to_extreme(x, n, lambda c, b: c > b), np.nan)


@reg("LLVBARS", 2, "引用", "LLVBARS(X,N)", "N 根内最低值到现在隔了几根（同样低的取最近一根）；N=0 从第一根算起。",
     "LLVBARS(LOW,20)", const=(1,))
def f_llvbars(x, n):
    ok = full_window(x, win(n, x.shape[-1]))
    return np.where(ok, _bars_to_extreme(x, n, lambda c, b: c < b), np.nan)


@reg("SUM", 2, "引用", "SUM(X,N)", "N 根内 X 的总和；N=0 从第一根累加。", "SUM(VOL,5)", const=(1,))
def f_sum(x, n):
    return rolling_sum(x, win(n, x.shape[-1]))


@reg("BARSLAST", 1, "引用", "BARSLAST(X)", "上一次 X 成立到现在隔了几根（当根成立为 0）；从没成立过无效。", "BARSLAST(CROSS(C,MA(C,5)))")
def f_barslast(x):
    hit = truth(x)
    out = np.full_like(x, np.nan)
    last = np.full(x.shape[:-1], np.nan)
    for i in range(x.shape[-1]):
        last = np.where(hit[..., i], 0.0, last + 1)
        out[..., i] = last
    return out


@reg("BARSSINCE", 1, "引用", "BARSSINCE(X)", "第一次 X 成立到现在隔了几根；还没成立过无效。", "BARSSINCE(C>10)")
def f_barssince(x):
    hit = truth(x)
    first = np.cumsum(hit, axis=-1) > 0
    t = np.arange(x.shape[-1])
    start = np.minimum.accumulate(np.where(hit, t, x.shape[-1]), axis=-1)
    return np.where(first, t - start, np.nan).astype(np.float64)


@reg("BARSCOUNT", 1, "引用", "BARSCOUNT(X)", "从第一根有效数据到现在一共几根（含当根）。", "BARSCOUNT(CLOSE)")
def f_barscount(x):
    c = np.cumsum(~np.isnan(x), axis=-1).astype(np.float64)
    return np.where(c > 0, c, np.nan)


@reg("VALUEWHEN", 2, "引用", "VALUEWHEN(条件,X)", "条件成立时取 X 的值，不成立时保持上一次成立时的值。", "VALUEWHEN(CROSS(C,MA(C,5)),C)")
def f_valuewhen(cond, x):
    hit = truth(cond)
    out = np.full_like(x, np.nan)
    cur = np.full(x.shape[:-1], np.nan)
    for i in range(x.shape[-1]):
        cur = np.where(hit[..., i], x[..., i], cur)
        out[..., i] = cur
    return out


@reg("FILTER", 2, "引用", "FILTER(X,N)", "X 成立后，之后 N 根内再成立的都去掉（避免连续信号）。", "FILTER(CROSS(C,MA(C,5)),5)", const=(1,))
def f_filter(x, n):
    n = win(n, x.shape[-1])
    hit = truth(x)
    out = np.zeros_like(x)
    block = np.zeros(x.shape[:-1], dtype=np.int64)
    for i in range(x.shape[-1]):
        take = hit[..., i] & (block <= 0)
        out[..., i] = take
        block = np.where(take, n, block - 1)
    return np.where(np.isnan(x), np.nan, out)


# ------------------------------------------------------------------ 统计
@reg("COUNT", 2, "统计", "COUNT(条件,N)", "N 根内条件成立了几次；N=0 从第一根算起；N 可以是变量。", "COUNT(C>O,10)")
def f_count(x, n):
    v = np.where(np.isnan(x), np.nan, b2f(truth(x)))
    if np.ndim(n) == 0:
        return rolling_sum(v, win(n, x.shape[-1]))
    k = periods(n, x)                                    # 变量周期：累计数相减
    c = np.cumsum(np.where(np.isnan(v), 0.0, v), axis=-1)
    prev = gather_back(c, k)
    first = gather_back(np.cumsum(np.isnan(v), axis=-1).astype(np.float64), k)
    nan_now = np.cumsum(np.isnan(v), axis=-1)
    t = np.arange(x.shape[-1])
    prev = np.where((t - k) == -1, 0.0, prev)            # 窗口正好从第一根开始
    first = np.where((t - k) == -1, 0.0, first)
    ok = (k >= 1) & ~np.isnan(prev) & (nan_now - first == 0)
    return np.where(ok, c - prev, np.nan)


@reg("EVERY", 2, "统计", "EVERY(条件,N)", "N 根内条件一直成立。", "EVERY(C>MA(C,5),3)", const=(1,))
def f_every(x, n):
    n = win(n, x.shape[-1])
    c = f_count(x, n)
    return np.where(np.isnan(c), np.nan, b2f(c == (n if n else np.cumsum(~np.isnan(x), axis=-1))))


@reg("EXIST", 2, "统计", "EXIST(条件,N)", "N 根内条件至少成立过一次。", "EXIST(C>REF(C,1)*1.095,10)", const=(1,))
def f_exist(x, n):
    c = f_count(x, win(n, x.shape[-1]))
    with np.errstate(invalid="ignore"):
        return np.where(np.isnan(c), np.nan, b2f(c > 0))


@reg("LAST", 3, "统计", "LAST(条件,A,B)", "从前 A 根到前 B 根一直成立（A > B ≥ 0）。", "LAST(C>O,5,1)", const=(1, 2))
def f_last(x, a, b):
    a, b = win(a, x.shape[-1]), win(b, x.shape[-1])
    if a <= b:
        raise ValueError("LAST 要求 A > B")
    return f_every(shift(x, b), a - b + 1)


def _window_dev(x, n, fn):
    n = win(n, x.shape[-1])
    if n == 0:
        raise ValueError("周期要大于 0")
    mean = rolling_sum(x, n) / n
    acc = np.zeros_like(x)
    for k in range(n):
        acc = acc + fn(shift(x, k) - mean)
    return np.where(full_window(x, n), acc, np.nan), n


@reg("STD", 2, "统计", "STD(X,N)", "N 根内 X 的样本标准差（除以 N-1）。", "STD(CLOSE,20)", const=(1,))
def f_std(x, n):
    acc, n = _window_dev(x, n, np.square)
    return np.sqrt(acc / (n - 1)) if n > 1 else np.where(np.isnan(acc), np.nan, 0.0)


@reg("STDP", 2, "统计", "STDP(X,N)", "N 根内 X 的总体标准差（除以 N）。", "STDP(CLOSE,20)", const=(1,))
def f_stdp(x, n):
    acc, n = _window_dev(x, n, np.square)
    return np.sqrt(acc / n)


@reg("VAR", 2, "统计", "VAR(X,N)", "N 根内 X 的样本方差。", "VAR(CLOSE,20)", const=(1,))
def f_var(x, n):
    acc, n = _window_dev(x, n, np.square)
    return acc / (n - 1) if n > 1 else np.where(np.isnan(acc), np.nan, 0.0)


@reg("VARP", 2, "统计", "VARP(X,N)", "N 根内 X 的总体方差。", "VARP(CLOSE,20)", const=(1,))
def f_varp(x, n):
    acc, n = _window_dev(x, n, np.square)
    return acc / n


@reg("AVEDEV", 2, "统计", "AVEDEV(X,N)", "N 根内 X 的平均绝对偏差。", "AVEDEV(CLOSE,14)", const=(1,))
def f_avedev(x, n):
    acc, n = _window_dev(x, n, np.abs)
    return acc / n


def _regress(x, n):
    n = win(n, x.shape[-1])
    if n < 2:
        raise ValueError("周期至少是 2")
    # 窗口内横坐标 0..n-1（最早到当根），斜率 = Σ(i-ī)(y-ȳ) / Σ(i-ī)²
    mean = rolling_sum(x, n) / n
    ibar = (n - 1) / 2
    sxx = sum((i - ibar) ** 2 for i in range(n))
    sxy = np.zeros_like(x)
    for k in range(n):                       # 往前 k 根的横坐标是 n-1-k
        sxy = sxy + ((n - 1 - k) - ibar) * (shift(x, k) - mean)
    slope = np.where(full_window(x, n), sxy / sxx, np.nan)
    return slope, mean, ibar, n


@reg("SLOPE", 2, "统计", "SLOPE(X,N)", "N 根内 X 的线性回归斜率。", "SLOPE(CLOSE,20)", const=(1,))
def f_slope(x, n):
    return _regress(x, n)[0]


@reg("FORCAST", 2, "统计", "FORCAST(X,N)", "N 根内 X 线性回归在当根的预测值。", "FORCAST(CLOSE,20)", const=(1,))
def f_forcast(x, n):
    slope, mean, ibar, n = _regress(x, n)
    return mean + slope * ((n - 1) - ibar)


# ------------------------------------------------------------------ 逻辑
@reg("CROSS", 2, "逻辑", "CROSS(A,B)", "A 上穿 B：当根 A > B，上一根 A ≤ B。", "CROSS(MA(C,5),MA(C,10))")
def f_cross(a, b):
    with np.errstate(invalid="ignore"):
        now = a > b
        before = shift(a, 1) <= shift(b, 1)
    return b2f(now & before)


@reg("LONGCROSS", 3, "逻辑", "LONGCROSS(A,B,N)", "A 在前 N 根一直小于 B，当根上穿 B。", "LONGCROSS(MA(C,5),MA(C,10),5)", const=(2,))
def f_longcross(a, b, n):
    n = win(n, a.shape[-1])
    with np.errstate(invalid="ignore"):
        below = b2f(a < b)
    below = np.where(np.isnan(a) | np.isnan(b), np.nan, below)
    return b2f(truth(f_cross(a, b)) & truth(f_every(shift(below, 1), n)))


@reg("IF", 3, "逻辑", "IF(条件,A,B)", "条件成立取 A，否则取 B。", "IF(C>O,1,-1)", aliases=("IFF",))
def f_if(c, a, b):
    return np.where(truth(c), a, b)


@reg("IFN", 3, "逻辑", "IFN(条件,A,B)", "条件不成立取 A，否则取 B。", "IFN(C>O,1,-1)")
def f_ifn(c, a, b):
    return np.where(truth(c), b, a)


@reg("NOT", 1, "逻辑", "NOT(X)", "X 不成立记 1，成立记 0。", "NOT(C>O)")
def f_not(x):
    return np.where(np.isnan(x), np.nan, b2f(~truth(x)))


@reg("BETWEEN", 3, "逻辑", "BETWEEN(A,B,C)", "A 在 B 和 C 之间（含两端，B、C 谁大都行）。", "BETWEEN(C,MA(C,5),MA(C,10))")
def f_between(a, b, c):
    lo, hi = np.fmin(b, c), np.fmax(b, c)
    with np.errstate(invalid="ignore"):
        return b2f((a >= lo) & (a <= hi))


@reg("RANGE", 3, "逻辑", "RANGE(A,B,C)", "B < A < C。", "RANGE(C,10,20)")
def f_range(a, b, c):
    with np.errstate(invalid="ignore"):
        return b2f((a > b) & (a < c))


# ------------------------------------------------------------------ 数学
def _m(fn):
    def go(*a):
        with np.errstate(all="ignore"):
            r = fn(*a)
        r = np.asarray(r, dtype=np.float64)
        return np.where(np.isfinite(r), r, np.nan)
    return go


reg("ABS", 1, "数学", "ABS(X)", "绝对值。", "ABS(C-O)")(_m(np.abs))
reg("MAX", 2, "数学", "MAX(A,B)", "较大的一个（有一个无效就无效）。", "MAX(C,O)")(_m(np.maximum))
reg("MIN", 2, "数学", "MIN(A,B)", "较小的一个（有一个无效就无效）。", "MIN(C,O)")(_m(np.minimum))
reg("SQRT", 1, "数学", "SQRT(X)", "平方根；负数无效。", "SQRT(VOL)")(_m(np.sqrt))
reg("POW", 2, "数学", "POW(A,B)", "A 的 B 次方。", "POW(C,2)")(_m(np.power))
reg("EXP", 1, "数学", "EXP(X)", "e 的 X 次方。", "EXP(1)")(_m(np.exp))
reg("LN", 1, "数学", "LN(X)", "自然对数；不大于 0 无效。", "LN(C)")(_m(np.log))
reg("LOG", 1, "数学", "LOG(X)", "以 10 为底的对数；不大于 0 无效。", "LOG(VOL)")(_m(np.log10))
reg("CEILING", 1, "数学", "CEILING(X)", "向上取整。", "CEILING(C)")(_m(np.ceil))
reg("FLOOR", 1, "数学", "FLOOR(X)", "向下取整。", "FLOOR(C)")(_m(np.floor))
reg("INTPART", 1, "数学", "INTPART(X)", "取整数部分（向 0 取整）。", "INTPART(C)")(_m(np.trunc))
reg("SIGN", 1, "数学", "SIGN(X)", "正数 1、负数 -1、0 记 0。", "SIGN(C-O)")(_m(np.sign))
reg("REVERSE", 1, "数学", "REVERSE(X)", "取相反数（-X）。", "REVERSE(C-O)")(_m(np.negative))


@reg("MOD", 2, "数学", "MOD(A,B)", "A 除以 B 的余数（符号同 A）；B 为 0 无效。", "MOD(DATE,100)")
def f_mod(a, b):
    with np.errstate(all="ignore"):
        r = np.fmod(np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64))
    return np.where(np.isfinite(r), r, np.nan)


@reg("ROUND", 1, "数学", "ROUND(X)", "四舍五入到整数（.5 进位）。", "ROUND(C)")
def f_round(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(np.isnan(x), np.nan, np.sign(x) * np.floor(np.abs(x) + 0.5))


@reg("ROUND2", 2, "数学", "ROUND2(X,N)", "四舍五入保留 N 位小数。", "ROUND2(C,1)", const=(1,))
def f_round2(x, n):
    p = 10.0 ** int(n)
    return f_round(np.asarray(x, dtype=np.float64) * p) / p


# ------------------------------------------------------------------ 绘图（返回值是绘图对象，由执行器收集）
@dataclass
class Drawing:
    kind: str                    # text icon stick number polyline
    cond: np.ndarray
    args: list = field(default_factory=list)


@reg("DRAWTEXT", 3, "绘图", "DRAWTEXT(条件,价位,'文字')", "条件成立的那根，在价位处写文字。", "DRAWTEXT(CROSS(C,MA(C,5)),L*0.98,'买')",
     draw="text")
def f_drawtext(c, price, text):
    return Drawing("text", truth(c), [price, text])


@reg("DRAWICON", 3, "绘图", "DRAWICON(条件,价位,图标号)", "条件成立的那根，在价位处画图标（1 向上箭头、2 向下箭头、3 圆点、"
     "4 叉、5 买、6 卖，其余按圆点）。", "DRAWICON(CROSS(C,MA(C,5)),L,1)", const=(2,), draw="icon")
def f_drawicon(c, price, icon):
    return Drawing("icon", truth(c), [price, int(icon)])


@reg("STICKLINE", 5, "绘图", "STICKLINE(条件,价位1,价位2,宽度,空心)", "条件成立的那根，从价位1 到价位2 画柱（宽度 0～10，"
     "空心 0 实心、1 空心）。", "STICKLINE(C>O,C,O,8,0)", const=(3, 4), draw="stick")
def f_stickline(c, p1, p2, width, empty):
    return Drawing("stick", truth(c), [p1, p2, float(width), int(empty)])


@reg("DRAWNUMBER", 3, "绘图", "DRAWNUMBER(条件,价位,数值)", "条件成立的那根，在价位处写数值。", "DRAWNUMBER(C>REF(C,1)*1.095,H,C)",
     draw="number")
def f_drawnumber(c, price, number):
    return Drawing("number", truth(c), [price, number])


@reg("POLYLINE", 2, "绘图", "POLYLINE(条件,价位)", "把条件成立的各根的价位连成折线。", "POLYLINE(HIGH>=HHV(HIGH,20),HIGH)",
     draw="polyline", aliases=("PLOYLINE",))
def f_polyline(c, price):
    return Drawing("polyline", truth(c), [price])


# 不收的函数：给出原因（编辑器里提示）
REFUSED = {
    "ZIG": "之字转向会根据之后的行情改写过去的转折点（未来函数），不能用",
    "PEAK": "波峰要等之后的行情确认，会改写过去（未来函数），不能用",
    "PEAKBARS": "波峰要等之后的行情确认，会改写过去（未来函数），不能用",
    "TROUGH": "波谷要等之后的行情确认，会改写过去（未来函数），不能用",
    "TROUGHBARS": "波谷要等之后的行情确认，会改写过去（未来函数），不能用",
    "BACKSET": "会把信号往回画到过去的 K 线上（未来函数），不能用",
    "REFX": "引用的是之后的数据（未来函数），不能用",
    "REFXV": "引用的是之后的数据（未来函数），不能用",
    "CONST": "取的是最后一根的值，回放历史时会偷看未来，不能用",
    "ISLASTBAR": "回放历史时每一根都会变成「最后一根」，不能用",
    "CURRBARSCOUNT": "从最后一根往回数，回放历史时会变，不能用",
    "TOTALBARSCOUNT": "取的是总根数，回放历史时会变，不能用",
    "XMA": "居中平均要用到之后的数据（未来函数），不能用",
    "TDXDLL1": "不能调用外部程序库", "TDXDLL2": "不能调用外部程序库", "TDXDLL3": "不能调用外部程序库",
    "FINANCE": "财务数据暂时不能在公式里用", "DYNAINFO": "实时行情字段暂时不能在公式里用",
}
