"""来源：平台 atlas_platform/compute/formula_task.py（提交 c8adc66）；改了一处：全市场矩阵放在数据目录下（WorkerContext.frames_dir），
换版本时删掉旧版本的矩阵（全市场一份约 300 MB）。O3 时收回 atlas-core，两边共用一份。

计算进程里执行用户公式（需求文档 5.2、7.5：平台引擎解释执行，限时、限长度）：run 算一只（K 线页、编辑器预览），screen 选股（全市场）。

K 线由调用方给（K 线页把图上那一段原样发来，含盘中合成的最后一根），这样公式结果和图上的常规指标用的是同一份数据、按根对齐。
成交量进来是「股」，公式里的 VOL 是「手」。日线上可以用股本、不复权收盘价（按日期从面板库取）和常用指数（按日期对齐面板库里的指数日线）。
"""
from __future__ import annotations

import os
from datetime import datetime

import numpy as np

from atlas_core.clock import BEIJING
from atlas_core.formula import FormulaError, compile_formula

MAX_BARS = 2000
MAX_ITEMS = 3000              # 每个绘图对象最多给前端多少个点（取最近的）
RUN_TIMEOUT = 8.0


def _num(a) -> list:
    a = np.asarray(a, dtype=np.float64)
    return [None if not np.isfinite(v) else round(float(v), 6) for v in a]


def _bars(bars: dict) -> dict:
    t = np.asarray(bars.get("t") or [], dtype=np.int64)
    n = t.size
    if n == 0 or n > MAX_BARS:
        raise FormulaError(f"K 线根数要在 1～{MAX_BARS} 之间")
    out = {}
    for k in ("open", "high", "low", "close", "volume", "amount"):
        v = bars.get(k)
        if not isinstance(v, list) or len(v) != n:
            raise FormulaError(f"K 线的 {k} 和时间根数对不上")
        out[k] = np.array([np.nan if x is None else float(x) for x in v], dtype=np.float64)
    out["vol"] = out.pop("volume") / 100.0
    out["date"] = np.array([int(datetime.fromtimestamp(int(x), BEIJING).strftime("%Y%m%d")) for x in t], dtype=np.float64)
    return out


_refs: dict = {}


def _ref_bars(ctx, sym: str):
    """指数日线（面板库，按面板版本缓存）→ (日期数组 float, {字段: 数组})。"""
    from atlas_core.bars.corp import panel_bars
    p = ctx.panel()
    key = (p.version or str(p.dir), sym)
    if key not in _refs:
        if len(_refs) > 32:
            _refs.clear()
        b = panel_bars(p, sym)
        d = np.array([int(datetime.fromtimestamp(int(x), BEIJING).strftime("%Y%m%d")) for x in b.t], dtype=np.float64)
        _refs[key] = (d, {"open": np.asarray(b.open, dtype=np.float64), "high": np.asarray(b.high, dtype=np.float64),
                          "low": np.asarray(b.low, dtype=np.float64), "close": np.asarray(b.close, dtype=np.float64),
                          "vol": np.asarray(b.volume, dtype=np.float64) / 100.0, "amount": np.asarray(b.amount, dtype=np.float64)})
    return _refs[key]


def _align(d: np.ndarray, src: np.ndarray, dates: np.ndarray) -> np.ndarray:
    """按日期对齐（dates 任意形状，无效或对不上的记无效值）。"""
    if d.size == 0:
        return np.full(dates.shape, np.nan)
    pos = np.clip(np.searchsorted(d, np.nan_to_num(dates, nan=-1)), 0, d.size - 1)
    return np.where(~np.isnan(dates) & (d[pos] == dates), src[pos], np.nan)


def _refs_for(ctx, needs, dates: np.ndarray) -> dict:
    out = {}
    for key in needs:
        if not key.startswith("ref:"):
            continue
        _, sym, fld = key.split(":")
        d, cols = _ref_bars(ctx, sym)
        out[key] = _align(d, cols[fld], dates)
    return out


def _extras_for(ctx, symbol: str, dates: np.ndarray, needs) -> dict:
    """一只股票的股本、不复权收盘价（按日期从面板库取：股本按当天生效的值）。"""
    want = [k for k in ("capital", "totalcapital", "rawclose") if k in needs]
    if not want:
        return {}
    p = ctx.panel()
    j = p.col_of.get(str(symbol or "").lower())
    if j is None:
        raise FormulaError("这只没有股本和不复权价的数据（指数、基金不能用 CAPITAL、RAWCLOSE）")
    pd = p.dates.astype(np.float64)
    out = {}
    for k in want:
        src = {"capital": "shares_float", "totalcapital": "shares_total", "rawclose": "close"}[k]
        a = np.asarray(p.field(src)[:, j], dtype=np.float64)
        a = np.round(a, 2) if k == "rawclose" else a * 100.0            # 万股 → 手
        out[k] = _align(pd, a, dates)
    return out


def _daily_only(prog, period: str) -> None:
    if prog.needs and period != "1d":
        raise FormulaError("股本、不复权价、指数数据（CAPITAL、RAWCLOSE、INDEXC、\"SH000300$CLOSE\" 这类）只能在日线上用")


SCREEN_CHUNK = 1000           # 全市场分块算（控制内存）
SCREEN_TIMEOUT = 50.0
MAX_HITS = 3000
_frames: dict = {}


