"""公式选股用的全市场日线矩阵：每只股票最近 LENGTH 根日线（前复权、和 K 线页同一套口径），右对齐成 [根数, 股票数]。

和 K 线页逐位相同：价格 = round(前复权(round(原始价, 2)), 4)、成交量和成交额 round 到整数（与 K 线接口一样），
成交量换成「手」；所以选股选中的那一根，和在 K 线上打开同一个公式看到的最后一根结果一样。
按面板库版本存一份 .npy（float64，内存映射），每天日线更新后重建（调度任务提前建好；没建的第一次选股时建）。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np

from ..bars.corp import events_for, qfq_affine

LENGTH = 600                                  # 与 K 线页日线默认根数一致
FIELDS = ("open", "high", "low", "close", "vol", "amount", "date", "rawclose", "capital", "totalcapital")
FORMAT = 2                                    # 2：加不复权收盘价、流通股本、总股本（手，按当天生效的值）


def build(panel, length: int = LENGTH, symbols: list | None = None) -> dict:
    """symbols 只给测试用（只建这几只）；正式都是全市场。"""
    syms = list(symbols) if symbols is not None else list(panel.symbols)
    n, L = len(syms), int(length)
    out = {k: np.full((L, n), np.nan) for k in FIELDS}
    bars_n = np.zeros(n, dtype=np.int32)
    for j, s in enumerate(syms):
        pj = panel.col_of.get(s)
        if pj is None:
            continue
        col = lambda f: (panel.by_symbol(f)[pj] if panel.by_symbol(f) is not None else panel.field(f)[:, pj])
        c = np.asarray(col("close"), dtype=np.float64)
        rows = np.nonzero(~np.isnan(c))[0]
        if rows.size == 0:
            continue
        rows = rows[-L:]
        dates = panel.dates[rows].astype(np.int64)
        e = events_for(panel, s)
        dst = slice(L - rows.size, L)
        for f in ("open", "high", "low", "close"):
            v = np.round(np.asarray(col(f)[rows], dtype=np.float64), 2)
            if e is not None and e.size:
                v = np.round(qfq_affine(v, dates, e, int(dates[-1])), 4)
            out[f][dst, j] = v
        out["vol"][dst, j] = np.round(np.asarray(col("volume")[rows], dtype=np.float64), 0) / 100.0
        out["amount"][dst, j] = np.round(np.asarray(col("amount")[rows], dtype=np.float64), 0)
        out["date"][dst, j] = dates
        out["rawclose"][dst, j] = np.round(np.asarray(col("close")[rows], dtype=np.float64), 2)
        for k, src in (("capital", "shares_float"), ("totalcapital", "shares_total")):
            try:
                out[k][dst, j] = np.asarray(panel.field(src)[rows, pj], dtype=np.float64) * 100.0     # 万股 → 手
            except FileNotFoundError:
                pass
        bars_n[j] = rows.size
    return {"symbols": syms, "arrays": out, "bars": bars_n, "last_date": int(panel.dates[-1]), "length": L}


class Frames:
    """打开（没有就建）某个面板版本的矩阵；只读、内存映射，多个计算进程共用一份。"""

    def __init__(self, root: str | os.PathLike, panel, length: int = LENGTH, symbols: list | None = None):
        self.panel = panel
        self.dir = Path(root) / (f"{panel.version or 'base'}-{int(length)}-f{FORMAT}" + ("-part" if symbols is not None else ""))
        meta = self.dir / "meta.json"
        if not meta.exists():
            self._build(length, symbols)
        m = json.loads(meta.read_text(encoding="utf-8"))
        self.symbols: list[str] = m["symbols"]
        self.col_of = {s: i for i, s in enumerate(self.symbols)}
        self.last_date = int(m["last_date"])
        self.length = int(m["length"])
        self.arrays = {k: np.load(self.dir / f"{k}.npy", mmap_mode="r") for k in FIELDS}
        self.bars = np.load(self.dir / "bars.npy")

    def _build(self, length: int, symbols: list | None = None) -> None:
        t0 = time.perf_counter()
        res = build(self.panel, length, symbols)
        tmp = self.dir.with_name(self.dir.name + f".building-{os.getpid()}")
        tmp.mkdir(parents=True, exist_ok=True)
        for k, a in res["arrays"].items():
            np.save(tmp / f"{k}.npy", a)
        np.save(tmp / "bars.npy", res["bars"])
        (tmp / "meta.json").write_text(json.dumps({"format": FORMAT, "symbols": res["symbols"], "last_date": res["last_date"],
                                                   "length": res["length"], "seconds": round(time.perf_counter() - t0, 1)},
                                                  ensure_ascii=False), encoding="utf-8")
        try:
            tmp.rename(self.dir)
        except OSError:                          # 别的进程先建好了：用它的
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def take(self, cols) -> dict:
        """取一组股票（列号）的矩阵（拷贝成普通数组）。"""
        idx = np.asarray(cols, dtype=np.int64)
        return {k: np.asarray(a[:, idx], dtype=np.float64) for k, a in self.arrays.items()}


def prune(root: str | os.PathLike, keep: int = 2) -> list[str]:
    """只留最近 keep 个版本的矩阵；Windows 上正被映射的删不掉就下次再删。"""
    import shutil
    root = Path(root)
    if not root.exists():
        return []
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and ".building" not in d.name), key=lambda d: d.stat().st_mtime)
    gone = []
    for d in dirs[:-keep] if keep else dirs:
        try:
            shutil.rmtree(d)
            gone.append(d.name)
        except OSError:
            pass
    return gone
