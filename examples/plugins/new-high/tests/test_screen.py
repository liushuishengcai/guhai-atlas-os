from pathlib import Path

import numpy as np
import pytest

from atlas_core.plugin import Bars
from atlas_sdk.testing import Plugin, SampleMarket, sample_bars

ROOT = Path(__file__).resolve().parents[1]


def _with(b: Bars, close=None, volume=None) -> Bars:
    """把最后一根的收盘价、成交量改成给定值（造测试数据）。"""
    c, v, h = np.array(b.close), np.array(b.volume), np.array(b.high)
    if close is not None:
        c[-1] = close
        h[-1] = max(h[-1], close)
    if volume is not None:
        v[-1] = volume
    return Bars(b.symbol, b.period, np.array(b.t), np.array(b.open), h, np.minimum(np.array(b.low), c), c, v, np.array(b.amount))


def test_new_high():
    a = sample_bars(60, "sh600001", seed=1)
    a = _with(a, close=float(a.close.max()) + 1)                 # 最后一天创新高
    b = sample_bars(60, "sz000002", seed=2)
    b = _with(b, close=float(b.close[-20:].min()))               # 最后一天是低点
    m = SampleMarket({"sh600001": a, "sz000002": b, "sh600003": sample_bars(10, "sh600003", seed=3)})   # 上市不到 N 天
    out = Plugin(ROOT).screener("new-high", {"N": 20}, market=m)
    assert [h["symbol"] for h in out["hits"]] == ["sh600001"]
    assert out["total"] == 3 and out["day"] == str(m.trading_days()[-1])


def test_volume_surge():
    a = sample_bars(30, "sh600001", seed=1)
    a = _with(a, volume=float(a.volume[-6:-1].mean()) * 3)
    b = sample_bars(30, "sz000002", seed=2)
    b = _with(b, volume=float(b.volume[-6:-1].mean()) * 1.2)
    out = Plugin(ROOT).screener("volume-surge", {"N": 5, "X10": 20}, market=SampleMarket({"sh600001": a, "sz000002": b}))
    assert [h["symbol"] for h in out["hits"]] == ["sh600001"]
    assert "3.0 倍" in out["hits"][0]["note"]


def test_params_checked():
    with pytest.raises(AssertionError):
        Plugin(ROOT).screener("new-high", {"N": 2}, market=SampleMarket({}))


def test_no_panel_yet():
    with pytest.raises(ValueError, match="K 线库"):
        Plugin(ROOT).screener("new-high", {}, market=SampleMarket({}))
