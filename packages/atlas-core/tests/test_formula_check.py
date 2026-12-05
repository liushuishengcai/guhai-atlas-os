"""上架前的自动检查：样本试运行 + 逐根截断对比（防未来函数）。"""
import numpy as np

from atlas_core.formula import compile_formula
from atlas_core.formula.check import trial
from atlas_core.formula.engine import Output, Result


def frame(n_bars=300, n=6, seed=1):
    rng = np.random.default_rng(seed)
    c = 10 * np.exp(np.cumsum(rng.normal(0, 0.02, (n_bars, n)), axis=0))
    c[:50, 0] = np.nan                                            # 第 0 只上市晚（右对齐，前面无效）
    f = {"close": c, "open": c * 0.99, "high": c * 1.01, "low": c * 0.98, "vol": np.full_like(c, 1e4), "amount": c * 1e6,
         "date": np.tile(np.arange(20200101, 20200101 + n_bars, dtype=np.float64)[:, None], (1, n))}
    return f


def test_causal_formula_passes():
    prog = compile_formula("M:=MA(C,20);\nDIF:EMA(C,12)-EMA(C,26);\nX:CROSS(C,M);\nDRAWICON(X,L,1);\nRG:HHV(H,10)-LLV(L,10);")
    rep = trial(prog, frame())
    assert rep["ok"], rep["errors"]
    assert rep["truncation"]["cuts"] == [1, 5, 20, 120] and not rep["truncation"]["mismatch"]
    assert rep["stocks"] == 6 and rep["bars"] == 300 and all(o["valued"] == 6 for o in rep["outputs"])


class Leaky:
    """假的程序：每根的值是「最后一根的收盘价」——后来的 K 线会改变过去（未来函数），截断对比必须抓到。"""
    def run(self, bars, values=None, timeout=1.0):
        c = bars["close"]
        return Result([Output("偷看", np.broadcast_to(c[-1], c.shape).copy(), {})], [])


def test_truncation_catches_future_leak():
    rep = trial(Leaky(), frame())
    assert not rep["ok"] and rep["truncation"]["mismatch"]
    assert any("截断对比不一致" in e and "偷看" in e for e in rep["errors"])


def test_runtime_error_reported():
    prog = compile_formula("A:C/0;")                       # 能算（得到无效值），不报错
    assert trial(prog, frame())["ok"]

    class Boom:
        def run(self, *a, **k):
            from atlas_core.formula import FormulaError
            raise FormulaError("计算超时")
    rep = trial(Boom(), frame())
    assert not rep["ok"] and "试运行出错" in rep["errors"][0]