def frames(ctx):
    """当前面板版本的全市场矩阵（每个计算进程打开一次，面板换版本后换新的）。"""
    from atlas_core.formula.frames import Frames
    p = ctx.panel()
    key = p.version or str(p.dir)
    if _frames.get("key") != key:
        root = ctx.frames_dir
        only = os.environ.get("ATLAS_FRAMES_SYMBOLS")          # 只给测试用：只建这几只（逗号隔开）
        _frames.update(key=key, v=Frames(root, p, symbols=only.split(",") if only else None))
        prune_frames(root, _frames["v"].dir.name)
    return _frames["v"]


def prune_frames(root, keep: str) -> None:
    """开源版：只留当前面板版本的矩阵（别的计算进程正打开着的删不掉，下次再删）。"""
    import shutil
    from pathlib import Path
    for d in Path(root).iterdir() if Path(root).is_dir() else []:
        if d.is_dir() and d.name != keep and not d.is_symlink() and ".building-" not in d.name:
            shutil.rmtree(d, ignore_errors=True)


def screen(ctx, source: str, params: list | None = None, values: dict | None = None, symbols: list | None = None,
           min_bars: int = 0) -> dict:
    """公式选股：每只股票最近 600 根日线（与 K 线页同一段）跑公式，最后一条输出在最后一根成立就选中。
    只选最新交易日有成交的（停牌的不选，单独计数）。返回 {day, total, hits:[{symbol, values, note}], suspended, seconds}。"""
    import time as _t
    t0 = _t.monotonic()
    try:
        prog = compile_formula(source, params)
    except FormulaError as e:
        return {"ok": False, "error": e.to_dict()}
    fr = frames(ctx)
    cols = [fr.col_of[s] for s in (symbols if symbols is not None else fr.symbols) if s in fr.col_of]
    names = [o.name for o in prog.stmts if o.kind in ("output", "expr")]
    hits, suspended, short = [], 0, 0
    for k in range(0, len(cols), SCREEN_CHUNK):
        part = cols[k:k + SCREEN_CHUNK]
        b = fr.take(part)                                   # 已带股本、不复权收盘价
        b.update(_refs_for(ctx, prog.needs, b["date"]))
        try:
            res = prog.run(b, values or {}, timeout=max(1.0, SCREEN_TIMEOUT - (_t.monotonic() - t0)))
        except FormulaError as e:
            return {"ok": False, "error": e.to_dict()}
        if not res.outputs:
            return {"ok": False, "error": {"message": "选股公式要有输出（最后一条输出就是选股条件）", "line": 0, "col": 0}}
        last = res.outputs[-1].values[-1]
        today = b["date"][-1] == fr.last_date
        for j, c in enumerate(part):
            v = last[j]
            if not (np.isfinite(v) and v != 0):
                continue
            if not today[j]:
                suspended += 1
                continue
            if fr.bars[c] < min_bars:
                short += 1
                continue
            vals = {}
            for o, nm in zip(res.outputs, names):
                x = o.values[-1, j]
                if nm:
                    vals[nm] = None if not np.isfinite(x) else round(float(x), 4)
            hits.append({"symbol": fr.symbols[c], "values": vals})
            if len(hits) >= MAX_HITS:
                break
        if len(hits) >= MAX_HITS:
            break
    d = str(fr.last_date)
    return {"ok": True, "day": f"{d[:4]}-{d[4:6]}-{d[6:]}", "total": len(cols), "hits": hits, "suspended": suspended,
            "short": short, "truncated": len(hits) >= MAX_HITS, "seconds": round(_t.monotonic() - t0, 2)}


def run(ctx, source: str, params: list | None = None, values: dict | None = None, bars: dict | None = None,
        period: str = "1d", symbol: str = "") -> dict:
    try:
        prog = compile_formula(source, params)
        b = _bars(bars or {})
        _daily_only(prog, period)
        b.update(_refs_for(ctx, prog.needs, b["date"]))
        b.update(_extras_for(ctx, symbol, b["date"], prog.needs))
        res = prog.run(b, values or {}, timeout=RUN_TIMEOUT)
    except FormulaError as e:
        return {"ok": False, "error": e.to_dict()}
    outputs = [{"name": o.name, "style": o.style, "values": _num(o.values)} for o in res.outputs]
    drawings = []
    for d in res.drawings:
        idx = np.nonzero(d.cond)[0][-MAX_ITEMS:]
        arr = [a if not isinstance(a, np.ndarray) else np.asarray(a, dtype=np.float64) for a in d.args]
        items = []
        for i in idx:
            val = lambda a: (None if not np.isfinite(a[i]) else round(float(a[i]), 6)) if isinstance(a, np.ndarray) else a
            if d.kind == "text":
                items.append({"i": int(i), "p": val(arr[0]), "text": arr[1]})
            elif d.kind == "icon":
                items.append({"i": int(i), "p": val(arr[0]), "icon": arr[1]})
            elif d.kind == "stick":
                items.append({"i": int(i), "p1": val(arr[0]), "p2": val(arr[1])})
            elif d.kind == "number":
                items.append({"i": int(i), "p": val(arr[0]), "v": val(arr[1])})
            else:
                items.append({"i": int(i), "p": val(arr[0])})
        items = [it for it in items if all(v is not None for k, v in it.items() if k in ("p", "p1", "p2"))]
        extra = {"width": arr[2], "empty": arr[3]} if d.kind == "stick" else {}
        drawings.append({"kind": d.kind, "style": d.style, "items": items, **extra})
    return {"ok": True, "outputs": outputs, "drawings": drawings, "seconds": round(res.seconds, 4)}
