"""报价（接口形状同平台 /api/v1/quotes 和 /stream/quotes，前端共用）。

实时行情（D15）：来源都在用户自己的电脑上跑——通达信本地 TQ、腾讯行情；股海星图平台不给用户传实时行情。
来源、顺序在本机设置里选（config.toml 的 [quotes]）；路由、过期判断用平台的报价底座（sources/，提交 ee590f4）。
装了提供报价的数据源插件（O2 第 3 批）也能排进来（plugin:<插件 id>#<id>，sources/plugin.py 的 PluginQuotes），
插件停用、卸载后自动从路由里拿掉（每次取报价前看一眼已加载的数据源变了没有）。

一只股票的报价怎么定（不拿旧价冒充现价，平台附录 B 第 2 条）：
1. 先问打开的实时来源（按顺序，前一个没给出合格报价的问下一个）；时效合格的就用；
2. 实时来源都没给出合格报价时：
   - 交易时段（集合竞价、盘中、午休、收盘后 1 分钟）：如实报错（stale / source_failed / no_realtime……）；
   - 其余时间：用本地 K 线库最后一天的收盘（flags 带 eod）——但要它就是最近一个交易日的收盘，
     本地数据旧了（通达信没下载最新的盘后数据）报 stale。
交易日历：过去的按本地 K 线库（上证指数的交易日）；之后的按工作日推算，去掉随版本带的休市日（holidays.py）。
节假日表没覆盖到的休市日会被当成交易日：那天的报价会报过期，宁可多报不冒充。

行情轮询线程（替代平台的行情接收进程和 Redis）：只取最近 2 分钟有页面在看的股票；集合竞价、盘中每 3 秒，
其余时间每 30 秒；结果有变化才推给 SSE 连接。
"""
from __future__ import annotations

import asyncio
import threading
import time as _time
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from atlas_core.calendar import TradingCalendar
from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError, NotFound

from .bars import BarService
from .holidays import HOLIDAYS
from .sources.base import AUCTION_OPEN, Quote, session_at
from .sources.plugin import PluginQuotes, parse_name
from .sources.quote_service import QuoteService
from .sources.router import Router
from .sources.tencent import TencentQuotes
from .sources.tq import TqQuotes, tq_status

SOURCE = "tdx-local"
CLOSE_AT = time(15, 0)
LIVE_PHASES = ("auction", "live", "closing")
BUSY_PHASES = ("auction", "live", "break", "closing")    # 这些时段里本地收盘价都不是现价
EXTEND_DAYS = 14                 # 交易日历往后按工作日推几天
WANT_TTL = 120                   # 页面登记一次「我在看」管 120 秒
MAX_AGE = 30.0                   # 盘中报价的来源时钟最多落后 30 秒
LIVE_INTERVAL, IDLE_INTERVAL = 3.0, 30.0
TITLES = {"tq": "通达信本地 TQ", "tencent": "腾讯行情"}


def live_calendar(panel_cal: TradingCalendar | None, today: date) -> TradingCalendar:
    """本地 K 线库的交易日 + 之后到 today+EXTEND_DAYS 按工作日推算（去掉 HOLIDAYS）。"""
    days = set(panel_cal.open_days) if panel_cal else set()
    start = panel_cal.known_to + timedelta(days=1) if panel_cal and panel_cal.known_to else today - timedelta(days=30)
    end = today + timedelta(days=EXTEND_DAYS)
    d = start
    while d <= end:
        if d.weekday() < 5 and d not in HOLIDAYS:
            days.add(d)
        d += timedelta(days=1)
    return TradingCalendar(days, panel_cal.known_from if panel_cal and panel_cal.known_from else start, max(end, start))


def next_open(cal: TradingCalendar, day: date) -> datetime | None:
    d = day + timedelta(days=1)
    for _ in range(30):
        t = cal.is_trading(d)
        if t is None:
            return None
        if t:
            return datetime.combine(d, AUCTION_OPEN, BEIJING)
        d += timedelta(days=1)
    return None


def valid_until(q: Quote, now: datetime, cal: TradingCalendar) -> float:
    """同平台行情接收进程：盘中按来源时钟 + 30 秒；午休到 13:00；收盘后到下一个交易日的集合竞价。"""
    if q.phase in ("live", "auction"):
        return q.source_at.timestamp() + MAX_AGE
    if q.phase == "break":
        return datetime.combine(q.source_at.date(), time(13, 0), BEIJING).timestamp() + 5
    nxt = next_open(cal, q.source_at.astimezone(BEIJING).date())
    return nxt.timestamp() if nxt else now.timestamp() + 60


