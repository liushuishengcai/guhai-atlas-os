"""插件作者写测试用的工具：不起股海星图，直接在测试进程里调插件的入口，ctx 的形状和插件子进程给的一样
（atlas_os/plugins/worker.py 的 plugin_facts / column_value / data_value / screen_value / notify_send / datasource_fetch）。

    from atlas_sdk.testing import Plugin, sample_bars, SampleMarket

    p = Plugin(Path(__file__).parents[1])          # 插件目录：读清单（不合规直接报错）、把目录加到 sys.path
    facts = p.engine(sample_bars(250))             # K 线引擎：结果按规范化 JSON 返回（和图层拿到的一样）
    out = p.screener("new-high", {"N": 20}, market=SampleMarket({"sh600519": sample_bars(60)}))
    rows = p.datasource("csv", "daily", {"symbols": ["sh600519"], "start": 20250101}, settings={"dir": "..."})

和真实运行的区别（如实写在这里，别把测试通过当成全部没问题）：
- 不装审计钩子：联网、写文件这些在测试里不拦，装到股海星图里才拦（只放行清单声明了、用户同意了的域名）；
- 市场数据用 SampleMarket（你给的 K 线），本机没有的数据（板块、估值、财务……）同样抛 ValueError；
- 数据源的返回值按框架的核对规则检查（check=True，要装股海星图开源版的 atlas-os）：不合格的直接抛 AssertionError 写明原因。
"""
from __future__ import annotations

import importlib
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from atlas_core.clock import BEIJING
from atlas_core.plugin import Bars, Context, canonical_bytes
from atlas_core.plugin.manifest import load_manifest

LOCAL_MISSING = "开源版本机没有{}（以后可以由数据源插件提供）"
CLOSE_SECONDS = 15 * 3600                   # 日线的 t：当天 15:00（北京时间）收线


def plain(v: Any) -> Any:
    """规范化成 JSON 能表示的普通结构（和框架一样：不能有 NaN、numpy 类型）。"""
    return json.loads(canonical_bytes(v))


# ---------------------------------------------------------------- 造数据
def trading_days(n: int, start: str | date = "2025-01-02") -> list[date]:
    """从 start 起 n 个工作日（只跳周末，不管节假日：造测试数据够用）。"""
    d = start if isinstance(start, date) else date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def sample_bars(n: int = 250, symbol: str = "sh600519", *, start: str | date = "2025-01-02", base: float = 100.0,
                seed: int = 1, period: str = "1d") -> Bars:
    """确定性的假日线（同样的参数永远得到同样的 K 线，金样测试可以用）。价格到分，量是股、额是元。"""
    rng = np.random.default_rng(seed)
    days = trading_days(n, start)
    t = np.array([int(datetime(d.year, d.month, d.day, tzinfo=BEIJING).timestamp()) + CLOSE_SECONDS for d in days], dtype=np.int64)
    close = np.round(base * np.cumprod(1 + rng.normal(0.0005, 0.018, n)), 2)
    prev = np.concatenate([[base], close[:-1]])
    opn = np.round(prev * (1 + rng.normal(0, 0.006, n)), 2)
    high = np.round(np.maximum(opn, close) * (1 + np.abs(rng.normal(0, 0.008, n))), 2)
    low = np.round(np.minimum(opn, close) * (1 - np.abs(rng.normal(0, 0.008, n))), 2)
    vol = np.round(rng.uniform(5e5, 5e6, n), 0)
    amt = np.round(vol * (high + low) / 2, 2)
    return Bars(symbol, period, t, opn.astype(np.float64), high.astype(np.float64), low.astype(np.float64),
                close.astype(np.float64), vol.astype(np.float64), amt.astype(np.float64))


def bars_from_rows(rows: list[dict], symbol: str = "sh600519", period: str = "1d") -> Bars:
    """[{date: "2025-01-02" 或 20250102, open, high, low, close, volume, amount}] → Bars（日线，t 是当天 15:00）。"""
    def ts(v) -> int:
        s = str(v).replace("-", "")
        d = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        return int(datetime(d.year, d.month, d.day, tzinfo=BEIJING).timestamp()) + CLOSE_SECONDS
    col = lambda k: np.array([float(r.get(k) or 0) for r in rows], dtype=np.float64)  # noqa: E731
    return Bars(symbol, period, np.array([ts(r["date"]) for r in rows], dtype=np.int64),
                col("open"), col("high"), col("low"), col("close"), col("volume"), col("amount"))


