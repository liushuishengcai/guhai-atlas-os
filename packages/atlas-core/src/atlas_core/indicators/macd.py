"""MACD（12,26,9），通达信口径 hist = 2*(DIF-DEA)；平台内置常规指标，支持增量（7.3）。

EMA 口径与旧系统 chan_score/indicators.py 完全一致（第一个非空值起取 period 个的均值做种子，
之后递推；中途缺失沿用上一值），保证与旧系统数值逐位相同。增量 update 与整段重算逐字节一致。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..plugin.contract import Bars, Context

NAME, VERSION = "macd", "1.0.0"


@dataclass
class _Ema:
    period: int
    buf: list = field(default_factory=list)
    prev: float = math.nan
    started: bool = False

    def step(self, x: float) -> float:
        if not self.started:
            if math.isnan(x) and not self.buf:
                return math.nan                      # 前导缺失
            self.buf.append(x)
            if len(self.buf) < self.period:
                return math.nan
            seed = float(np.mean(np.asarray(self.buf, dtype="float64")))
            self.prev, self.started, self.buf = seed, True, []
            return seed
        if math.isnan(x):
            return self.prev
        alpha = 2.0 / (self.period + 1.0)
        self.prev = alpha * x + (1 - alpha) * self.prev
        return self.prev


@dataclass
class MacdState:
    fast: _Ema
    slow: _Ema
    sig: _Ema
    dif: list = field(default_factory=list)
    dea: list = field(default_factory=list)
    hist: list = field(default_factory=list)

    def push(self, c: float) -> None:
        d = self.fast.step(c) - self.slow.step(c)
        e = self.sig.step(d)
        self.dif.append(d)
        self.dea.append(e)
        self.hist.append(2.0 * (d - e))


def _params(ctx: Context) -> tuple[int, int, int]:
    p = dict(ctx.params)
    return int(p.get("fast", 12)), int(p.get("slow", 26)), int(p.get("signal", 9))


def _facts(st: MacdState) -> dict:
    nn = lambda xs: [None if math.isnan(x) else x for x in xs]
    return {"dif": nn(st.dif), "dea": nn(st.dea), "hist": nn(st.hist)}


def init_state(bars: Bars, ctx: Context) -> MacdState:
    f, s, g = _params(ctx)
    st = MacdState(_Ema(f), _Ema(s), _Ema(g))
    for c in bars.close.tolist():
        st.push(c)
    return st


def update(state: MacdState, new_bars: Bars, ctx: Context) -> tuple[MacdState, dict]:
    for c in new_bars.close.tolist():
        state.push(c)
    return state, _facts(state)


def compute(bars: Bars, ctx: Context) -> dict:
    return _facts(init_state(bars, ctx))


def compute_vectorized(close: np.ndarray, fast=12, slow=26, signal=9):
    """整段向量化口径（与旧系统同算法），返回 (dif, dea, hist)；供对照和批量用。"""
    def ema(v, period):
        v = np.asarray(v, dtype="float64")
        st, out = _Ema(period), np.empty(len(v))
        for i, x in enumerate(v.tolist()):
            out[i] = st.step(x)
        return out
    dif = ema(close, fast) - ema(close, slow)
    dea = ema(dif, signal)
    return dif, dea, 2.0 * (dif - dea)


class Macd:
    """增量接口对象（Incremental 协议）。"""
    init_state = staticmethod(init_state)
    update = staticmethod(update)
