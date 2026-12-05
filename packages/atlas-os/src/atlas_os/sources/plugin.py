"""插件数据源（O2 第 3 批 3b，扩展点 datasource，D18）：用户装的数据源插件提供日线、分钟线、实时报价、证券表。

清单（atlas_core 校验）：provides.datasource {id, title, entry: 模块:函数, serves: [daily|minute|quotes|securities], timeout}；
本机另外认 fields（设置项，同推送渠道：text / secret / url；Token 这类填 secret，存本机密钥文件），O3 时收进 atlas-core。

插件在插件子进程里跑（审计钩子照常：只能连声明了、用户同意了的域名），entry(ctx) 按 ctx.params["what"] 返回：
- what = "universe"（serves 有 daily 时要答）：能给日线的代码列表 ["sh600519", ...]，要含上证指数 sh000001（交易日历按它）；
- what = "daily"，params {symbols: [最多 DAILY_BATCH 只], start: YYYYMMDD}：
  {代码: {date: [YYYYMMDD 或 "YYYY-MM-DD"], open, high, low, close, volume（股）, amount（元）}}，不复权，日期升序；
  没有的代码不给或给 {"error": "原因"}；
- what = "minute"，params {symbol, period: "5m", count}：{t: [收线时刻 unix 秒] 或 time: ["YYYY-MM-DD HH:MM"]（北京时间）,
  open, high, low, close, volume（股）, amount（元）}，不复权；
- what = "quotes"，params {symbols: [最多 QUOTE_BATCH 只]}：{代码: {price, prev_close, open, high, low, volume（股）, amount（元）,
  time（来源时钟，"YYYY-MM-DD HH:MM:SS" 北京时间，或带时区的 ISO，或 unix 秒）, name?, bid?/ask? [[价, 股], ...]}}；
  没有来源时钟的报价不用（不拿抓取时刻冒充）；
- what = "securities"：[{symbol, name, kind?: stock|index|fund, industry?, list_date?: YYYYMMDD}]。
ctx.settings 是用户填的设置（含密钥）。缺数据就不给或抛错，不补零、不冒充；框架逐项核对，不合格的整只不用。

框架怎么用（本机设置里选）：
- 报价：和通达信 TQ、腾讯行情一起排先后（config [quotes] sources 里写 plugin:<插件 id>#<数据源 id>），走同一个路由和过期判断；
- 建库：[data] source 选了插件数据源时，建库子进程先把日线增量同步到本机缓存（home/sources/<发布者>/<插件名>/<id>/daily/），
  再按缓存建面板库；证券表、分钟线也从这个数据源取（分钟线同样落缓存，K 线页按需刷新）。
  插件给的是不复权价，没有除权数据：面板库不做复权（同通达信目录里没有 gbbq 的情况），界面上照实说明。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import numpy as np

from atlas_core.bars.vipdoc import DailyBars, is_a_share
from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError, NotFound

from ..errors import ApiError
from ..plugins import fields as fields_mod
from .base import Component, Health, Quote, is_index, volume_in_shares

PREFIX = "plugin:"
DAILY_BATCH = 100
QUOTE_BATCH = 100
MINUTE_MAX = 2000
INDEX_LOT = 100.0                 # 面板库里指数的量按「手」存（同 vipdoc），插件给的是「股」，存缓存时换算
SYM = re.compile(r"^(sh|sz|bj)\d{6}$")
DAY_DTYPE = np.dtype([("date", "<i4"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
                      ("volume", "<f8"), ("amount", "<f8")])
MIN_DTYPE = np.dtype([("t", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
                      ("volume", "<f8"), ("amount", "<f8")])
FIELDS = ("open", "high", "low", "close", "volume", "amount")


def source_name(pid: str, ds_id: str) -> str:
    return f"{PREFIX}{pid}#{ds_id}"


def parse_name(name: str) -> tuple[str, str] | None:
    """plugin:<发布者>/<插件名>#<id> → (插件 id, 数据源 id)；不是插件数据源返回 None。"""
    if not isinstance(name, str) or not name.startswith(PREFIX) or "#" not in name:
        return None
    pid, _, ds = name[len(PREFIX):].partition("#")
    return (pid, ds) if "/" in pid and ds else None