def _day_of(t: int) -> int:
    return int(datetime.fromtimestamp(int(t), BEIJING).strftime("%Y%m%d"))


class SampleMarket:
    """ctx.market 的测试版（atlas_core.plugin.job.MarketData 里本机有的那部分）：日线是你给的不复权 K 线。

    daily：{代码: Bars}；names：{代码: 名称}；st：ST 股代码集合；industries：{代码: 行业}。"""

    def __init__(self, daily: dict[str, Bars], names: dict | None = None, st: set | None = None, industries: dict | None = None):
        self.daily = dict(daily)
        self._names = dict(names or {})
        self._st = set(st or ())
        self._ind = dict(industries or {})

    def trading_days(self, start: int = 0) -> list[int]:
        days = sorted({_day_of(t) for b in self.daily.values() for t in b.t})
        return [d for d in days if d >= start]

    def symbols(self) -> list[str]:
        return sorted(s for s in self.daily if not s.startswith(("sh000", "sz399")))

    def raw_daily(self, symbol: str, start: int = 0) -> dict | None:
        b = self.daily.get(symbol)
        if b is None:
            return None
        d = np.array([_day_of(t) for t in b.t], dtype=np.int64)
        keep = d >= start
        if not keep.any():
            return None
        return {"d": d[keep], "o": np.asarray(b.open)[keep], "h": np.asarray(b.high)[keep], "l": np.asarray(b.low)[keep],
                "c": np.asarray(b.close)[keep], "v": np.asarray(b.volume)[keep], "amt": np.asarray(b.amount)[keep]}

    def index_history(self, symbol: str, start: int = 0) -> dict | None:
        return self.raw_daily(symbol, start)

    def dividend_events(self, symbol: str) -> list[tuple]:
        return []

    def share_changes(self, symbol: str) -> list[tuple]:
        return []

    def names(self) -> dict:
        return dict(self._names)

    def industries(self) -> dict:
        return dict(self._ind)

    def st_symbols(self) -> set | None:
        return set(self._st) if self._names else None

    def minute_day(self) -> int | None:
        return None

    def minute(self, symbol: str, period: str = "30m", adjust: str = "qfq", limit: int = 2000) -> dict | None:
        return None

    def _missing(self, what: str):
        raise ValueError(LOCAL_MISSING.format(what))

    def sectors(self, day=None):
        self._missing("板块数据")

    def longhu(self, day=None, exact=False):
        self._missing("龙虎榜")

    def board_daily(self, code, start=0):
        self._missing("板块指数")

    def valuation(self, code, price=None):
        self._missing("估值数据")

    def fundamental(self, code, name="", refresh=False):
        self._missing("基本面数据")

    def risk_check(self, code, name=""):
        self._missing("风险排查数据")

    def research_rows(self, dataset, code="", params=None, max_age=3600):
        self._missing("研究资料")

    def financials(self, code, max_age=43200):
        self._missing("财务三表")

    def news_search(self, keywords, days=14, limit=30):
        self._missing("快讯")

    def overseas_quote(self, market, code):
        self._missing("港美股行情")


class MemoryStorage:
    """ctx.storage 的测试版（插件私有存储，同 atlas_os.plugins.manager.PluginStorage：get / put / delete / keys / usage）。"""

    MAX_VALUE = 1024 * 1024

    def __init__(self, init: dict | None = None):
        self.data = dict(init or {})

    def get(self, key: str, default=None):
        return json.loads(json.dumps(self.data[key])) if key in self.data else default

    def put(self, key: str, value) -> None:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(raw.encode("utf-8")) > self.MAX_VALUE:
            raise ValueError(f"单个值最多 {self.MAX_VALUE // 1024} KB")
        self.data[key] = json.loads(raw)

    def delete(self, key: str) -> bool:
        return self.data.pop(key, None) is not None

    def keys(self, prefix: str = "") -> list[dict]:
        return [{"key": k, "size": len(json.dumps(self.data[k], ensure_ascii=False).encode("utf-8")), "updated_at": None}
                for k in sorted(self.data) if k.startswith(prefix)]

    def usage(self) -> dict:
        return {"keys": len(self.data), "bytes": sum(x["size"] for x in self.keys())}


