"""上架前的自动检查（需求文档 5.3）：试运行（一批样本股票，看耗时、报错、有没有算出值）和逐根截断对比（防未来函数）。

截断对比：把最近的 K 线砍掉 cut 根再算一遍，没砍掉的那些根，结果必须和用全部 K 线算的逐位相同
（只看当时及以前的公式，后来的 K 线不会改变过去的值）。引擎本身不收会改写过去的函数，这里是每份上架内容的实测。
"""
from __future__ import annotations

import time

import numpy as np

from .engine import Program
from .parser import FormulaError

CUTS = (1, 5, 20, 120)


def _same(a, b) -> bool:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    return a.shape == b.shape and bool(np.all((a == b) | (np.isnan(a) & np.isnan(b))))


def _cut(frame: dict, k: int) -> dict:
    return {key: (v[:-k] if isinstance(v, np.ndarray) and v.ndim >= 1 else v) for key, v in frame.items()}


def trial(prog: Program, frame: dict, values: dict | None = None, cuts=CUTS, timeout: float = 30.0) -> dict:
    """frame：[根数, 股票] 右对齐的矩阵（formula.frames.Frames.take 的结果，含 date 等）。
    返回 {ok, seconds, stocks, bars, outputs:[{name, valued}], errors:[…], truncation:{cuts, mismatch:[…]}}。"""
    n_bars, n = frame["close"].shape
    out = {"ok": True, "stocks": int(n), "bars": int(n_bars), "errors": [], "outputs": [],
           "truncation": {"cuts": [], "mismatch": []}}
    t0 = time.monotonic()
    try:
        full = prog.run(frame, values or {}, timeout=timeout)
    except FormulaError as e:
        out.update(ok=False, seconds=round(time.monotonic() - t0, 2))
        out["errors"].append("试运行出错：" + e.message)
        return out
    out["seconds"] = round(time.monotonic() - t0, 2)
    for o in full.outputs:
        v = np.asarray(o.values, dtype=np.float64)
        out["outputs"].append({"name": o.name or "", "valued": int(np.isfinite(v).any(axis=0).sum()) if v.ndim == 2 else int(np.isfinite(v).any())})
    for k in cuts:
        if k >= n_bars - 1:
            continue
        try:
            part = prog.run(_cut(frame, k), values or {}, timeout=timeout)
        except FormulaError as e:
            out["ok"] = False
            out["errors"].append(f"砍掉最近 {k} 根后出错：{e.message}")
            continue
        out["truncation"]["cuts"].append(k)
        for i, (a, b) in enumerate(zip(full.outputs, part.outputs)):
            if not _same(np.asarray(a.values)[:-k], b.values):
                out["truncation"]["mismatch"].append({"cut": k, "what": f"第 {i + 1} 条输出{('（' + a.name + '）') if a.name else ''}"})
        for i, (a, b) in enumerate(zip(full.drawings, part.drawings)):
            ok = _same(np.asarray(a.cond)[:-k], b.cond)
            for x, y in zip(a.args, b.args):
                if isinstance(x, np.ndarray) and x.ndim >= 1 and x.shape[0] == n_bars:
                    ok = ok and _same(x[:-k], y)
            if not ok:
                out["truncation"]["mismatch"].append({"cut": k, "what": f"第 {i + 1} 个绘图"})
    if out["truncation"]["mismatch"]:
        out["ok"] = False
        out["errors"].append("截断对比不一致：后来的 K 线改变了过去的结果（" + "、".join(
            sorted({m["what"] for m in out["truncation"]["mismatch"]})) + "）")
    return out