def _secret(name: str, key: str) -> str:
    return f"datasource:{name}:{key}"


def _opt_key(ds_id: str) -> str:
    return f"ds@{ds_id}"


# ====================================================================== 插件数据源（主进程、建库子进程共用）
class Datasources:
    """已加载插件提供的数据源：列表、设置、调用。runtime 是插件进程池（plugins.runtime.PluginRuntime）。"""

    def __init__(self, manager, runtime, vault, db, clock: MarketClock | None = None):
        self.pm, self.rt, self.vault, self.db = manager, runtime, vault, db
        self.clock = clock or MarketClock()

    def specs(self) -> dict:
        """{来源名: (插件信息, 清单里的 datasource)}。"""
        out = {}
        for pid, info in sorted(self.pm.snapshot().plugins.items()):
            for d in info.datasources:
                if isinstance(d.get("id"), str):
                    out[source_name(pid, d["id"])] = (info, d)
        return out

    def spec(self, name: str):
        s = self.specs().get(name)
        if s is None:
            raise ApiError("not_found", "没有这个数据源（插件没装、停用了或没加载）", 404)
        return s

    def _values(self, pid: str, ds_id: str) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT options FROM plugin_options WHERE plugin_id=?", (pid,)).fetchone()
        v = (json.loads(r["options"]) if r else {}).get(_opt_key(ds_id))
        return v if isinstance(v, dict) else {}

    def list(self, serves: str | None = None) -> list[dict]:
        granted = {e["id"]: set(e["granted"]) for e in self.pm.snapshot().entries}
        out = []
        for name, (info, d) in self.specs().items():
            if serves and serves not in (d.get("serves") or ()):
                continue
            flds, ready = fields_mod.describe(d.get("fields"), self._values(info.id, d["id"]), self.vault,
                                              lambda k, n=name: _secret(n, k))
            out.append({"name": name, "plugin": info.id, "plugin_name": info.name, "id": d["id"], "title": d.get("title"),
                        "serves": list(d.get("serves") or ()), "fields": flds, "ready": ready,
                        "missing_network": [h for h in info.network if "network:" + h not in granted.get(info.id, set())]})
        return out

    def save(self, name: str, settings) -> dict:
        info, d = self.spec(name)
        values = fields_mod.apply(d.get("fields"), settings or {}, self._values(info.id, d["id"]), self.vault,
                                  lambda k: _secret(name, k))
        with self.db.write() as c:
            r = c.execute("SELECT options FROM plugin_options WHERE plugin_id=?", (info.id,)).fetchone()
            cur = json.loads(r["options"]) if r else {}
            cur[_opt_key(d["id"])] = values
            c.execute("""INSERT INTO plugin_options (plugin_id, options, updated_at) VALUES (?,?,?)
                         ON CONFLICT (plugin_id) DO UPDATE SET options=excluded.options, updated_at=excluded.updated_at""",
                      (info.id, json.dumps(cur, ensure_ascii=False), self.clock.now().isoformat(timespec="seconds")))
        return next(x for x in self.list() if x["name"] == name)

    def forget(self, pid: str) -> None:
        """插件连数据一起卸载：密钥一起删（plugin_options 由插件管理器删）。"""
        self.vault.delete(prefix=f"datasource:{PREFIX}{pid}#")

    def settings(self, name: str) -> dict:
        info, d = self.spec(name)
        return fields_mod.resolve(d.get("fields"), self._values(info.id, d["id"]), self.vault, lambda k: _secret(name, k))

    def call(self, name: str, what: str, params: dict | None = None, *, priority: str = "interactive"):
        info, d = self.spec(name)
        if what != "universe" and what not in (d.get("serves") or ()):
            raise DataError("not_served", f"数据源「{d.get('title')}」不提供 {what}", name)
        timeout = float(min(120, max(5, d.get("timeout", 30))))
        try:
            settings = self.settings(name)
            return self.rt.run_sync("plugin.datasource", {"plugin": info.id, "source": d["id"], "what": what,
                                                          "params": params or {}, "settings": settings},
                                    timeout=timeout + 5, priority=priority)
        except ApiError as e:                    # 插件进程里的错误（插件报错、超时、被审计钩子拦下）：按来源失败处理
            raise DataError(e.code if e.code != "plugin_error" else "source_failed", e.message, name) from None

    def title(self, name: str) -> str:
        s = self.specs().get(name)
        return f"{s[0].name} · {s[1].get('title')}" if s else name


