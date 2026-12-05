"""来源：平台 atlas_platform/sources/base.py（提交 ee590f4），原样照搬。O3 时收回 atlas-core，两边共用一份。

数据源组件契约（需求文档 7.3「数据源组件」、第 14 节、附录 B 第 2、9、11 条）。

- 每个组件声明能提供哪些数据项（16 类之一）、是否依赖 TQ；
- 失败只返回结构化错误（DataError），不返回零值、占位，也不拿缓存冒充实时；
- 报价必须带**来源时钟**（行情源自己报的时刻，不是抓取时刻）；没有可验证来源时钟的报价一律不用；
- 时效由平台统一判定（assess），组件只负责如实转述来源给的数据和时钟。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta

from atlas_core.calendar import TradingCalendar
from atlas_core.clock import BEIJING
from atlas_core.errors import DataError

# 16 类数据项（需求文档 7.1 数据源一行）
DATA_ITEMS = ("quote", "index", "orderbook", "security", "valuation", "sector", "kline", "breadth",
              "limit", "fund", "news", "finance", "announcement", "dragon_tiger", "calendar", "overseas")

AUCTION_OPEN = time(9, 15)
OPEN = time(9, 30)
NOON = (time(11, 30), time(13, 0))
CLOSE = time(15, 0)
CLOSE_SETTLE = timedelta(seconds=60)   # 15:00 后 1 分钟内的报价可能还不是最终收盘价，按盘中规则看时效


@dataclass(frozen=True)
class Quote:
    """一只证券的一次报价。价格单位元；volume 单位股；amount 单位元。"""

    symbol: str                 # sh600519
    price: float
    prev_close: float
    open: float
    high: float
    low: float
    volume: float
    amount: float
    source: str                 # 组件名，例如 tdxapi / tencent / tq
    source_at: datetime         # 来源时钟（北京时间）
    fetched_at: datetime        # 我方拿到的时刻（北京时间）
    upstream: str = ""          # 组件背后实际的行情源（例如 TDXAPI 内部走的 eltdx）
    bid: tuple = ()             # ((价, 股), ...) 最多 5 档
    ask: tuple = ()
    phase: str = ""             # 平台判定后填：live / auction / break / closed
    name: str = ""
    flags: tuple = ()           # 质量标注，例如 volume_unit_corrected

    def to_dict(self) -> dict:
        return {"s": self.symbol, "price": self.price, "prev_close": self.prev_close, "open": self.open,
                "high": self.high, "low": self.low, "volume": self.volume, "amount": self.amount,
                "chg_pct": round((self.price / self.prev_close - 1) * 100, 3) if self.prev_close else None,
                "bid": [list(x) for x in self.bid], "ask": [list(x) for x in self.ask], "name": self.name,
                "phase": self.phase, "flags": list(self.flags),
                # 证据契约：来源与取数时刻（第 14 节）
                "source": self.source, "upstream": self.upstream,
                "source_at": self.source_at.isoformat(timespec="seconds"),
                "fetched_at": self.fetched_at.isoformat(timespec="seconds")}


def valid_ohlc(o: float, h: float, l: float, c: float) -> bool:
    return min(o, h, l, c) > 0 and h >= max(o, l, c) - 1e-9 and l <= min(o, h, c) + 1e-9


def is_index(symbol: str) -> bool:
    """指数代码：上证 000xxx、深证 399xxx、北证 899xxx。"""
    return (symbol.startswith("sh000") or symbol.startswith("sz399") or symbol.startswith("bj899")
            or symbol.startswith("sh880"))


def volume_in_shares(symbol: str, raw: float, amount: float, low: float, high: float,
                     declared: float = 100.0) -> tuple[float, bool] | None:
    """把来源的成交量换成「股」，并用「成交额 ÷ 成交量 落在当天最低到最高价之间」核对单位。

    2026-11-21 实测：腾讯（以及经 TDXAPI 转发的腾讯）对科创板给的是「股」，却和其他板块一样标作「手」。
    标称单位核对不上、另一种单位核对得上的，改用后者并返回 True（调用方标注）；两种都对不上返回 None。
    指数的点位和成交额没有这种关系，不核对。
    """
    if is_index(symbol) or raw <= 0 or amount <= 0:
        return raw * declared, False
    for mult in (declared, 1.0 if declared != 1.0 else 100.0):
        avg = amount / (raw * mult)
        if low * 0.97 <= avg <= high * 1.03:
            return raw * mult, mult != declared
    return None


@dataclass
class Component:
    """数据源组件基类。子类实现 fetch_quotes / health。"""

    name: str = ""
    provides: frozenset = frozenset()
    uses_tq: bool = False                # 平台：依赖 TQ 的组件排最后；开源版不用这条（顺序由用户定）
    max_batch: int = 500                 # 单次请求最多几只
    min_interval: float = 0.0            # 两次请求之间至少隔几秒（保护生产服务，16.4）

    def fetch_quotes(self, symbols: list[str]) -> dict[str, Quote | DataError]:
        raise NotImplementedError

    def health(self) -> dict:
        raise NotImplementedError


@dataclass(frozen=True)
class Session:
    """某个时刻对应的市场状态。"""

    phase: str            # pre / auction / live / break / closing / closed / calendar_unknown
    session_day: object   # 要求的报价所属交易日（date）；calendar_unknown 时为 None


def session_at(now: datetime, cal: TradingCalendar) -> Session:
    now = now.astimezone(BEIJING)
    d, t = now.date(), now.time()
    trading = cal.is_trading(d)
    if trading is None:
        return Session("calendar_unknown", None)
    if trading and t >= AUCTION_OPEN:
        if t < OPEN:
            return Session("auction", d)
        if NOON[0] <= t < NOON[1]:
            return Session("break", d)
        if t < CLOSE:
            return Session("live", d)
        if now < datetime.combine(d, CLOSE, BEIJING) + CLOSE_SETTLE:
            return Session("closing", d)
        return Session("closed", d)
    prev = cal.prev_trading(d)
    return Session("closed", prev) if prev else Session("calendar_unknown", None)


def assess(q: Quote, now: datetime, cal: TradingCalendar, max_age: float = 30.0) -> Quote | DataError:
    """按当前市场状态判断这条报价能不能用。能用返回带 phase 的报价，不能用返回结构化错误。

    - 盘中、集合竞价、收盘后 1 分钟内：来源时钟必须是今天，且不超过 max_age 秒；
    - 午休：来源时钟是今天 11:30 及以后；
    - 收盘后、非交易日、开盘前：来源时钟必须是最近一个交易日 15:00 及以后（即当天的收盘报价）。
    """
    now = now.astimezone(BEIJING)
    sa = q.source_at.astimezone(BEIJING)
    ev = {"source": q.source, "source_at": sa.isoformat(timespec="seconds"), "now": now.isoformat(timespec="seconds")}
    if sa > now + timedelta(seconds=2):
        return DataError("invalid", "来源时钟在未来", q.source, ev)
    s = session_at(now, cal)
    if s.phase == "calendar_unknown":
        return DataError("calendar_unknown", "交易日历未覆盖今天，不能判断报价是否过期", q.source, ev)
    # 先看时效：过期的报价连「停牌」这个结论也不能用
    if s.phase in ("auction", "live", "closing"):
        age = (now - sa).total_seconds()
        if sa.date() != s.session_day or age > max_age:
            return DataError("stale", f"报价已过期（{age:.0f} 秒前）", q.source, {**ev, "age_s": round(age, 1)})
        phase = "auction" if s.phase == "auction" else "live"
    elif s.phase == "break":
        if sa.date() != s.session_day or sa.time() < time(11, 29, 50):
            return DataError("stale", "午休时拿到的不是上午收盘的报价", q.source, ev)
        phase = "break"
    else:
        if sa.date() != s.session_day or sa.time() < CLOSE:
            return DataError("stale", f"不是 {s.session_day} 的收盘报价", q.source, ev)
        phase = "closed"
    if q.open <= 0 and q.volume <= 0 and q.prev_close > 0:
        # 停牌，或集合竞价还没成交：如实报「今天还没有成交」，不拿昨收充当现价
        return DataError("no_trade", "今天还没有成交（停牌或尚未开盘）", q.source, {**ev, "phase": phase})
    if not valid_ohlc(q.open, q.high, q.low, q.price) or q.prev_close <= 0:
        return DataError("invalid", "报价的开高低收不合理", q.source, ev)
    return replace(q, phase=phase)


@dataclass
class Health:
    ok: bool
    latency_ms: float | None = None
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "latency_ms": self.latency_ms, **self.detail}
