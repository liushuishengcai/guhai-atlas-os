"""本地建库（方案第 9 节，由平台 tools/build_store.py 改来，去掉了只有平台才有的 TDXAPI 补数据、板块快照）。

从通达信本地目录建全市场日线面板库，版本化发布（CURRENT 指针 + 版本目录，不原地覆盖正在用的版本）：
  1. vipdoc 日线 → 原始价格面板（不复权）；
  2. gbbq 除权事件 → 除权、股本层；疑似漏记的除权中性化；
  3. 历史 ST 推断层；近似指数成分（市值排名）；
  4. 常驻指数日线、指数全历史、板块指数日线（vipdoc 里的 880/881，最近约三年）；
  5. 完整性检查 → quality.json；交易日历 → calendar.json；
  6. 发布并清理旧版本。
只读通达信文件。全市场一次约几分钟，调度在收盘后跑，用户也可以在设置里手动点。
选了插件数据源（O2 第 3 批）时，同样的步骤按数据源的本机缓存建（build_from + sources.plugin.CacheReader），没有除权：不复权。
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

from atlas_core.bars.corp import build_corp_layers, merge_events, neutralize_missing_events
from atlas_core.bars.gbbq import read_gbbq, symbols_of
from atlas_core.bars.quality import check_panel, classify_jumps
from atlas_core.bars.st import build_st_layer
from atlas_core.bars.store import DailyPanel, build_daily_panel, new_version_dir, prune, publish
from atlas_core.bars.universe import build_cap_rank
from atlas_core.bars.vipdoc import VipdocReader
from atlas_core.calendar import TradingCalendar
from atlas_core.errors import NotFound

from .tdx import INDEX_NAMES, TdxLocal

FIELDS = ("open", "high", "low", "close", "volume", "amount")
BOARD_DAYS = 750


def _align(dates: np.ndarray, b) -> tuple[np.ndarray, np.ndarray]:
    idx = np.searchsorted(dates, b.date)
    ok = (idx < dates.size) & (dates[np.minimum(idx, dates.size - 1)] == b.date)
    return idx[ok], ok


def build_index(rd: VipdocReader, out: Path) -> int:
    """常驻指数日线（和面板同一交易日历）+ 全部历史。成交量原样存 vipdoc 的「手」，读取时换算（见 atlas_core.bars.vipdoc）。"""
    p = DailyPanel(out)
    arrs = {f: np.full((p.dates.size, len(INDEX_NAMES)), np.nan, dtype=np.float64) for f in FIELDS}
    hist = {}
    for k, sym in enumerate(INDEX_NAMES):
        try:
            b = rd.daily(sym)
        except NotFound:
            continue
        rows, ok = _align(p.dates, b)
        for f in FIELDS:
            arrs[f][rows, k] = getattr(b, f)[ok]
        hist[f"{sym}_d"] = b.date.astype(np.int64)
        for f in FIELDS:
            hist[f"{sym}_{f}"] = getattr(b, f)
    np.savez(out / "index_daily.npz", symbols=np.array(list(INDEX_NAMES)), names=np.array(list(INDEX_NAMES.values())),
             **arrs)
    np.savez(out / "index_history.npz", symbols=np.array(list(INDEX_NAMES)), **hist)
    return len(INDEX_NAMES)


def build_boards(rd: VipdocReader, out: Path) -> int:
    p = DailyPanel(out)
    dates = p.dates[-BOARD_DAYS:]
    lday = Path(rd.root) / "sh" / "lday"
    codes, cols = [], []
    for f in sorted(lday.glob("sh88[01]*.day")):
        try:
            b = rd.daily(f.stem)
        except (OSError, ValueError, KeyError, NotFound):
            continue
        if not len(b.date):
            continue
        rows, ok = _align(dates, b)
        if not ok.any():
            continue
        codes.append(f.stem)
        cols.append((rows, {k: getattr(b, k)[ok] for k in FIELDS}))
    arrs = {f: np.full((dates.size, len(codes)), np.nan, dtype=np.float64) for f in FIELDS}
    for k, (rows, vals) in enumerate(cols):
        for f in arrs:
            arrs[f][rows, k] = vals[f]
    np.savez(out / "board_daily.npz", symbols=np.array(codes), dates=dates.astype(np.int64), **arrs)
    return len(codes)


def build_calendar(rd: VipdocReader, out: Path) -> dict:
    """交易日历：过去的交易日以上证指数日线为准；以后的不知道（known_to = 最后一根），不猜。"""
    d = rd.daily("sh000001").date
    cal = TradingCalendar.from_days([int(x) for x in d])
    cal.save(out / "calendar.json")
    return {"known_from": cal.known_from.isoformat(), "known_to": cal.known_to.isoformat(), "days": len(cal.open_days)}


def build_panel(tdx_root: str | Path, panel_root: str | Path, start: int = 20050101, keep: int = 2,
                progress=None) -> dict:
    """从通达信本地目录建库（vipdoc 日线 + gbbq 除权）。"""
    tdx = TdxLocal(tdx_root)
    if not tdx.check()["vipdoc"]:
        raise NotFound(f"这个目录里没有通达信日线（vipdoc/sh/lday）：{tdx.root}", "tdx-local", path=str(tdx.root))
    gbbq = tdx.hq_cache / "gbbq"
    return build_from(VipdocReader(tdx.vipdoc), panel_root, start, keep, progress, gbbq=gbbq if gbbq.exists() else None)


def build_from(rd, panel_root: str | Path, start: int = 20050101, keep: int = 2, progress=None, gbbq: Path | None = None,
               source: str = "tdx") -> dict:
    """按读取器建库（接口同 VipdocReader：root、daily、a_share_symbols）。插件数据源（3b）用本机缓存的读取器，没有 gbbq：不复权。"""
    say = progress or (lambda *_: None)
    root = Path(panel_root)
    root.mkdir(parents=True, exist_ok=True)
    out = new_version_dir(root, int(rd.daily("sh000001").date[-1]))
    t0 = time.perf_counter()
    steps: dict = {"source": source}
    say("panel", "读日线、建价格面板")
    steps["panel"] = asdict(build_daily_panel(rd.root, out, start, reader=rd))
    if gbbq is not None:
        say("corp", "除权除息")
        local = read_gbbq(gbbq)
        events, src = merge_events(local, None)
    else:
        local = events = src = None
    if events is not None:
        np.save(out / "corp_events.npy", events)
        np.save(out / "corp_events_source.npy", src)
        steps["events"] = {"gbbq": int(local.size)}
        steps["corp"] = asdict(build_corp_layers(out, events))
        say("st", "历史 ST")
        steps["st"] = asdict(build_st_layer(out))
        steps["neutralized"] = neutralize_missing_events(out, classify_jumps(DailyPanel(out))["suspect"])
        steps["st"] = asdict(build_st_layer(out))
        steps["cap_rank"] = build_cap_rank(out)
    else:
        steps["events"] = {"gbbq": 0, "note": "没有除权数据（gbbq）：不做复权，K 线按不复权显示"}
    say("index", "指数、板块")
    steps["index"] = build_index(rd, out)
    steps["boards"] = build_boards(rd, out)
    steps["calendar"] = build_calendar(rd, out)
    if events is not None:
        q = check_panel(DailyPanel(out), events, symbols_of(events))
        quality = {k: v for k, v in q.items() if k != "jumps"}
    else:
        quality = {}
    (out / "quality.json").write_text(json.dumps({"steps": steps, "quality": quality}, ensure_ascii=False, indent=1,
                                                 default=str), encoding="utf-8")
    say("publish", "发布")
    steps["published"] = publish(root, out)
    steps["pruned"] = prune(root, keep=keep)
    steps["seconds"] = round(time.perf_counter() - t0, 1)
    return steps