def _err_item(s: str, code: str, message: str, source: str, evidence: dict | None = None) -> dict:
    e = {"code": code, "message": message, "source": source}
    if evidence:
        e["evidence"] = evidence
    return {"s": s, "error": e}


class EodQuotes:
    """本地 K 线库最后一天的收盘价，以及它此刻算不算现价。"""

    def __init__(self, bars: BarService):
        self.bars = bars

    def _bars(self, symbol: str):
        try:
            b, _ = self.bars.daily_bars(symbol, "qfq")    # 前复权：最后一根等于原始价，前一根已按除权调整 → 涨跌幅正确
        except (NotFound, DataError):
            raise
        except Exception:  # noqa: BLE001  没有除权数据时只能不复权
            b, _ = self.bars.daily_bars(symbol, "none")
        if len(b.t) == 0:
            raise NotFound(f"{symbol} 没有日线", SOURCE)
        return b

    def get(self, symbols: list[str], now: datetime, cal: TradingCalendar, names: dict) -> dict[str, dict]:
        sess = session_at(now, cal)
        busy = sess.phase in BUSY_PHASES
        out: dict[str, dict] = {}
        for s in symbols:
            try:
                b = self._bars(s)
            except NotFound as e:
                out[s] = _err_item(s, "not_found", e.message or "本地 K 线库里没有这只", SOURCE)
                continue
            except DataError as e:
                out[s] = _err_item(s, e.code, e.message, SOURCE, e.evidence)
                continue
            except Exception as e:  # noqa: BLE001
                out[s] = _err_item(s, "source_failed", "读本地 K 线库失败", SOURCE, {"error": type(e).__name__})
                continue
            i = len(b.t) - 1
            day = datetime.fromtimestamp(int(b.t[i]), BEIJING).date()
            close = float(np.round(b.close[i], 4))
            prev = float(np.round(b.close[i - 1], 4)) if i >= 1 else None
            ev = {"day": day.isoformat(), "close": close, "prev_close": prev,
                  "phase": sess.phase if busy else "closed"}
            if busy:
                out[s] = _err_item(s, "no_realtime", f"本地只有收盘数据（到 {day:%m-%d}），交易时段没有实时报价", SOURCE, ev)
                continue
            if sess.session_day and day < sess.session_day:
                out[s] = _err_item(s, "stale", f"本地数据只到 {day:%m-%d}：在通达信里下载盘后数据，再重新建库", SOURCE, ev)
                continue
            nxt = next_open(cal, day)
            out[s] = {"s": s, "price": close, "prev_close": prev,
                      "open": float(np.round(b.open[i], 4)), "high": float(np.round(b.high[i], 4)),
                      "low": float(np.round(b.low[i], 4)), "volume": float(b.volume[i]), "amount": float(b.amount[i]),
                      "chg_pct": round((close / prev - 1) * 100, 3) if prev else None,
                      "bid": [], "ask": [], "name": names.get(s, ""), "phase": "closed", "flags": ["eod"],
                      "source": SOURCE, "upstream": "",
                      "source_at": datetime.combine(day, CLOSE_AT, BEIJING).isoformat(timespec="seconds"),
                      "fetched_at": now.isoformat(timespec="seconds"),
                      **({"valid_until": round(nxt.timestamp(), 3)} if nxt else {})}
        return out


