"""插件子进程里的任务（O2 第 2 批后半、第 3 批）：K 线图层（facts）、表格列（column）、数据函数（data）、选股器（screen）、
推送渠道（notify）、数据源（datasource）。插件定时任务另起子进程跑（plugins/jobrun.py），也用这里的取数和调用办法。

拷自平台 atlas_platform/compute/facts.py（提交 2d95cad）的 plugin_facts、column_value、data_value、screen_value、daily_bars、
daily_extras、limit_pct 和 make_use，改动：
- 插件由本机插件管理器给（启动子进程时传进来：已加载的插件、用户同意的联网域名），清单按本机模式读（local=True）；
- 插件代码在审计钩子里跑（sandbox.running，D19）：联网只放行同意了的域名，不能启动程序、写别处的文件、读本机业务库；
- K 线：日、周、月、季线读本地面板库，5 分、30 分钟线读通达信本地分钟线（atlas_os.bars.BarService，没有 Redis）；
- 依赖插件的结果在这个进程里现算（同一进程里按版本缓存），没有全站共享缓存；
- 证券资料（meta）由网关从本机证券表查好传进来；没有流通股本；
- 插件定时任务的产出（清单 products）：本机数据目录 plugin-data/<插件>/product/ 的当前产出（plugins/products.py）；
- 没有的：计量计费、AI（ctx.ai 为 None）、盘面数据项（feeds 给 None）；
- 按用户的数据函数：ctx.user_id 固定为 1（单用户），ctx.storage 是这个插件的私有存储（声明了 storage 权限时）。
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from atlas_core.errors import DataError

from . import products as products_mod
from . import sandbox

DAILY = ("1d", "1w", "1mo", "1q")
MINUTE = ("5m", "30m")
MINUTE_LIMIT = 2000
FULL_HISTORY = 100_000
LOCAL_USER = 1


def _taken(top: str, root: Path) -> bool:
    """包名已经有主了：已导入的、标准库、装在环境里的、别的插件目录里的（自己目录里的不算）。"""
    if top in sys.modules or top in sys.stdlib_module_names:
        return True
    try:
        spec = importlib.util.find_spec(top)
    except (ImportError, ValueError):
        return True
    if spec is None:
        return False
    where = [spec.origin] if spec.origin and spec.origin not in ("built-in", "frozen") else []
    where += list(spec.submodule_search_locations or [])
    return not where or not all(sandbox._under(Path(os.path.abspath(w)), [Path(os.path.abspath(root))]) for w in where)


def _entries(x):
    """清单 provides 里所有「模块:函数」形式的入口。"""
    if isinstance(x, dict):
        e = x.get("entry")
        if isinstance(e, str) and ":" in e:
            yield e
        for v in x.values():
            if isinstance(v, (dict, list)):
                yield from _entries(v)
    elif isinstance(x, list):
        for v in x:
            yield from _entries(v)


@dataclass
class WorkerContext:
    panel_dir: str = ""
    vipdoc: str = ""
    home: str = ""
    source_dir: str = ""                              # 选了插件数据源时：数据源的本机缓存（分钟线、基金日线从这里读）
    plugins: dict = field(default_factory=dict)       # {插件 id: {root, version, hosts: [同意了的联网域名], storage: bool}}
    _bars: object = field(default=None, repr=False)
    _infos: dict = field(default_factory=dict, repr=False)
    _mods: dict = field(default_factory=dict, repr=False)     # 已导入的顶层包名 → 插件 id
    _owners: dict | None = field(default=None, repr=False)    # 入口包名 → 插件 id（不同插件用了同名包时报错）
    _facts: dict = field(default_factory=dict, repr=False)
    _cal: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        h = Path(self.home)
        sandbox.install([h / "db", h / "config.toml", h / "backups", h / "secrets.bin", h / "secrets.key"])

    # ---------------------------------------------------------------- 数据
    def bars(self):
        from ..bars import BarService
        if self._bars is None:
            self._bars = BarService(Path(self.panel_dir), Path(self.vipdoc) if self.vipdoc else None,
                                    Path(self.source_dir) if self.source_dir else None)
        return self._bars

    def panel(self):
        return self.bars().panel()

    def calendar(self):
        return self.bars().calendar(self.panel())

    # ---------------------------------------------------------------- 插件
    def info(self, pid: str):
        from atlas_core.plugin.manifest import load_manifest

        from .catalog import PluginInfo, _pages
        spec = self.plugins.get(pid)
        if spec is None:
            raise DataError("not_found", f"没有这个插件 {pid}（没装或没加载）")
        if pid not in self._infos:
            root = Path(spec["root"])
            m = load_manifest(root, strict=False, local=True)
            if not m.ok:
                raise DataError("bad_manifest", f"插件 {pid} 的清单不合规")
            self._infos[pid] = PluginInfo(m.id, m.raw["name"], m.version, root, m.raw, _pages(m.raw))
        return self._infos[pid]

    def owners(self) -> dict:
        """入口包名归谁：已加载的插件按 id 排序先到先得（每个子进程算出来都一样，和先用到哪个无关）。"""
        if self._owners is None:
            own: dict = {}
            for pid in sorted(self.plugins):
                try:
                    raw = self.info(pid).raw
                except DataError:
                    continue
                for e in _entries(raw.get("provides")):
                    own.setdefault(e.split(":")[0].split(".")[0], pid)
            self._owners = own
        return self._owners

    def products(self, pids) -> dict:
        """清单 products 声明的插件的当前产出目录（只读）。"""
        with sandbox.host():
            return products_mod.product_dirs(Path(self.home), pids)

    def policy(self, pid: str) -> sandbox.Policy:
        pub, name = pid.split("/", 1)
        return sandbox.policy(pid, self.plugins[pid].get("hosts") or [], Path(self.home) / "plugin-data" / pub / name)

    def entry(self, pid: str, entry: str):
        """插件的入口函数（「模块:函数」）。导入在审计钩子里做（模块顶层的代码也是插件代码）。"""
        info = self.info(pid)
        mod_name, func = entry.split(":")
        top = mod_name.split(".")[0]
        owner = self.owners().get(top)
        if owner is not None and owner != pid:
            raise DataError("module_conflict", f"插件 {pid} 和 {owner} 都用了名为 {top} 的 Python 包，同时只能用一个")
        if top not in self._mods and _taken(top, info.root):
            raise DataError("module_conflict", f"插件 {pid} 的包名 {top} 和已有的模块重名，请换个包名")
        self._mods[top] = pid
        r = str(info.root)
        if r not in sys.path:
            sys.path.append(r)              # 放最后：插件目录里的文件盖不掉标准库、已装的库
        with sandbox.running(self.policy(pid)):
            mod = importlib.import_module(mod_name)
        fn = getattr(mod, func, None)
        if not callable(fn):
            raise DataError("bad_entry", f"插件 {pid} 的 {entry} 不是函数")
        return fn

    def call(self, pid: str, fn, *a):
        """在审计钩子里调插件函数。插件说「数据还没有」（ValueError）转成 not_ready；被拦的写明原因。"""
        try:
            with sandbox.running(self.policy(pid)):
                return fn(*a)
        except sandbox.SandboxError as e:
            raise DataError("blocked", str(e)) from None


# ====================================================================== K 线
def _day_of(t: int) -> int:
    from atlas_core.clock import BEIJING
    d = datetime.fromtimestamp(int(t), BEIJING)
    return d.year * 10000 + d.month * 100 + d.day


def _tail(b, limit: int):
    from atlas_core.plugin import Bars
    s = slice(max(0, len(b.t) - limit), len(b.t))
    return Bars(b.symbol, b.period, *(np.asarray(getattr(b, f)[s]) for f in ("t", "open", "high", "low", "close", "volume", "amount")))


def daily_bars(ctx: WorkerContext, symbol: str, period: str, adjust: str, limit: int):
    from atlas_core.bars.resample import period_complete, resample
    from atlas_core.clock import BEIJING
    b, _ = ctx.bars().daily_bars(symbol, adjust)
    if period != "1d":
        b = resample(b, period)
        # 最后一根周、月、季线要是还没走完，不进计算（只用已收线的 K 线）
        if len(b.t) and not period_complete(datetime.fromtimestamp(int(b.t[-1]), BEIJING).date(), period, ctx.calendar()):
            b = b.head(len(b.t) - 1)
    return _tail(b, limit)


def minute_bars(ctx: WorkerContext, symbol: str, period: str, adjust: str, limit: int):
    from atlas_core.plugin import Bars
    d = ctx.bars().minute(symbol, period, adjust, min(limit, MINUTE_LIMIT))
    cols = {f: np.asarray(d[f], dtype=np.float64) for f in ("open", "high", "low", "close", "volume", "amount")}
    return Bars(symbol, period, np.asarray(d["t"], dtype=np.int64), *(cols[f] for f in ("open", "high", "low", "close", "volume", "amount")))


def load_bars(ctx: WorkerContext, symbol: str, period: str, adjust: str, limit: int):
    if period in DAILY:
        return daily_bars(ctx, symbol, period, adjust, limit)
    if period in MINUTE:
        return minute_bars(ctx, symbol, period, adjust, limit)
    raise DataError("bad_period", f"不支持的周期 {period}")


def is_index(symbol: str) -> bool:
    return symbol.startswith(("sh000", "sh880", "sh881", "sz399", "bj899"))


def limit_pct(symbol: str, is_st) -> float | None:
    """当日涨跌停比例（板规）：ST 5%、科创板和创业板 20%、北交所 30%、主板 10%；指数没有涨跌停。"""
    if is_index(symbol):
        return None
    code = symbol[2:]
    if is_st:
        return 0.05
    if code.startswith(("688", "689", "30")):
        return 0.20
    if code.startswith(("8", "4", "920")):
        return 0.30
    if code.startswith(("60", "00", "90", "20")):
        return 0.10
    return None


def daily_extras(panel, symbol: str, is_st, limit: int = FULL_HISTORY) -> dict:
    """每根日线的前收、涨停价、是否除权日（前复权口径），和 panel_bars(adjust="qfq") 的 K 线一一对应。"""
    from atlas_core.bars.corp import events_for, panel_bars
    raw = panel_bars(panel, symbol, limit, "none")
    dates = np.array([_day_of(int(t)) for t in raw.t], dtype=np.int64)
    n = dates.size
    mul, add = np.ones(n), np.zeros(n)
    e = events_for(panel, symbol)
    ev_days: set = set()
    if e is not None and e.size:
        as_of = int(dates[-1]) if n else 0
        for x in sorted(e, key=lambda r: int(r["date"])):          # 与 qfq_affine 同一顺序、同一算法
            d = int(x["date"])
            if d > as_of:
                continue
            ev_days.add(d)
            den = 1 + (float(x["f3"]) + float(x["f4"])) / 10
            cash = (float(x["f1"]) - float(x["f4"]) * float(x["f2"])) / 10
            m = dates < d
            add[m] = (add[m] - cash) / den
            mul[m] = mul[m] / den
    pct = limit_pct(symbol, is_st)
    pre, up, exr, prev = [], [], [], None
    for i in range(n):
        mi, ai = float(mul[i]), float(add[i])
        u = round(prev * (1 + pct), 2) if prev is not None and pct is not None else None
        pre.append(None if prev is None else round(prev * mi + ai, 4))
        up.append(None if u is None else round(u * mi + ai, 4))
        exr.append(int(dates[i]) in ev_days)
        prev = float(raw.close[i])
    return {"t": [int(x) for x in raw.t], "pre_close": pre, "up_limit": up, "ex_right": exr}


# ====================================================================== 任务
def plugin_facts(ctx: WorkerContext, plugin: str, symbol: str, period: str, adjust: str = "qfq", limit: int = 1000,
                 params: dict | None = None) -> dict:
    """跑一个插件引擎（K 线图层、被依赖插件的对外结果）。"""
    from atlas_core.clock import MarketClock
    from atlas_core.plugin import Context
    info = ctx.info(plugin)
    spec = (info.raw.get("provides") or {}).get("engine") or {}
    if not isinstance(spec, dict) or "entry" not in spec:
        raise DataError("not_found", f"插件 {plugin} 没有引擎")
    if period not in (spec.get("periods") or []):
        raise DataError("bad_period", f"这个插件不支持 {period} 周期")
    inputs = list(spec.get("inputs") or [])
    series = {}
    if inputs:
        for per in dict.fromkeys(inputs + [period]):
            try:
                series[per] = load_bars(ctx, symbol, per, adjust, FULL_HISTORY)
            except DataError:
                if per == period:
                    raise
                series[per] = None                         # 其他周期取不到：给空的，插件按缺这个周期处理
        series = {k: v for k, v in series.items() if v is not None}
        bars = series[period]
    else:
        hist = spec.get("history", limit)                  # 清单 engine.history：all＝全部历史
        bars = load_bars(ctx, symbol, period, adjust, FULL_HISTORY if hist == "all" else int(hist))
    if len(bars.t) < 2:
        raise DataError("not_enough", "K 线太少，算不了")
    refs: dict = {}
    for r in spec.get("refs") or []:                       # 参照行情（不复权）；取不到的不给
        try:
            refs.setdefault(r["symbol"], {})[r["period"]] = load_bars(ctx, r["symbol"], r["period"], "none", FULL_HISTORY)
        except DataError:
            pass
    fn = ctx.entry(plugin, spec["entry"])
    # 跨轮缓存（engine.state: symbol）：同一进程里按插件版本 + 代码保管（进程关了就没了，插件结果不能依赖它）
    state = ctx._facts.setdefault(("state", plugin, info.version, adjust, symbol), {}) if spec.get("state") == "symbol" else None
    c = Context(now=MarketClock().now(), symbol=symbol, period=period, plugin_id=info.id, plugin_version=info.version,
                params=dict(params or {}), series=series, state=state, refs=refs, calendar=ctx.calendar(),
                products=ctx.products(spec.get("products")))
    facts = ctx.call(plugin, fn, bars, c)
    from atlas_core.plugin import canonical_bytes
    import json
    facts = json.loads(canonical_bytes(facts))             # 规范化：不能有 NaN、numpy 类型
    return {"facts": facts, "plugin": info.id, "version": info.version, "period": period, "adjust": adjust,
            "last_bar": int(bars.t[-1]), "bars": int(len(bars.t))}


def dep_facts(ctx: WorkerContext, pid: str, symbol: str, period: str, adjust: str):
    """被依赖插件的对外结果：这个进程里按「插件版本 + 代码 + 周期 + 复权 + 面板版本」缓存，没有就现算。"""
    info = ctx.info(pid)
    key = ("facts", pid, info.version, symbol, period, adjust, ctx.panel().version)
    if key not in ctx._facts:
        if len(ctx._facts) > 2000:
            ctx._facts.clear()
        ctx._facts[key] = plugin_facts(ctx, pid, symbol, period, adjust)["facts"]
    return ctx._facts[key]


def column_value(ctx: WorkerContext, plugin: str, column: str, symbol: str, adjust: str = "qfq",
                 params: dict | None = None, meta: dict | None = None) -> dict:
    """算一只股票的一个列（持仓表、观察池的列）。meta：网关查好的证券资料。"""
    from atlas_core.clock import MarketClock
    from atlas_core.plugin import Context
    info = ctx.info(plugin)
    col = info.column(column)
    if col is None:
        raise DataError("not_found", f"插件没有这个列 {column}")
    series = {}
    for per in col.get("inputs") or ():
        try:
            series[per] = load_bars(ctx, symbol, per, adjust, FULL_HISTORY)
        except DataError:
            pass
    uses: dict = {}
    for u in col.get("uses") or ():
        sym = u.get("symbol") or symbol
        key = u["plugin"] if not u.get("symbol") else u["plugin"] + "@" + sym
        for per in u.get("periods") or ():
            try:
                uses.setdefault(key, {})[per] = dep_facts(ctx, u["plugin"], sym, per, adjust)
            except DataError:
                pass
    refs: dict = {}
    for r in col.get("refs") or ():
        try:
            refs.setdefault(r["symbol"], {})[r["period"]] = load_bars(ctx, r["symbol"], r["period"], "none", FULL_HISTORY)
        except DataError:
            pass
    meta = dict(meta or {})
    extras = {"1d": daily_extras(ctx.panel(), symbol, meta.get("is_st"))} if col.get("limits") and "1d" in series else {}
    state = ctx._facts.setdefault(("cstate", plugin, info.version, column, adjust, symbol), {}) if col.get("state") == "symbol" else None
    c = Context(now=MarketClock().now(), symbol=symbol, period="1d", plugin_id=info.id, plugin_version=info.version,
                params=dict(params or {}), series=series, uses=uses, refs=refs, state=state, calendar=ctx.calendar(),
                meta=meta if col.get("meta") else {}, extras=extras, products=ctx.products(col.get("products")))
    fn = ctx.entry(plugin, col["entry"])
    value = ctx.call(plugin, fn, c)
    return {"value": _plain(value), "plugin": info.id, "version": info.version, "column": column}


def _plain(v):
    import json

    from atlas_core.plugin import canonical_bytes
    return json.loads(canonical_bytes(v))


class _Storage:
    """给插件的私有存储：外壳的代码（读写业务库）不受审计钩子限制。"""

    def __init__(self, ctx: WorkerContext, pid: str):
        from ..db import Database
        from .manager import PluginStorage
        with sandbox.host():                       # 库由主进程建好、迁移好；这里打开只是读写插件存储
            self._s = PluginStorage(Database(Path(ctx.home) / "db" / "local.sqlite3"), pid)

    def __getattr__(self, name):
        fn = getattr(self._s, name)
        if name.startswith("_") or not callable(fn):
            raise AttributeError(name)

        def call(*a, **kw):
            with sandbox.host():
                return fn(*a, **kw)
        return call


def make_use(ctx: WorkerContext, spec: dict, depth: int = 0):
    """ctx.use(插件, 数据函数, 参数)：读依赖插件的数据函数结果（只认清单 uses_data 声明过的，最多两层）。"""
    allowed = {(u.get("plugin"), u.get("data")) for u in spec.get("uses_data") or [] if isinstance(u, dict)}
    optional = set(spec.get("_optional") or ())

    def use(plugin: str, did: str, params: dict | None = None) -> dict:
        if (plugin, did) not in allowed:
            raise DataError("not_allowed", f"清单 uses_data 没有声明 {plugin} 的 {did}")
        if depth >= 2:
            raise DataError("too_deep", "依赖插件的数据函数最多嵌套两层")
        try:
            with sandbox.host():
                return data_value(ctx, plugin, did, params, _depth=depth + 1)["value"]
        except DataError as e:
            if e.code == "not_ready":
                raise ValueError(e.message) from None
            if plugin in optional and e.code in ("not_found",):
                raise ValueError(f"可选依赖 {plugin} 没有装") from None
            raise
    return use


def data_value(ctx: WorkerContext, plugin: str, data: str, params: dict | None = None, _depth: int = 0,
               user: int | None = None) -> dict:
    """跑一个插件的数据函数（插件页面、卡片用）。"""
    from atlas_core.clock import MarketClock

    from .market import LocalMarket
    info = ctx.info(plugin)
    spec = info.data(data)
    if spec is None:
        raise DataError("not_found", f"插件没有这个数据 {data}")
    if spec.get("user") and (user is None or _depth > 0):
        raise DataError("not_allowed", "按用户的数据函数只给本人，不能被别的插件读")
    feeds = {name: None for name in (spec.get("feeds") or [])}          # 盘面数据项本机没有
    if spec.get("snapshot"):
        feeds["snapshot"] = None
    req = info.raw.get("requires") if isinstance(info.raw.get("requires"), dict) else {}
    c = SimpleNamespace(now=MarketClock().now(), params=dict(params or {}), products=ctx.products(spec.get("products")),
                        calendar=ctx.calendar(), market=LocalMarket(ctx.panel(), ctx.bars(), Path(ctx.home) / "db" / "local.sqlite3") if spec.get("market") else None,
                        snapshot=None, feeds=feeds, plugin_id=info.id, plugin_version=info.version, ai=None,
                        use=make_use(ctx, {**spec, "_optional": list((req.get("optional") or {}).keys())}, _depth),
                        user_id=None, storage=None)
    if spec.get("user"):
        c.user_id = LOCAL_USER
        if ctx.plugins[plugin].get("storage"):
            c.storage = _Storage(ctx, info.id)
    if spec.get("params"):                         # 依赖调用不经网关：没给的参数用默认值
        c.params = {p["name"]: c.params.get(p["name"], p.get("default")) for p in spec["params"]}
    fn = ctx.entry(plugin, spec["entry"])
    try:
        out = ctx.call(plugin, fn, c)
    except ValueError as e:                        # 插件说「数据还没有」：给用户看的提示
        raise DataError("not_ready", str(e)[:200]) from None
    if not isinstance(out, dict):
        raise DataError("bad_result", "插件的数据函数要返回字典")
    return {"value": _plain(out), "plugin": info.id, "version": info.version, "data": data}


def screen_value(ctx: WorkerContext, plugin: str, screener: str, params: dict | None = None) -> dict:
    """跑一个选股器：{day, total, hits}；按选股范围筛由网关做。"""
    from atlas_core.clock import MarketClock

    from .market import LocalMarket
    info = ctx.info(plugin)
    spec = info.screener(screener)
    if spec is None:
        raise DataError("not_found", f"插件没有这个选股条件 {screener}")
    c = SimpleNamespace(now=MarketClock().now(), params=dict(params or {}), products=ctx.products(spec.get("products")),
                        calendar=ctx.calendar(), plugin_id=info.id, plugin_version=info.version,
                        market=LocalMarket(ctx.panel(), ctx.bars(), Path(ctx.home) / "db" / "local.sqlite3"))
    fn = ctx.entry(plugin, spec["entry"])
    t0 = time.monotonic()
    try:
        out = ctx.call(plugin, fn, c)
    except ValueError as e:
        raise DataError("not_ready", str(e)[:200]) from None
    if not isinstance(out, dict):
        raise DataError("bad_result", "选股器要返回字典 {day, total, hits}")
    hits = [h for h in (out.get("hits") or []) if isinstance(h, dict) and isinstance(h.get("symbol"), str)]
    return {"day": str(out.get("day") or ""), "total": int(out.get("total") or 0),
            "hits": [{"symbol": h["symbol"], "note": str(h.get("note") or "")[:300], "source": str(h.get("source") or "")[:60]}
                     for h in hits], "plugin": info.id, "version": info.version, "screener": screener,
            "seconds": round(time.monotonic() - t0, 2)}


def notify_send(ctx: WorkerContext, plugin: str, notifier: str, settings: dict, message: dict) -> dict:
    """推送渠道（清单 provides.notifier）：entry(ctx, message)，ctx.params 是用户在「我的插件」里填的设置（含密钥）；
    message {title, body, lines, url, tag, symbol, kind, source}。发不出去抛错（记失败，不重试刷屏）。"""
    from atlas_core.clock import MarketClock
    info = ctx.info(plugin)
    spec = next((n for n in info.notifiers if n.get("id") == notifier), None)
    if spec is None:
        raise DataError("not_found", f"插件没有这个推送渠道 {notifier}")
    c = SimpleNamespace(now=MarketClock().now(), params=dict(settings or {}), plugin_id=info.id, plugin_version=info.version)
    fn = ctx.entry(plugin, spec["entry"])
    try:
        out = ctx.call(plugin, fn, c, dict(message))
    except DataError:
        raise
    except Exception as e:  # noqa: BLE001  插件自己报的发送失败：原样写给用户看（不含设置里的密钥）
        raise DataError("send_failed", f"{type(e).__name__}: {e}"[:300]) from None
    return {"ok": True, "result": _plain(out) if isinstance(out, (dict, list, str, int, float, bool)) else None}


DATASOURCE_WHAT = ("universe", "daily", "minute", "quotes", "securities")


def datasource_fetch(ctx: WorkerContext, plugin: str, source: str, what: str, params: dict, settings: dict):
    """数据源（清单 provides.datasource，3b）：entry(ctx)，ctx.params = {what, **params}，ctx.settings 是用户填的设置（含密钥）。
    返回的数据由主进程核对（atlas_os.sources.plugin 的 to_daily / to_quote ……），这里只负责调用和把结果变成能传回去的形状。"""
    from atlas_core.clock import MarketClock
    if what not in DATASOURCE_WHAT:
        raise DataError("bad_request", f"不认识的数据项 {what}")
    info = ctx.info(plugin)
    spec = next((d for d in info.datasources if d.get("id") == source), None)
    if spec is None:
        raise DataError("not_found", f"插件没有这个数据源 {source}")
    spec_ok = ctx.plugins.get(plugin) or {}
    c = SimpleNamespace(now=MarketClock().now(), params={"what": what, **dict(params or {})}, settings=dict(settings or {}),
                        plugin_id=info.id, plugin_version=info.version,
                        storage=_Storage(ctx, plugin) if spec_ok.get("storage") else None)
    fn = ctx.entry(plugin, spec["entry"])
    try:
        out = ctx.call(plugin, fn, c)
    except DataError:
        raise
    except Exception as e:  # noqa: BLE001  插件自己报的取数失败：原样告诉用户（不含设置里的密钥）
        raise DataError("source_failed", f"{type(e).__name__}: {e}"[:300]) from None
    return _transportable(out)


def _transportable(v, depth: int = 0):
    """插件给的结果变成能跨进程传的基本类型（numpy 数组、元组变列表；别的对象不认）。"""
    if depth > 6:
        raise DataError("invalid", "数据源返回的结构嵌套太深")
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
    raise DataError("invalid", f"数据源返回了不认识的类型 {type(v).__name__}（要用 dict、list、数字、字符串）")


# 测试用：插件代码以外，外壳自己能不能联网、写文件（钩子只管插件代码）
def probe(ctx: WorkerContext) -> dict:
    return {"pid": os.getpid(), "hook": sandbox._installed}


TASKS = {"plugin.facts": plugin_facts, "plugin.column": column_value, "plugin.data": data_value,
         "plugin.screen": screen_value, "plugin.notify": notify_send,
         "plugin.datasource": datasource_fetch, "probe": probe}
