"""插件测试工具（需求文档 7.3、7.6）：加载、金样逐字节对比、逐根截断对比、增量一致性。

审核和每次发布都跑这几项；开发者本地用 `python -m atlas_core.plugin check <插件目录>`。
"""
from __future__ import annotations

import importlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np

from ..clock import BEIJING
from .contract import Bars, ComputeFn, Context, canonical_bytes
from .manifest import Manifest, load_manifest


# --------------------------------------------------------------------------- #
# 加载
# --------------------------------------------------------------------------- #
def resolve_entry(root: Path, entry: str) -> Callable:
    mod_name, func = entry.split(":")
    r = str(root.resolve())
    if r not in sys.path:
        sys.path.insert(0, r)
    return getattr(importlib.import_module(mod_name), func)


@dataclass
class LoadedPlugin:
    manifest: Manifest
    compute: ComputeFn | None

    def ctx(self, symbol: str, period: str, now: datetime, params=None, series=None, state=None, refs=None,
            uses=None, calendar=None, products=None) -> Context:
        return Context(now=now, symbol=symbol, period=period, plugin_id=self.manifest.id,
                       plugin_version=self.manifest.version, params=params or {}, series=series or {}, state=state,
                       refs=refs or {}, uses=uses or {}, calendar=calendar, products=products or {})

    @property
    def refs(self) -> list[tuple[str, str]]:
        """清单 engine.refs 声明的参照行情（代码、周期）。"""
        return [(r["symbol"], r["period"]) for r in self.engine_spec.get("refs") or []]

    @property
    def engine_spec(self) -> dict:
        spec = self.manifest.provides("engine")
        return spec if isinstance(spec, dict) else {}

    @property
    def inputs(self) -> list[str]:
        """计算时要的全部周期（engine.inputs；没写就是空）。"""
        return list(self.engine_spec.get("inputs") or [])

    @property
    def stateful(self) -> bool:
        return self.engine_spec.get("state") == "symbol"


def load_plugin(root: str | Path, kind: str = "engine") -> LoadedPlugin:
    root = Path(root)
    m = load_manifest(root)
    spec = m.provides(kind)
    fn = resolve_entry(root, spec["entry"]) if isinstance(spec, dict) and "entry" in spec else None
    return LoadedPlugin(m, fn)


# --------------------------------------------------------------------------- #
# K 线的 JSON 表示（金样输入）
# --------------------------------------------------------------------------- #
def bars_to_json(b: Bars) -> dict:
    return {"symbol": b.symbol, "period": b.period, "t": [int(x) for x in b.t],
            **{f: [float(x) for x in getattr(b, f)] for f in ("open", "high", "low", "close", "volume", "amount")}}


def bars_from_json(d: dict) -> Bars:
    return Bars(d["symbol"], d["period"], np.asarray(d["t"], dtype=np.int64),
                *(np.asarray(d[f], dtype=np.float64) for f in ("open", "high", "low", "close", "volume", "amount")))


# --------------------------------------------------------------------------- #
# 金样
# --------------------------------------------------------------------------- #
@dataclass
class GoldenResult:
    case: str
    ok: bool
    size: int
    detail: str = ""


def first_diff(a: bytes, b: bytes, ctx: int = 60) -> str:
    n = min(len(a), len(b))
    i = next((k for k in range(n) if a[k] != b[k]), n)
    if i == n and len(a) == len(b):
        return ""
    lo = max(0, i - ctx)
    return (f"第 {i} 字节起不同（期望 {len(a)} 字节，实际 {len(b)} 字节）\n"
            f"  期望: …{a[lo:i + ctx].decode('utf-8', 'replace')}…\n"
            f"  实际: …{b[lo:i + ctx].decode('utf-8', 'replace')}…")


def run_golden(plugin: LoadedPlugin, golden_dir: Path) -> list[GoldenResult]:
    """golden_dir 下每个 <case>.input.json 对应 <case>.expected.json（规范序列化的字节）。

    多周期输入的插件（engine.inputs）：<case>.input.json 里是 series（{周期: K 线}），每个周期一个
    <case>-<周期>.expected.json；同一个 case 的各周期共用一个跨轮缓存（engine.state: symbol 时），
    所以「用缓存算」和「期望值（从头算）」逐字节对上，也就验证了缓存不改变结果。
    """
    out = []
    for inp in sorted(golden_dir.glob("*.input.json")):
        case = inp.name[: -len(".input.json")]
        d = json.loads(inp.read_text(encoding="utf-8"))
        if "series" in d:
            out.extend(_golden_multi(plugin, golden_dir, case, d))
            continue
        bars = bars_from_json(d["bars"])
        ctx = plugin.ctx(bars.symbol, bars.period, datetime.fromisoformat(d["now"]), d.get("params"))
        got = canonical_bytes(plugin.compute(bars, ctx))
        exp = (golden_dir / f"{case}.expected.json").read_bytes()
        out.append(GoldenResult(case, got == exp, len(got), first_diff(exp, got)))
    return out


