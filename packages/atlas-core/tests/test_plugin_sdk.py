import math
from datetime import datetime

import numpy as np
import pytest

from atlas_core.clock import BEIJING
from atlas_core.indicators import macd as M
from atlas_core.plugin import Bars, Context, canonical_bytes, validate
from atlas_core.plugin.testing import check_incremental, check_no_future

NOW = datetime(2026, 11, 21, 9, 0, tzinfo=BEIJING)

TRUSTED = {
    "id": "guhai-lab/moer-chan", "name": "摩尔缠论", "version": "1.6.19", "publisher": "guhai-lab",
    "risk_level": "signal", "runtime": "trusted", "scope": "shared",
    "requires": {"core": ">=1.0"}, "permissions": ["read:bars", "read:quotes", "write:results"],
    "provides": {
        "engine": {"entry": "moer_chan.engine:compute", "incremental": False, "periods": ["1w", "1d", "30m", "5m"]},
        "block": [{"id": "moer-buy-point", "entry": "moer_chan.blocks:buy_point"}],
        "analysis": {"plan": "moer_chan.plan:build", "holding": "moer_chan.holding:levels"},
    },
    "navigation": None,
    "pricing": {"per_day": {1: 20, 30: 400}, "per_use": {"unit": "symbol_day", "price": 2, "free_trial": 3}},
    "tests": {"golden": "tests/golden/"},
}
DECL = {
    "id": "u10086/vol-breakout", "name": "放量突破指标", "version": "1.0.2", "publisher": "u10086",
    "risk_level": "tool", "kind": "declarative-indicator", "formula": "formula.tdx",
    "plots": [{"name": "突破", "type": "marker", "shape": "arrowUp", "pane": "main"},
              {"name": "量比", "type": "histogram", "pane": "sub"}],
    "pricing": {"per_use": {"unit": "symbol_day", "price": 1}, "per_day": {7: 5, 30: 15}},
}


def paths(raw):
    return {i.path for i in validate(raw)}


def test_doc_examples_are_valid():
    assert validate(TRUSTED) == [] and validate(DECL) == []


@pytest.mark.parametrize("patch,path", [
    ({"id": "Guhai/X"}, "id"),
    ({"publisher": "other"}, "publisher"),
    ({"version": "1.6"}, "version"),
    ({"risk_level": "high"}, "risk_level"),
    ({"permissions": ["read:bars", "read:everything"]}, "permissions[1]"),
    ({"permissions": ["read:bars", "read:holdings"]}, "scope"),                 # shared 不能读个人数据
    ({"runtime": "engine"}, "provides.engine"),                                # 用户插件不能带代码
    ({"pricing": {"per_use": {"unit": "per_click", "price": 1}}}, "pricing.per_use.unit"),
    ({"pricing": {"per_day": {0: 5}}}, "pricing.per_day.0"),
    ({"pricing": {"free": True, "per_day": {1: 1}}}, "pricing.free"),
    ({"tests": {}}, "tests.golden"),                                           # 受信任插件必须有金样
    ({"requires": {"core": "latest"}}, "requires.core"),
])
def test_trusted_rejections(patch, path):
    assert path in paths({**TRUSTED, **patch})


def test_engine_periods_and_entries():
    p = {**TRUSTED, "provides": {"engine": {"entry": "not an entry", "periods": ["2d"]}}}
    assert {"provides.engine.entry", "provides.engine.periods"} <= paths(p)
    p = {**TRUSTED, "scope": "per_user", "permissions": ["read:bars", "read:holdings"]}
    assert validate(p) == []