# ====================================================================== 核对插件给的数据
def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) else None


def _day(v) -> int | None:
    if isinstance(v, (int, np.integer)) and not isinstance(v, bool):
        d = int(v)
    elif isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        d = int(v.strip().replace("-", ""))
    elif isinstance(v, str) and re.fullmatch(r"\d{8}", v.strip()):
        d = int(v.strip())
    else:
        return None
    try:
        date(d // 10000, d // 100 % 100, d % 100)
    except ValueError:
        return None
    return d if 19900101 <= d <= 21001231 else None


def _when(v) -> datetime | None:
    """来源时钟：unix 秒、带时区的 ISO、或者不带时区的「YYYY-MM-DD HH:MM[:SS]」（北京时间）。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return datetime.fromtimestamp(float(v), BEIJING)
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        t = datetime.fromisoformat(v.strip().replace("/", "-"))
    except ValueError:
        return None
    return t.replace(tzinfo=BEIJING) if t.tzinfo is None else t.astimezone(BEIJING)


def _ohlc_ok(o, h, l, c) -> np.ndarray:
    return (np.minimum.reduce([o, h, l, c]) > 0) & (h >= np.maximum.reduce([o, l, c]) - 1e-9) & (l <= np.minimum.reduce([o, h, c]) + 1e-9)


def to_daily(symbol: str, raw) -> np.ndarray:
    """一只的日线 → DAY_DTYPE（日期升序、不重复；指数的量换成「手」）。不合格抛 DataError，整只不用。"""
    if isinstance(raw, dict) and "error" in raw:
        raise DataError("source_failed", str(raw["error"])[:200], symbol)
    if not isinstance(raw, dict):
        raise DataError("invalid", "日线要是 {date: [...], open: [...], ...}", symbol)
    cols = {k: raw.get(k) for k in ("date", *FIELDS)}
    n = len(cols["date"]) if isinstance(cols["date"], (list, tuple, np.ndarray)) else -1
    if n < 0 or any(not isinstance(v, (list, tuple, np.ndarray)) or len(v) != n for v in cols.values()):
        raise DataError("invalid", "日线的 date、open、high、low、close、volume、amount 要是等长的列表", symbol)
    out = np.zeros(n, DAY_DTYPE)
    days = [_day(x) for x in cols["date"]]
    if any(d is None for d in days):
        raise DataError("invalid", "日期要是 YYYYMMDD 或 YYYY-MM-DD", symbol)
    out["date"] = days
    for k in FIELDS:
        vals = [_num(x) for x in cols[k]]
        if any(v is None for v in vals):
            raise DataError("invalid", f"{k} 里有不是数字的值（缺的那天不要给，不要补零）", symbol)
        out[k] = vals
    if n and np.any(np.diff(out["date"]) <= 0):
        raise DataError("invalid", "日期要升序、不重复", symbol)
    if n and not _ohlc_ok(out["open"], out["high"], out["low"], out["close"]).all():
        raise DataError("invalid", "开高低收不合理（有小于等于 0 或高低价不对的日子）", symbol)
    if n and ((out["volume"] < 0) | (out["amount"] < 0)).any():
        raise DataError("invalid", "成交量、成交额不能是负数", symbol)
    if is_index(symbol):
        out["volume"] = out["volume"] / INDEX_LOT
    return out


def to_minute(symbol: str, raw) -> np.ndarray:
    if not isinstance(raw, dict):
        raise DataError("invalid", "分钟线要是 {t 或 time: [...], open: [...], ...}", symbol)
    if "t" in raw:
        ts = raw["t"]
        conv = lambda x: int(x) if isinstance(x, (int, np.integer)) and not isinstance(x, bool) and x > 0 else None
    else:
        ts = raw.get("time")
        conv = lambda x: int(w.timestamp()) if (w := _when(x)) is not None else None
    cols = {k: raw.get(k) for k in FIELDS}
    n = len(ts) if isinstance(ts, (list, tuple, np.ndarray)) else -1
    if n < 0 or any(not isinstance(v, (list, tuple, np.ndarray)) or len(v) != n for v in cols.values()):
        raise DataError("invalid", "分钟线的 t（或 time）、open、high、low、close、volume、amount 要是等长的列表", symbol)
    out = np.zeros(n, MIN_DTYPE)
    t = [conv(x) for x in ts]
    if any(x is None for x in t):
        raise DataError("invalid", "t 要是收线时刻的 unix 秒，time 要是「YYYY-MM-DD HH:MM」（北京时间）", symbol)
    out["t"] = t
    for k in FIELDS:
        vals = [_num(x) for x in cols[k]]
        if any(v is None for v in vals):
            raise DataError("invalid", f"{k} 里有不是数字的值", symbol)
        out[k] = vals
    if n and np.any(np.diff(out["t"]) <= 0):
        raise DataError("invalid", "时刻要升序、不重复", symbol)
    if n and not _ohlc_ok(out["open"], out["high"], out["low"], out["close"]).all():
        raise DataError("invalid", "开高低收不合理", symbol)
    return out


def to_quote(symbol: str, raw, source: str, fetched: datetime) -> Quote | DataError:
    if isinstance(raw, dict) and "error" in raw:
        return DataError("source_failed", str(raw["error"])[:200], source)
    if not isinstance(raw, dict):
        return DataError("missing", "数据源没有给这只的报价", source)
    sa = _when(raw.get("time"))
    if sa is None:
        return DataError("unverified_clock", "报价没有来源时钟（time），不用", source)
    nums = {k: _num(raw.get(k)) for k in ("price", "prev_close", "open", "high", "low", "volume", "amount")}
    if any(v is None for v in nums.values()):
        return DataError("invalid", "报价缺字段：" + "、".join(k for k, v in nums.items() if v is None), source)
    vol, amt = nums["volume"], nums["amount"]
    flags: tuple = ()
    if vol > 0:
        vs = volume_in_shares(symbol, vol, amt, nums["low"], nums["high"], 1.0)
        if vs is None:
            return DataError("invalid", "成交量和成交额对不上（量要按股、额要按元）", source)
        vol, flags = vs[0], (("volume_unit_corrected",) if vs[1] else ())

    def levels(x):
        out = []
        for it in (x or [])[:5] if isinstance(x, (list, tuple)) else []:
            if isinstance(it, (list, tuple)) and len(it) == 2 and (p := _num(it[0])) and p > 0 and (v := _num(it[1])) is not None:
                out.append((p, v))
        return tuple(out)
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    return Quote(symbol, nums["price"], nums["prev_close"], nums["open"], nums["high"], nums["low"], vol, amt, source,
                 sa, fetched, upstream="", bid=levels(raw.get("bid")), ask=levels(raw.get("ask")), name=name[:20], flags=flags)


def to_securities(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise DataError("invalid", "证券表要是 [{symbol, name, ...}] 列表", "datasource")
    out, seen = [], set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        s = it.get("symbol")
        name = it.get("name")
        if not (isinstance(s, str) and SYM.match(s) and isinstance(name, str) and name.strip()) or s in seen:
            continue
        kind = it.get("kind") if it.get("kind") in ("stock", "index", "fund") else (
            "index" if is_index(s) else "stock" if is_a_share(s) else None)
        if kind is None:
            continue
        seen.add(s)
        ld = _day(it.get("list_date")) if it.get("list_date") is not None else None
        ind = it.get("industry") if isinstance(it.get("industry"), str) else ""
        name = name.strip()[:20]
        out.append({"symbol": s, "code": s[2:], "name": name, "kind": kind, "industry": ind[:20] if kind == "stock" else
                    ("基金" if kind == "fund" else ""), "is_st": int(kind == "stock" and "ST" in name.upper()), "list_date": ld})
    if not out:
        raise DataError("empty", "数据源给的证券表是空的", "datasource")
    return out


# ====================================================================== 实时报价：路由里的一个来源
@dataclass
class PluginQuotes(Component):
    name: str = ""
    provides: frozenset = frozenset({"quote", "index"})
    max_batch: int = QUOTE_BATCH
    min_interval: float = 1.0
    ds: Datasources | None = None
    clock: MarketClock = field(default_factory=MarketClock)

    def fetch_quotes(self, symbols: list[str]) -> dict[str, Quote | DataError]:
        raw = self.ds.call(self.name, "quotes", {"symbols": list(symbols)})
        fetched = self.clock.now()
        if isinstance(raw, list):
            raw = {x.get("symbol"): x for x in raw if isinstance(x, dict)}
        if not isinstance(raw, dict):
            raise DataError("invalid", "报价要是 {代码: {...}}", self.name)
        return {s: to_quote(s, raw.get(s), self.name, fetched) for s in symbols}

    def health(self) -> Health:
        t0 = _time.perf_counter()
        try:
            q = self.fetch_quotes(["sh000001"])["sh000001"]
        except (DataError, ApiError) as e:
            return Health(False, None, {"error": getattr(e, "code", "failed"), "message": getattr(e, "message", str(e))})
        ms = round((_time.perf_counter() - t0) * 1000, 1)
        if isinstance(q, DataError):
            return Health(False, ms, {"error": q.code, "message": q.message})
        return Health(True, ms, {"source_at": q.source_at.isoformat(timespec="seconds")})


# ====================================================================== 本机缓存
def cache_dir(home: Path, name: str) -> Path:
    p = parse_name(name)
    if p is None:
        raise ValueError(name)
    pub, plug = p[0].split("/", 1)
    return Path(home) / "sources" / pub / plug / p[1]


class DailyCache:
    """插件日线的本机缓存：每只一个 .npy（DAY_DTYPE）；universe.json 记数据源的代码列表。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.dir = self.root / "daily"

    def path(self, sym: str) -> Path:
        return self.dir / f"{sym}.npy"

    def read(self, sym: str) -> np.ndarray | None:
        try:
            return np.load(self.path(sym))
        except (OSError, ValueError):
            return None

    def last_day(self, sym: str) -> int | None:
        a = self.read(sym)
        return int(a["date"][-1]) if a is not None and a.size else None

    def merge(self, sym: str, new: np.ndarray) -> int:
        """新数据接在缓存后面：缓存里已有的日子以新数据为准（数据源修正了），返回新增天数。"""
        old = self.read(sym)
        if old is not None and old.size and new.size:
            keep = old[old["date"] < new["date"][0]]
            added = int((new["date"] > old["date"][-1]).sum())
            arr = np.concatenate([keep, new])
        else:
            arr, added = (new if new.size else (old if old is not None else new)), int(new.size)
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path(sym).with_suffix(".tmp.npy")
        np.save(tmp, arr)
        os.replace(tmp, self.path(sym))
        return added

    def universe(self) -> list[str]:
        try:
            v = json.loads((self.root / "universe.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [s for s in v if isinstance(s, str) and SYM.match(s)] if isinstance(v, list) else []

    def set_universe(self, syms: list[str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "universe.json").write_text(json.dumps(sorted(set(syms))), encoding="utf-8")


class CacheReader:
    """建库用的读取器（接口同 atlas_core.bars.vipdoc.VipdocReader：root、daily、a_share_symbols）。"""

    def __init__(self, cache: DailyCache):
        self.cache = cache
        self.root = cache.root                # 建库找板块指数时 glob root/sh/lday：缓存里没有，板块为 0

    def daily(self, symbol: str) -> DailyBars:
        a = self.cache.read(symbol)
        if a is None or not a.size:
            raise NotFound(f"数据源没有 {symbol} 的日线", "datasource", symbol=symbol)
        return DailyBars(symbol, a["date"].astype(np.int32), a["open"], a["high"], a["low"], a["close"], a["volume"], a["amount"])

    def a_share_symbols(self) -> list[str]:
        return sorted(s for s in self.cache.universe() if is_a_share(s) and self.cache.path(s).exists())


def sync_daily(ds: Datasources, name: str, cache: DailyCache, start: int, say=None, cancel=None) -> dict:
    """把日线增量同步到本机缓存。每只从缓存的最后一天往后要（没有缓存的从 start 起）；
    一批里数据源整批失败重试一次，再失败就停（抛错，缓存里已经同步的留着，下次接着来）。"""
    say = say or (lambda *_: None)
    uni = ds.call(name, "universe", {}, priority="scheduled")
    if not isinstance(uni, list):
        raise DataError("invalid", "universe 要是代码列表", name)
    syms = sorted({s for s in uni if isinstance(s, str) and SYM.match(s)})
    if "sh000001" not in syms:
        raise DataError("invalid", "数据源的代码列表里没有上证指数 sh000001（交易日历按它定）", name)
    cache.set_universe(syms)
    # 每只从缓存的最后一天起（含：那天要是数据源改过，以新的为准），没有缓存的从 start 起；按起点排好连续切批，
    # 一批用其中最早的起点（多给的日子合并时以新数据为准）
    order = sorted(syms, key=lambda s: (cache.last_day(s) or start, s))
    starts = {s: cache.last_day(s) or start for s in order}
    stat = {"symbols": len(syms), "requested": 0, "added_days": 0, "updated": 0, "errors": {}, "batches": 0}
    for i in range(0, len(order), DAILY_BATCH):
        if cancel and cancel():
            raise DataError("cancelled", "同步被取消", name)
        chunk = order[i:i + DAILY_BATCH]
        st = min(starts[s] for s in chunk)
        raw = None
        for attempt in range(2):
            try:
                raw = ds.call(name, "daily", {"symbols": chunk, "start": int(st)}, priority="scheduled")
                break
            except DataError:
                if attempt:
                    raise
                _time.sleep(2)
        stat["batches"] += 1
        stat["requested"] += len(chunk)
        if not isinstance(raw, dict):
            raise DataError("invalid", "日线要是 {代码: {...}}", name)
        for s in chunk:
            if s not in raw:
                continue
            try:
                arr = to_daily(s, raw[s])
            except DataError as e:
                if len(stat["errors"]) < 50:
                    stat["errors"][s] = e.message
                continue
            arr = arr[arr["date"] >= st]
            if arr.size:
                stat["added_days"] += cache.merge(s, arr)
                stat["updated"] += 1
        say("sync", f"从数据源同步日线 {min(i + DAILY_BATCH, len(order))}/{len(order)}")
    stat["errors_total"] = len(stat["errors"])
    return stat


class MinuteCache:
    """分钟线缓存（K 线页按需刷新；插件子进程算图层时只读缓存）。"""

    FRESH_SECONDS = 60

    def __init__(self, root: Path):
        self.dir = Path(root) / "minute"
        self._lock = threading.Lock()
        self._at: dict[str, float] = {}

    def path(self, sym: str) -> Path:
        return self.dir / f"{sym}.5m.npy"

    def read(self, sym: str) -> np.ndarray | None:
        try:
            return np.load(self.path(sym))
        except (OSError, ValueError):
            return None

    def refresh(self, ds: Datasources, name: str, sym: str, count: int = MINUTE_MAX) -> np.ndarray:
        """取最新的 5 分钟线写进缓存（同一只 60 秒内只取一次）；取不到抛错。"""
        with self._lock:
            fresh = _time.monotonic() - self._at.get(sym, -1e9) < self.FRESH_SECONDS
        if fresh and (a := self.read(sym)) is not None:
            return a
        raw = ds.call(name, "minute", {"symbol": sym, "period": "5m", "count": int(count)})
        arr = to_minute(sym, raw)
        if not arr.size:
            raise NotFound(f"数据源没有 {sym} 的 5 分钟线", name)
        old = self.read(sym)
        if old is not None and old.size:
            arr = np.concatenate([old[old["t"] < arr["t"][0]], arr])[-20000:]
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path(sym).with_suffix(".tmp.npy")
        np.save(tmp, arr)
        os.replace(tmp, self.path(sym))
        with self._lock:
            self._at[sym] = _time.monotonic()
        return arr