# ---------------------------------------------------------------- 调插件
def _items(spec) -> list[dict]:
    return [x for x in (spec if isinstance(spec, list) else [spec] if spec else []) if isinstance(x, dict)]


class Plugin:
    """一个插件目录。清单按本机模式校验，不合规直接抛 AssertionError 列出问题。"""

    def __init__(self, root: str | Path, *, now: datetime | None = None):
        self.root = Path(root).resolve()
        m = load_manifest(self.root, strict=False, local=True)
        if not m.ok:
            raise AssertionError("插件清单不合规：" + "；".join(str(i) for i in m.issues))
        self.manifest = m
        self.raw = m.raw
        self.id, self.version = m.id, m.version
        self.now = now or datetime.now(BEIJING)
        if str(self.root) not in sys.path:
            sys.path.append(str(self.root))

    def provides(self, kind: str) -> list[dict]:
        return _items((self.raw.get("provides") or {}).get(kind))

    def _one(self, kind: str, item_id: str | None) -> dict:
        items = self.provides(kind)
        if item_id is None and len(items) == 1:
            return items[0]
        for it in items:
            if it.get("id") == item_id:
                return it
        raise AssertionError(f"清单里没有 {kind} {item_id}")

    def entry(self, entry: str):
        """「模块:函数」→ 函数。同名的包已经从别的目录导入过（一个测试进程里测几个插件）时，先丢掉再从这个插件目录导入。"""
        mod, _, fn = entry.partition(":")
        top = mod.split(".")[0]
        m = sys.modules.get(top)
        where = (getattr(m, "__file__", None) or next(iter(getattr(m, "__path__", None) or []), "")) if m is not None else ""
        if m is not None and not str(Path(where).resolve()).startswith(str(self.root)):
            for k in [k for k in sys.modules if k == top or k.startswith(top + ".")]:
                del sys.modules[k]
        sys.path.insert(0, str(self.root))
        try:
            module = importlib.import_module(mod)
        finally:
            sys.path.remove(str(self.root))
        f = getattr(module, fn, None)
        if not callable(f):
            raise AssertionError(f"{entry} 不是函数")
        return f

    # ---- K 线引擎（图层、被依赖插件的对外结果）
    def engine(self, bars: Bars, *, symbol: str | None = None, period: str | None = None, params: dict | None = None,
               series: dict | None = None, refs: dict | None = None, uses: dict | None = None, calendar=None) -> Any:
        spec = (self.raw.get("provides") or {}).get("engine") or {}
        period = period or bars.period
        if period not in (spec.get("periods") or []):
            raise AssertionError(f"清单 engine.periods 里没有 {period}")
        c = Context(now=self.now, symbol=symbol or bars.symbol, period=period, plugin_id=self.id, plugin_version=self.version,
                    params=dict(params or {}), series=dict(series or ({period: bars} if spec.get("inputs") else {})),
                    refs=dict(refs or {}), uses=dict(uses or {}), calendar=calendar)
        return plain(self.entry(spec["entry"])(bars, c))

    # ---- 持仓表、观察池的列
    def column(self, column_id: str, symbol: str, *, series: dict | None = None, params: dict | None = None,
               meta: dict | None = None, uses: dict | None = None, refs: dict | None = None, extras: dict | None = None) -> Any:
        col = self._one("column", column_id)
        c = Context(now=self.now, symbol=symbol, period="1d", plugin_id=self.id, plugin_version=self.version,
                    params=dict(params or {}), series=dict(series or {}), uses=dict(uses or {}), refs=dict(refs or {}),
                    meta=dict(meta or {}) if col.get("meta") else {}, extras=dict(extras or {}))
        return plain(self.entry(col["entry"])(c))

    # ---- 数据函数（页面、卡片用）
    def data(self, data_id: str, params: dict | None = None, *, market: SampleMarket | None = None,
             storage: MemoryStorage | None = None, use=None, calendar=None) -> dict:
        spec = self._one("data", data_id)
        given = dict(params or {})
        vals = {}
        for p in spec.get("params") or []:
            v = given.get(p["name"], p.get("default"))
            if p.get("type") == "int" and v is not None:
                v = int(v)
                if ("min" in p and v < p["min"]) or ("max" in p and v > p["max"]):
                    raise AssertionError(f"参数 {p['name']} 超出清单写的范围")
            vals[p["name"]] = v
        if spec.get("market") and market is None:
            raise AssertionError("清单写了 market: true：测试里要给 market=SampleMarket(...)")
        feeds = {name: None for name in (spec.get("feeds") or [])}
        c = SimpleNamespace(now=self.now, params=vals if spec.get("params") else given, products={}, calendar=calendar,
                            market=market if spec.get("market") else None, snapshot=None, feeds=feeds,
                            plugin_id=self.id, plugin_version=self.version, ai=None,
                            use=use or (lambda *a, **k: (_ for _ in ()).throw(ValueError("测试里没有给 use"))),
                            user_id=1 if spec.get("user") else None,
                            storage=(storage if storage is not None else MemoryStorage()) if spec.get("user") else None)
        out = self.entry(spec["entry"])(c)
        if not isinstance(out, dict):
            raise AssertionError("数据函数要返回字典")
        return plain(out)

    # ---- 条件选股
    def screener(self, screener_id: str, params: dict | None = None, *, market: SampleMarket, calendar=None) -> dict:
        spec = self._one("screener", screener_id)
        given = dict(params or {})
        vals = {}
        for p in spec.get("params") or []:
            v = given.get(p["name"], p.get("default"))
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not p["min"] <= v <= p["max"]:
                raise AssertionError(f"参数 {p['name']} 要是 {p['min']}～{p['max']} 的整数")
            vals[p["name"]] = int(v)
        c = SimpleNamespace(now=self.now, params=vals, products={}, calendar=calendar, plugin_id=self.id,
                            plugin_version=self.version, market=market)
        out = self.entry(spec["entry"])(c)
        if not isinstance(out, dict) or not isinstance(out.get("hits"), list):
            raise AssertionError("选股器要返回字典 {day, total, hits: [{symbol, note}]}")
        for h in out["hits"]:
            if not (isinstance(h, dict) and isinstance(h.get("symbol"), str)):
                raise AssertionError(f"hits 里每一项要是 {{symbol, note}}：{h!r}")
        return plain(out)

    # ---- 推送渠道
    def notifier(self, notifier_id: str, settings: dict, message: dict) -> Any:
        spec = self._one("notifier", notifier_id)
        c = SimpleNamespace(now=self.now, params=dict(settings), plugin_id=self.id, plugin_version=self.version)
        msg = {"title": "", "body": "", "lines": [], "url": None, "tag": None, "symbol": None, "kind": "info", "source": self.id}
        msg.update(message)
        return self.entry(spec["entry"])(c, msg)

    # ---- 定时任务
    def job(self, job_id: str, *, work_dir: Path, out_dir: Path, market: SampleMarket | None = None,
            services: JobServices | None = None, run_date: str | None = None, params: dict | None = None,
            products: dict | None = None, calendar=None, manual: bool = False) -> dict:
        """跑一轮定时任务（同 atlas_os.plugins.jobrun 给的 JobContext）。work_dir：插件的工作目录（跨轮保留）；
        out_dir：这一轮的产出目录（真实运行时成功后整体发布，别的扩展点用 ctx.products 读）；
        manual：用户自己点「运行」的（params 里多 trigger: manual、user: 1）。→ 任务的返回值（要是字典）。"""
        from atlas_core.plugin.job import JobContext
        spec = self._one("job", job_id)
        work_dir, out_dir = Path(work_dir), Path(out_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        c = JobContext(now=self.now, run_date=run_date or self.now.strftime("%Y-%m-%d"), plugin_id=self.id,
                       plugin_version=self.version, market=market, work_dir=work_dir, out_dir=out_dir, calendar=calendar,
                       params={**dict(params or {}), **({"trigger": "manual", "user": 1} if manual else {})},
                       products=dict(products or {}), feeds={n: None for n in spec.get("feeds") or []},
                       services=services or JobServices())
        out = self.entry(spec["entry"])(c) or {}
        if not isinstance(out, dict):
            raise AssertionError("任务要返回字典（摘要）")
        return plain(out)

    # ---- 数据源
    def datasource(self, source_id: str, what: str, params: dict | None = None, *, settings: dict | None = None,
                   storage: MemoryStorage | None = None, check: bool = True) -> Any:
        """调数据源取一项。check=True 时按框架的核对规则检查返回值（不合格抛 AssertionError），
        返回核对后的结果：daily {代码: 结构化数组}、minute 结构化数组、quotes {代码: Quote}、securities [行]、universe [代码]。"""
        spec = self._one("datasource", source_id)
        if what != "universe" and what not in (spec.get("serves") or []):
            raise AssertionError(f"清单 serves 里没有 {what}")
        perms = self.raw.get("permissions") or []
        c = SimpleNamespace(now=self.now, params={"what": what, **dict(params or {})}, settings=dict(settings or {}),
                            plugin_id=self.id, plugin_version=self.version,
                            storage=(storage or MemoryStorage()) if "storage" in perms else None)
        out = self.entry(spec["entry"])(c)
        out = _transportable(out)
        return check_datasource(what, out, params or {}, name=f"plugin:{self.id}#{source_id}", now=self.now) if check else out


class JobServices:
    """定时任务里 ctx.audience / notify / bars / quotes / storage 的测试版（atlas_os.plugins.jobrun.LocalJobServices 的形状）。
    发出去的提醒记在 sent 里：[{user_id, title, lines, footer, url, dedup, tag, symbol}]；同一个 dedup 只记一次（同消息中心）。"""

    def __init__(self, audience: list[dict] | None = None, bars: dict[str, Bars] | None = None, quotes: dict | None = None):
        self._audience = list(audience or [])
        self._bars = dict(bars or {})
        self._quotes = dict(quotes or {})
        self.sent: list[dict] = []
        self.stores: dict[int, MemoryStorage] = {}

    def audience(self) -> list[dict]:
        return [dict(u) for u in self._audience]

    def notify(self, user_id: int, title: str, lines=(), *, footer: str = "", url: str | None = None,
               dedup: str | None = None, tag: str | None = None, symbol: str | None = None):
        if dedup and any(m["dedup"] == dedup and m["user_id"] == user_id for m in self.sent):
            return None
        self.sent.append({"user_id": user_id, "title": title, "lines": list(lines), "footer": footer, "url": url,
                          "dedup": dedup, "tag": tag, "symbol": symbol})
        return len(self.sent)

    def bars(self, symbol: str, period: str, limit: int = 2000):
        b = self._bars.get(symbol)
        if b is None:
            raise ValueError(f"测试里没有给 {symbol} 的 K 线")
        return b.tail_from(max(0, len(b) - limit))

    def column(self, ref: str, symbol: str, params: dict, user: int | None = None):
        raise PermissionError("测试里没有给插件的列（写测试时直接调你的函数）")

    def quotes(self, symbols) -> dict:
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    def storage(self, user_id: int) -> MemoryStorage:
        return self.stores.setdefault(int(user_id), MemoryStorage())

    def pool(self):
        raise PermissionError("开源版本机没有全市场进程池")


# ---------------------------------------------------------------- 金样（K 线引擎：同样输入逐字节相同）
def golden_plugin(root: str | Path):
    """按本机模式读清单的 atlas_core.plugin.testing.LoadedPlugin（atlas_core 的 load_plugin 按平台模式校验，不认 runtime: local）。"""
    from atlas_core.plugin.testing import LoadedPlugin, resolve_entry
    root = Path(root)
    m = load_manifest(root, strict=True, local=True)
    spec = m.provides("engine")
    return LoadedPlugin(m, resolve_entry(root, spec["entry"]) if isinstance(spec, dict) and "entry" in spec else None)


def write_golden(root: str | Path, case: str, bars: Bars, *, now: str = "2025-06-30T16:00:00+08:00",
                 params: dict | None = None) -> Path:
    """用现在的引擎算一遍，写金样 tests/golden/<case>.input.json 和 <case>.expected.json（单周期）。
    只在算法确认没问题时写；之后改代码，atlas plugin test 逐字节比对，结果变了就会发现。"""
    from atlas_core.plugin.testing import bars_to_json
    root = Path(root)
    lp = golden_plugin(root)
    d = root / "tests" / "golden"
    d.mkdir(parents=True, exist_ok=True)
    inp = {"now": now, "params": dict(params or {}), "bars": bars_to_json(bars)}
    (d / f"{case}.input.json").write_bytes(json.dumps(inp, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    ctx = lp.ctx(bars.symbol, bars.period, datetime.fromisoformat(now), params)
    out = d / f"{case}.expected.json"
    out.write_bytes(canonical_bytes(lp.compute(bars, ctx)))
    return out


def run_golden(root: str | Path) -> list:
    """逐字节比对 tests/golden 下的金样，→ [GoldenResult]（写在测试里：assert all(r.ok for r in run_golden(ROOT))）。"""
    from atlas_core.plugin.testing import run_golden as _run
    root = Path(root)
    if str(root) not in sys.path:
        sys.path.append(str(root))
    return _run(golden_plugin(root), root / "tests" / "golden")


def _transportable(v, depth: int = 0):
    """同插件子进程：结果要能跨进程传（numpy 变列表，别的对象不认）。"""
    if depth > 6:
        raise AssertionError("数据源返回的结构嵌套太深")
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, dict):
        return {str(k): _transportable(x, depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_transportable(x, depth + 1) for x in v]
    raise AssertionError(f"数据源返回了不认识的类型 {type(v).__name__}（要用 dict、list、数字、字符串）")


def check_datasource(what: str, out: Any, params: dict, *, name: str = "plugin:test/test#t", now: datetime | None = None):
    """按框架的核对规则（atlas_os.sources.plugin）检查数据源的返回值，不合格抛 AssertionError。"""
    from atlas_core.errors import DataError
    try:
        from atlas_os.sources import plugin as sp
    except ImportError as e:                       # 只装了 SDK：核对规则在运行时里
        raise AssertionError("核对数据源返回值要装股海星图开源版（atlas-os）；不核对可以传 check=False") from e
    try:
        if what == "universe":
            if not isinstance(out, list) or not all(isinstance(s, str) and sp.SYM.match(s) for s in out):
                raise AssertionError("universe 要返回代码列表 [\"sh600519\", ...]")
            if "sh000001" not in out:
                raise AssertionError("universe 要含上证指数 sh000001（建库时交易日历按它）")
            return out
        if what == "daily":
            if not isinstance(out, dict):
                raise AssertionError("daily 要返回 {代码: {date, open, high, low, close, volume, amount}}")
            asked = set(params.get("symbols") or [])
            extra = set(out) - asked if asked else set()
            if extra:
                raise AssertionError(f"daily 返回了没要的代码：{sorted(extra)[:5]}")
            res = {}
            for sym, raw in out.items():
                if isinstance(raw, dict) and "error" in raw and len(raw) == 1:
                    continue                                   # 这只没有：如实说明，框架跳过
                res[sym] = sp.to_daily(sym, raw)
            return res
        if what == "minute":
            return sp.to_minute(params.get("symbol", "sh600519"), out)
        if what == "quotes":
            if not isinstance(out, dict):
                raise AssertionError("quotes 要返回 {代码: {price, prev_close, ..., time}}")
            res = {}
            for sym, raw in out.items():
                q = sp.to_quote(sym, raw, name, now or datetime.now(BEIJING))
                if isinstance(q, DataError):
                    raise q
                res[sym] = q
            return res
        if what == "securities":
            return sp.to_securities(out)
    except DataError as e:
        raise AssertionError(f"{what} 不合格：{e.message}") from None
    raise AssertionError(f"不认识的数据项 {what}")