def test_engine_inputs_state_history_timeout():
    """多周期输入、跨轮缓存、历史长度、超时（M4 补的 SDK 能力）。"""
    eng = {"entry": "a.b:c", "periods": ["1d"], "inputs": ["1mo", "1w", "1d", "30m", "5m"], "state": "symbol",
           "history": "all", "timeout": 60}
    assert validate({**TRUSTED, "provides": {"engine": eng}}) == []
    for k, v in (("inputs", ["2d"]), ("state", "user"), ("history", 5), ("history", "forever"), ("timeout", 300),
                 ("timeout", True)):
        assert f"provides.engine.{k}" in paths({**TRUSTED, "provides": {"engine": {**eng, k: v}}}), (k, v)
    # 参照行情（例如上证指数日线）
    assert validate({**TRUSTED, "provides": {"engine": {**eng, "refs": [{"symbol": "sh000001", "period": "1d"}]}}}) == []
    for bad in ({"symbol": "000001", "period": "1d"}, {"symbol": "sh000001", "period": "2d"}, "sh000001"):
        assert "provides.engine.refs" in paths({**TRUSTED, "provides": {"engine": {**eng, "refs": [bad]}}}), bad


def test_declarative_rejections():
    assert "plots[0].shape" in paths({**DECL, "plots": [{"name": "a", "type": "marker"}]})
    assert "plots[1].name" in paths({**DECL, "plots": [{"name": "a", "type": "line"}, {"name": "a", "type": "line"}]})
    assert "kind" in paths({**DECL, "provides": {"engine": {"entry": "x:y", "periods": ["1d"]}}})
    assert "formula" in paths({**DECL, "formula": "a.py"})


def _bars(n, seed=1):
    r = np.random.default_rng(seed)
    c = 10 * np.exp(np.cumsum(r.normal(0, 0.02, n)))
    t = np.arange(n, dtype=np.int64) * 300 + 1_700_000_000
    return Bars("sh600000", "5m", t, c, c * 1.01, c * 0.99, c, np.ones(n), np.ones(n))


def test_bars_readonly_and_monotonic():
    b = _bars(10)
    with pytest.raises(ValueError):
        b.close[0] = 1.0
    with pytest.raises(ValueError):
        Bars("x", "1d", np.array([2, 1]), *(np.ones(2) for _ in range(6)))


def test_canonical_bytes_stable_and_strict():
    a = canonical_bytes({"b": 1, "a": [0.1, None, np.float64(2.5)], "t": NOW})
    assert a == canonical_bytes({"t": NOW, "a": [0.1, None, 2.5], "b": 1})
    assert a == '{"a":[0.1,null,2.5],"b":1,"t":"2026-11-21T09:00:00+08:00"}'.encode()
    with pytest.raises(ValueError):
        canonical_bytes({"x": math.nan})          # 缺失必须显式 None，不能 NaN


def test_context_requires_tz():
    with pytest.raises(ValueError):
        Context(now=datetime(2026, 1, 1), symbol="x", period="1d")


def test_macd_incremental_equals_full():
    b = _bars(800)
    ctx = lambda bb: Context(now=NOW, symbol=bb.symbol, period=bb.period)
    for warm in (5, 30, 200):                        # 预热不足种子长度、刚好跨过、充分
        ok, msg = check_incremental(M.Macd, M.compute, b, ctx, warmup=warm, step=7, verify_every=1)
        assert ok, msg


def test_no_future_check_catches_repaint():
    b = _bars(120)
    ctx = lambda bb: Context(now=NOW, symbol=bb.symbol, period=bb.period)

    def honest(bars, c):          # 第 i 根收盘就确定的事实
        return {"ev": [{"i": i, "known_at": datetime.fromtimestamp(int(bars.t[i]), BEIJING).isoformat()}
                       for i in range(len(bars)) if i % 10 == 0]}

    def peeks(bars, c):           # 偷看最后一根：已确认的事实随新数据变化
        return {"ev": [{"i": i, "last": float(bars.close[-1]),
                        "known_at": datetime.fromtimestamp(int(bars.t[i]), BEIJING).isoformat()}
                       for i in range(len(bars)) if i % 10 == 0]}

    assert check_no_future(honest, b, ctx, range(20, 120, 9)).ok
    assert not check_no_future(peeks, b, ctx, range(20, 120, 9)).ok
