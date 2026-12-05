"""历史 ST 推断（需求文档 14）：没有现成的历史名单，按「±5% 涨跌停」的交易痕迹推断。

规则时段（用数据核实过，见 docs/m1/数据整理报告.md）：
- 沪深主板：ST 涨跌幅 ±5%，到 2026-07-03 为止；2026-07-06 起改为 ±10%（数据上「正好封在 ±5%」
  的主板股票从每天几十家骤降到个位数）。
- 创业板：到 2020-08-21 为止 ±5%；2020-08-24 注册制改革后 ST 也是 ±20%。
- 科创板、北交所：ST 与普通股票涨跌幅相同，无法从价格推断。

推断方法（只用当天及以前的价格，但一个时段的结论要看完整个时段，所以只用于历史回测的股票范围筛选，
不用于实时判断；实时用每天保存的真实 ST 名单）：
1. 在 ±5% 规则时段内，以「除权参考价」算出 ±5% 的涨跌停价；
2. 某天最高价超过 +5% 价，或最低价低于 −5% 价 → 这天肯定不是 ST（「越界日」）；
3. 两个越界日之间的连续交易日为一个时段；时段内出现至少 MIN_SEALS 次「收盘封在 ±5% 且收盘即最高/最低」
   → 整个时段标为 ST；
4. 上市首日（无涨跌幅限制）不参与判断。

结果矩阵 st_infer.npy（uint8）：0 推断为非 ST、1 推断为 ST、2 无法推断（规则时段外、科创板、北交所、无数据）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .store import DailyPanel

MAIN_END = 20260703          # 主板 ±5% 最后一天（含）
GEM_END = 20200821           # 创业板 ±5% 最后一天（含）
MIN_SEALS = 2                # 一个时段至少几次封在 ±5% 才算 ST（用 2026-07 之后的数据校准，见报告）
ST_VERSION = 1
NOT_ST, ST, UNKNOWN = 0, 1, 2


def regime_end(symbol: str) -> int | None:
    """该股票所在板块 ST ±5% 规则的最后一天；None 表示无法推断。"""
    if symbol.startswith(("sh60", "sz00")):
        return MAIN_END
    if symbol.startswith("sz30"):
        return GEM_END
    return None


def _round2(x: np.ndarray) -> np.ndarray:
    return np.floor(x * 100 + 0.5 + 1e-7) / 100


@dataclass
class StReport:
    stocks_inferable: int
    stock_days_st: int
    segments_st: int
    seconds: float


def infer_columns(dates, symbols, close, high, low, ex_ref, *, min_seals=MIN_SEALS, end_override=None):
    """返回 (st 矩阵 uint8, 被标为 ST 的时段数)。end_override 用于校准（把规则时段假装延长）。"""
    n_d, n_s = close.shape
    out = np.full((n_d, n_s), UNKNOWN, dtype=np.uint8)
    segs = 0
    for j, sym in enumerate(symbols):
        end = end_override if end_override is not None else regime_end(sym)
        if end is None:
            continue
        c = close[:, j].astype(np.float64)
        rows = np.nonzero(~np.isnan(c) & (dates <= end))[0]
        if rows.size < 2:
            continue
        rows = rows[1:] if rows[0] == np.nonzero(~np.isnan(c))[0][0] else rows   # 去掉上市首日
        ref = ex_ref[rows, j].astype(np.float64)
        ok = ~np.isnan(ref)
        rows, ref = rows[ok], ref[ok]
        if rows.size == 0:
            continue
        hi, lo, cl = high[rows, j].astype(np.float64), low[rows, j].astype(np.float64), c[rows]
        up, dn = _round2(ref * 1.05), _round2(ref * 0.95)
        beyond = (hi > up + 1e-6) | (lo < dn - 1e-6)
        seal = ((np.abs(cl - up) < 1e-6) & (np.abs(hi - cl) < 1e-6)) | ((np.abs(cl - dn) < 1e-6) & (np.abs(lo - cl) < 1e-6))
        res = np.full(rows.size, NOT_ST, dtype=np.uint8)
        seg_id = np.cumsum(beyond)                  # 越界日本身属于新时段的开头，但它肯定不是 ST
        for sid in np.unique(seg_id[seal]):
            m = (seg_id == sid) & ~beyond
            if seal[m].sum() >= min_seals:
                res[m] = ST
                segs += 1
        out[rows, j] = res
    return out, segs


def build_st_layer(panel_dir: str | Path) -> StReport:
    import time
    t0 = time.perf_counter()
    p = DailyPanel(panel_dir)
    st, segs = infer_columns(p.dates.astype(np.int64), p.symbols, np.asarray(p.field("close")),
                             np.asarray(p.field("high")), np.asarray(p.field("low")), np.asarray(p.field("ex_ref")))
    d = Path(panel_dir)
    np.save(d / ".st_infer.tmp.npy", st)
    (d / ".st_infer.tmp.npy").replace(d / "st_infer.npy")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta["st_infer"] = {"version": ST_VERSION, "main_end": MAIN_END, "gem_end": GEM_END, "min_seals": MIN_SEALS,
                        "codes": {"0": "推断非 ST", "1": "推断 ST", "2": "无法推断"}}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    inferable = sum(regime_end(s) is not None for s in p.symbols)
    return StReport(inferable, int((st == ST).sum()), segs, time.perf_counter() - t0)