class QuoteHub:
    def __init__(self, bars: BarService, clock: MarketClock, names=None, cfg=None, log_dir: Path | None = None,
                 components: list | None = None, datasources=None):
        self.bars, self.clock = bars, clock
        self.datasources = datasources                # 插件数据源（sources.plugin.Datasources）
        self._ds_key = None
        self.names = names or (lambda syms: {})
        self.cfg = cfg
        self.log_dir = log_dir
        self.eod = EodQuotes(bars)
        self._fixed = components                      # 测试注入
        self.router: Router | None = None
        self.svc: QuoteService | None = None
        self._cal_key = None
        self._cal: TradingCalendar | None = None
        self._want: dict[str, float] = {}
        self._last: dict[str, tuple] = {}
        self._subs: list = []                         # [(loop, queue, set(symbols))]
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_tick: dict = {}
        self.configure()

    # ---------------------------------------------------------------- 来源
    def _plugin_quotes(self) -> dict:
        """{来源名: 标题}：已加载、提供报价的插件数据源。"""
        if self.datasources is None:
            return {}
        try:
            specs = self.datasources.specs()
        except Exception:  # noqa: BLE001  插件管理器出错不影响内置来源
            return {}
        return {n: f"{info.name} · {d.get('title')}" for n, (info, d) in specs.items() if "quotes" in (d.get("serves") or ())}

    def _check_plugins(self) -> None:
        if self.datasources is None or self._fixed is not None:
            return
        key = tuple(sorted(self._plugin_quotes()))
        if key != self._ds_key:
            self.configure()

    def configure(self) -> None:
        """按设置重建来源和路由（改了来源、通达信目录之后调用）。"""
        old = self.router
        self._ds_key = tuple(sorted(self._plugin_quotes()))
        comps = self._fixed if self._fixed is not None else self._components()
        if comps:
            self.router = Router(comps, self.calendar(), clock=self.clock, policy={"quote": [c.name for c in comps],
                                                                                   "index": [c.name for c in comps]},
                                 max_age=MAX_AGE)
            self.svc = QuoteService(self.router)
        else:
            self.router, self.svc = None, None
        self._last.clear()
        if old is not None:
            for c in old.components.values():
                if hasattr(c, "close") and (self.router is None or c not in self.router.components.values()):
                    c.close()

    def _components(self) -> list:
        if self.cfg is None:
            return []
        q, root = self.cfg.quotes, self.cfg.data.tdx_root
        out = []
        for name in q.sources:
            if name == "tq" and tq_status(root, q.tq_anchor)["enabled"]:
                out.append(TqQuotes(tdx_root=root, anchor=q.tq_anchor, clock=self.clock,
                                    log_path=(self.log_dir / "tq-worker.log") if self.log_dir else None,
                                    known=(lambda syms: set(self.names(syms))) if self.names else None,
                                    phase_of=lambda: session_at(self.clock.now(), self.calendar()).phase))
            elif name == "tencent":
                out.append(TencentQuotes(clock=self.clock))
            elif parse_name(name) and name in self._ds_key:
                out.append(PluginQuotes(name=name, ds=self.datasources, clock=self.clock))
        return out

    def sources(self) -> list[dict]:
        """本机设置页用：每个内置来源开没开、能不能用、调用统计。"""
        stats = self.router.stats() if self.router else {}
        q = self.cfg.quotes if self.cfg else None
        out = []
        on = list(q.sources) if q else []
        titles = {**TITLES, **self._plugin_quotes()}
        for name in sorted(titles, key=lambda n: (on.index(n) if n in on else len(on), n != "tq", n)):   # 打开的按先后顺序在前
            st = {"name": name, "title": titles[name], "on": bool(q and name in q.sources), "active": name in stats,
                  "plugin": bool(parse_name(name))}
            if name == "tq":
                st.update(tq_status(self.cfg.data.tdx_root if self.cfg else "", q.tq_anchor if q else ""))
            else:
                st.update(available=True, message="")
            if name in stats:
                st["stats"] = stats[name]
            out.append(st)
        return out

    def health(self, name: str) -> dict:
        comps = self.router.components if self.router else {}
        c = comps.get(name)
        if c is None:
            return {"ok": False, "error": "not_active", "message": "这个来源没打开或还不能用"}
        return c.health().to_dict()

    # ---------------------------------------------------------------- 日历
    def calendar(self) -> TradingCalendar:
        today = self.clock.now().date()
        try:
            p = self.bars.panel()
            pc, ver = self.bars.calendar(p), p.version
        except Exception:  # noqa: BLE001  还没建库
            pc, ver = None, None
        key = (ver, today)
        if key != self._cal_key:
            self._cal, self._cal_key = live_calendar(pc, today), key
            if self.router is not None:
                self.router.calendar = self._cal
        return self._cal

    # ---------------------------------------------------------------- 取报价
    def evaluate(self, symbols: list[str]) -> dict[str, dict]:
        """每只一个结果：报价（带 valid_until）或 {"s", "error"}。"""
        self._check_plugins()
        now = self.clock.now()
        cal = self.calendar()
        names = self.names(symbols)
        sess = session_at(now, cal)
        eod = self.eod.get(symbols, now, cal, names)
        if self.svc is None:
            return eod
        live = self.svc.get(symbols)
        out: dict[str, dict] = {}
        for s in symbols:
            v = live.get(s)
            if isinstance(v, Quote):
                if not v.name and names.get(s):
                    v = replace(v, name=names[s])
                out[s] = {**v.to_dict(), "valid_until": round(valid_until(v, now, cal), 3)}
            elif isinstance(v, DataError) and v.code == "no_trade":
                out[s] = {"s": s, "error": v.to_dict()}       # 时效合格的「今天还没成交」是确定的结论
            elif sess.phase in BUSY_PHASES:
                e = v.to_dict() if isinstance(v, DataError) else {"code": "missing", "message": "没有取到报价"}
                if "error" in eod[s] and eod[s]["error"].get("evidence"):
                    e.setdefault("evidence", {}).setdefault("eod", eod[s]["error"]["evidence"])
                out[s] = {"s": s, "error": e}
            else:
                out[s] = eod[s]                               # 收盘后、休市：实时来源没给合格的，用本地收盘（它自己判断旧不旧）
        return out

    def snapshot(self, symbols: list[str]) -> tuple[dict, dict]:
        self.want(symbols)
        data, errors = {}, {}
        for s, it in self.evaluate(symbols).items():
            if "error" in it:
                errors[s] = it["error"]
            else:
                data[s] = it
        return data, errors

    # ---------------------------------------------------------------- 轮询与推送
    def want(self, symbols) -> None:
        until = _time.monotonic() + WANT_TTL
        with self._lock:
            fresh = [s for s in symbols if s not in self._want]
            for s in symbols:
                self._want[s] = until
        if fresh:
            self._wake.set()

    def wanted(self) -> list[str]:
        now = _time.monotonic()
        with self._lock:
            for s in [s for s, t in self._want.items() if t < now]:
                del self._want[s]
                self._last.pop(s, None)
            return list(self._want)

    def tick(self) -> dict:
        t0 = _time.perf_counter()
        syms = self.wanted()
        items = self.evaluate(syms) if syms else {}
        changed = []
        for s, it in items.items():
            e = it.get("error")
            fp = (("e", e.get("code")) if e else
                  ("q", it["price"], it["volume"], it["phase"], it["source"], int((it.get("valid_until") or 0) // 15)))
            if self._last.get(s) != fp:
                self._last[s] = fp
                changed.append(it)
        if changed:
            self.publish(changed)
        sess = session_at(self.clock.now(), self.calendar())
        self.last_tick = {"at": self.clock.now().isoformat(timespec="seconds"), "phase": sess.phase,
                          "wanted": len(syms), "changed": len(changed),
                          "errors": sum("error" in it for it in items.values()),
                          "ms": round((_time.perf_counter() - t0) * 1000, 1)}
        return self.last_tick

    def interval(self) -> float:
        return LIVE_INTERVAL if session_at(self.clock.now(), self.calendar()).phase in LIVE_PHASES else IDLE_INTERVAL

    def _run(self) -> None:
        while not self._stop.is_set():
            started = _time.monotonic()
            try:
                self.tick()
            except Exception:  # noqa: BLE001  一轮出错不让线程退出，下一轮继续
                pass
            try:
                iv = self.interval()
            except Exception:  # noqa: BLE001
                iv = IDLE_INTERVAL
            self._wake.wait(max(0.2, iv - (_time.monotonic() - started)))
            self._wake.clear()

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="atlas-quotes", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        if self.router is not None:
            for c in self.router.components.values():
                if hasattr(c, "close"):
                    c.close()

    def subscribe(self, loop: asyncio.AbstractEventLoop, symbols: list[str]) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subs.append((loop, q, set(symbols)))
        self.want(symbols)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = [x for x in self._subs if x[1] is not q]

    def publish(self, items: list[dict]) -> None:
        with self._lock:
            subs = list(self._subs)
        for loop, q, syms in subs:
            for it in items:
                if it["s"] in syms:
                    try:
                        loop.call_soon_threadsafe(_put, q, it)
                    except RuntimeError:                       # 事件循环已关
                        pass


def _put(q: asyncio.Queue, it: dict) -> None:
    try:
        q.put_nowait(it)
    except asyncio.QueueFull:                                   # 连接太慢：丢掉，客户端重连时会拿到全量
        pass
