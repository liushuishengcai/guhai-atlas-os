"""平台常规指标（需求文档 2.2、9.2「常规指标」）：MA（含 MA170）、MACD、成交量均线、KDJ、BOLL、RSI。

口径与通达信公式一致（图表上的数值要和用户在通达信里看到的一样）：
- MA(X,N)：简单平均，前 N-1 根为空；
- EMA(X,N)：Y = (2X + (N-1)Y') / (N+1)，**第一根就等于 X**（通达信做法；和旧系统插件用的「前 N 个均值做种子」不同，
  那一份在 indicators/macd.py 里，供迁移插件逐位对齐）；
- SMA(X,N,M)：Y = (M·X + (N-M)·Y') / N，第一根等于 X；
- MACD(12,26,9)：DIF = EMA(C,12) - EMA(C,26)，DEA = EMA(DIF,9)，MACD = 2(DIF - DEA)；
- KDJ(9,3,3)：RSV = (C - LLV(L,9)) / (HHV(H,9) - LLV(L,9)) × 100，从第 9 根起算（区间为 0 时 RSV 记 50），
  K = SMA(RSV,3,1)，D = SMA(K,3,1)，J = 3K - 2D；
- BOLL(20,2)：MID = MA(C,20)，UPPER/LOWER = MID ± 2·STD(C,20)，STD 为样本标准差（n-1，通达信 STD）；
- RSI(6,12,24)：LC = REF(C,1)，RSI = SMA(MAX(C-LC,0),N,1) / SMA(|C-LC|,N,1) × 100；SMA 从第二根起算，
  前 N 根不显示，分母为 0 记 50。

KDJ、RSI 起算与平盘的处理和旧系统前端（frontend/js/chart-indicators.js）一致，老用户看到的数值不变。
TDXAPI 的 formula_MACD 不能当日线参照：实测同一只股票相邻几天的值大幅跳动、与日线 MACD 对不上，推测是终端当时所在周期的结果。

前端有一份逐行对应的 JS 实现（web/src/chart/indicators.js），测试保证两边逐点一致。
空值用 NaN（JSON 里输出 null）。
"""
from __future__ import annotations

import numpy as np

NAN = float("nan")


def ma(x, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.size, np.nan)
    if x.size >= n:
        # 窗口里有空值才输出空值（直接累加的话，一个 NaN 会让后面全部变成 NaN）
        isn = np.isnan(x)
        c = np.cumsum(np.insert(np.where(isn, 0.0, x), 0, 0.0))
        m = np.cumsum(np.insert(isn.astype(np.int64), 0, 0))
        out[n - 1:] = np.where(m[n:] - m[:-n] == 0, (c[n:] - c[:-n]) / n, np.nan)
    return out


def ema(x, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.size, np.nan)
    y = NAN
    for i, v in enumerate(x):
        if np.isnan(v):
            out[i] = y
            continue
        y = v if np.isnan(y) else (2 * v + (n - 1) * y) / (n + 1)
        out[i] = y
    return out


def sma(x, n: int, m: int = 1) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.size, np.nan)
    y = NAN
    for i, v in enumerate(x):
        if np.isnan(v):
            out[i] = y
            continue
        y = v if np.isnan(y) else (m * v + (n - m) * y) / n
        out[i] = y
    return out


def macd(close, fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    dif = ema(close, fast) - ema(close, slow)
    dea = ema(dif, signal)
    return {"dif": dif, "dea": dea, "macd": 2 * (dif - dea)}


def _rolling(x: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.empty(x.size)
    for i in range(x.size):
        out[i] = fn(x[max(0, i - n + 1):i + 1])
    return out


def kdj(high, low, close, n: int = 9, m1: int = 3, m2: int = 3) -> dict:
    h, l, c = (np.asarray(a, dtype=np.float64) for a in (high, low, close))
    hh, ll = _rolling(h, n, np.max), _rolling(l, n, np.min)
    rng = hh - ll
    rsv = np.where(rng > 0, (c - ll) / np.where(rng > 0, rng, 1) * 100, 50.0)
    rsv[:n - 1] = np.nan                         # 不足 n 根不算（与旧系统一致）
    k = sma(rsv, m1, 1)
    d = sma(k, m2, 1)
    return {"k": k, "d": d, "j": 3 * k - 2 * d}


def boll(close, n: int = 20, width: float = 2.0) -> dict:
    c = np.asarray(close, dtype=np.float64)
    mid = ma(c, n)
    sd = np.full(c.size, np.nan)
    for i in range(n - 1, c.size):
        sd[i] = np.std(c[i - n + 1:i + 1], ddof=1)
    return {"mid": mid, "upper": mid + width * sd, "lower": mid - width * sd}


def rsi(close, n: int) -> np.ndarray:
    c = np.asarray(close, dtype=np.float64)
    diff = np.full(c.size, np.nan)
    diff[1:] = c[1:] - c[:-1]
    up = sma(np.where(np.isnan(diff), np.nan, np.maximum(diff, 0)), n, 1)
    dn = sma(np.where(np.isnan(diff), np.nan, np.abs(diff)), n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(dn > 0, up / dn * 100, 50.0)
    out[np.isnan(dn)] = np.nan
    out[:n] = np.nan                             # 前 n 根不显示（与旧系统一致）
    return out


DEFAULT_MA = (5, 10, 20, 60, 170)


def compute_all(o, h, l, c, v) -> dict:
    """图表默认要的全部指标（给前后端一致性测试用）。"""
    out = {f"ma{n}": ma(c, n) for n in DEFAULT_MA}
    out.update({f"vma{n}": ma(v, n) for n in (5, 10)})
    out.update({f"macd_{k}": x for k, x in macd(c).items()})
    out.update({f"kdj_{k}": x for k, x in kdj(h, l, c).items()})
    out.update({f"boll_{k}": x for k, x in boll(c).items()})
    out.update({f"rsi{n}": rsi(c, n) for n in (6, 12, 24)})
    return out