def golden_refs(golden_dir: Path, d: dict | None = None) -> dict:
    """金样的参照行情：<case>.input.json 里的 refs，没有就用目录里共用的 refs.json（{代码: {周期: K 线}}）。"""
    raw = (d or {}).get("refs")
    if raw is None and (golden_dir / "refs.json").is_file():
        raw = json.loads((golden_dir / "refs.json").read_text(encoding="utf-8"))
    return {s: {p: bars_from_json(b) for p, b in per.items()} for s, per in (raw or {}).items()}


def _golden_multi(plugin: LoadedPlugin, golden_dir: Path, case: str, d: dict) -> list[GoldenResult]:
    series = {p: bars_from_json(b) for p, b in d["series"].items()}
    refs = golden_refs(golden_dir, d) if plugin.refs else {}
    now = datetime.fromisoformat(d["now"])
    state: dict | None = {} if plugin.stateful else None
    out = []
    for p in plugin.engine_spec.get("periods") or []:
        f = golden_dir / f"{case}-{p}.expected.json"
        if not f.is_file() or p not in series:
            continue
        ctx = plugin.ctx(d.get("symbol") or series[p].symbol, p, now, d.get("params"), series=series, state=state,
                         refs=refs)
        got = canonical_bytes(plugin.compute(series[p], ctx))
        exp = f.read_bytes()
        out.append(GoldenResult(f"{case}-{p}", got == exp, len(got), first_diff(exp, got)))
    return out


# --------------------------------------------------------------------------- #
# 逐根截断对比（不得使用未来数据）
# --------------------------------------------------------------------------- #
@dataclass
class CausalityReport:
    cuts: int
    violations: list[tuple[int, str]]

    @property
    def ok(self) -> bool:
        return not self.violations


def known_items(facts: Any, as_of: str) -> dict[str, list]:
    """facts 中带 known_at 的条目，取 known_at <= as_of 的（ISO 字符串可直接比较，同为北京时间）。"""
    out: dict[str, list] = {}
    for key, items in (facts or {}).items():
        if isinstance(items, list) and items and isinstance(items[0], dict) and "known_at" in items[0]:
            out[key] = [it for it in items if it.get("known_at") is not None and it["known_at"] <= as_of]
    return out


def check_no_future(compute: ComputeFn, bars: Bars, ctx_for: Callable[[Bars], Context],
                    cuts: Iterable[int]) -> CausalityReport:
    """在 cut 处截断重算：截断时已经「确认」（known_at <= 截断时刻）的事实，必须和用全量数据算出的一样。

    否则说明插件当时给出的结论被后来的 K 线改写了（用了未来数据或确认后又漂移）。
    """
    full = json.loads(canonical_bytes(compute(bars, ctx_for(bars))))
    viol = []
    cuts = list(cuts)
    for k in cuts:
        part = bars.head(k)
        as_of = datetime.fromtimestamp(int(part.t[-1]), BEIJING).isoformat()
        got = json.loads(canonical_bytes(compute(part, ctx_for(part))))
        a, b = known_items(full, as_of), known_items(got, as_of)
        for key in a:
            if a[key] != b.get(key, []):
                na, nb = len(a[key]), len(b.get(key, []))
                viol.append((k, f"{key}: 全量 {na} 条 vs 截断 {nb} 条，截至 {as_of[:16]}"))
    return CausalityReport(len(cuts), viol)


# --------------------------------------------------------------------------- #
# 增量一致性
# --------------------------------------------------------------------------- #
def check_incremental(impl: Any, compute: ComputeFn, bars: Bars, ctx_for: Callable[[Bars], Context],
                      warmup: int, step: int = 1, verify_every: int = 1) -> tuple[bool, str]:
    """先用前 warmup 根 init_state，再每次喂 step 根 update；每 verify_every 次与整段重算逐字节对比。"""
    state = impl.init_state(bars.head(warmup), ctx_for(bars.head(warmup)))
    i, n_upd = warmup, 0
    while i < len(bars):
        j = min(i + step, len(bars))
        state, facts = impl.update(state, bars.head(j).tail_from(i), ctx_for(bars.head(j)))
        n_upd += 1
        if n_upd % verify_every == 0 or j == len(bars):
            exp = canonical_bytes(compute(bars.head(j), ctx_for(bars.head(j))))
            got = canonical_bytes(facts)
            if exp != got:
                return False, f"第 {j} 根：{first_diff(exp, got)}"
        i = j
    return True, f"{n_upd} 次增量更新全部与整段重算一致"
