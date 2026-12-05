"""插件契约（需求文档 7.3）：compute(bars, ctx) -> facts。

- 输入 K 线是只读的列式数组；插件拿不到时钟，`ctx.now` 由平台给（回测时是回放时刻）。
- 输出 facts 必须是 JSON 可表示的普通结构；平台用 `canonical_bytes` 序列化后比对、缓存，
  同样的输入必须得到逐字节相同的输出。
- 计量：插件只报告「对哪只股票做了什么」，不自己扣费（3.4.2、7.3）。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Mapping, Protocol

import numpy as np

from ..clock import BEIJING

BAR_FIELDS = ("open", "high", "low", "close", "volume", "amount")


@dataclass(frozen=True)
class Bars:
    """单只股票、单周期的 K 线。t 为每根 K 线结束时刻（北京时间，Unix 秒）。"""

    symbol: str
    period: str
    t: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    amount: np.ndarray

    def __post_init__(self) -> None:
        n = len(self.t)
        for f in ("t",) + BAR_FIELDS:
            a = getattr(self, f)
            if len(a) != n:
                raise ValueError(f"{f} 长度 {len(a)} 与 t 长度 {n} 不一致")
            a.setflags(write=False)          # 插件拿到的是只读数组
        if n > 1 and not np.all(np.diff(self.t) > 0):
            raise ValueError("t 必须严格递增")

    def __len__(self) -> int:
        return len(self.t)

    def head(self, n: int) -> "Bars":
        """前 n 根（逐根截断对比、回放用）。"""
        return Bars(self.symbol, self.period, *(getattr(self, f)[:n] for f in ("t",) + BAR_FIELDS))

    def tail_from(self, i: int) -> "Bars":
        return Bars(self.symbol, self.period, *(getattr(self, f)[i:] for f in ("t",) + BAR_FIELDS))

    def concat(self, more: "Bars") -> "Bars":
        if more.symbol != self.symbol or more.period != self.period:
            raise ValueError("只能拼接同一股票同一周期")
        return Bars(self.symbol, self.period,
                    *(np.concatenate([getattr(self, f), getattr(more, f)]) for f in ("t",) + BAR_FIELDS))

    def datetimes(self) -> list[datetime]:
        return [datetime.fromtimestamp(int(x), BEIJING) for x in self.t]


@dataclass(frozen=True)
class UsageEvent:
    plugin_id: str
    symbol: str
    unit: str
    action: str


class Meter:
    """计量上报：插件只报告，平台按清单里的计量单位去重、计费。失败的运行由平台丢弃不计。"""

    def __init__(self, plugin_id: str = "") -> None:
        self.plugin_id = plugin_id
        self.events: list[UsageEvent] = []

    def report(self, symbol: str, unit: str, action: str = "compute") -> None:
        self.events.append(UsageEvent(self.plugin_id, symbol, unit, action))


@dataclass(frozen=True)
class Context:
    """series：清单 engine.inputs 声明的周期的 K 线（{周期: Bars}，含请求的周期）；没声明时为空。
    state：清单 engine.state: symbol 时，平台替插件保管的「这只股票」的跨轮缓存（可变字典，算完平台存好，
    下次同一只股票再给回来；可能是空的，也可能被清掉）。插件的结果必须与有没有缓存无关（金样测试验证）。
    refs：清单 engine.refs 声明的参照行情（{代码: {周期: Bars}}，不复权）；取不到的不给。
    uses：清单 uses 声明的被依赖插件的对外结果（{插件 id: {周期: facts}}，和 K 线图层拿到的同一份，全站共享缓存）；
    calendar：交易日历（atlas_core.calendar.TradingCalendar），平台给；没有时为 None。"""

    now: datetime
    symbol: str
    period: str
    plugin_id: str = ""
    plugin_version: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)
    meter: Meter = field(default_factory=Meter)
    series: Mapping[str, Any] = field(default_factory=dict)
    state: dict | None = None
    refs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    uses: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    calendar: Any = None
    meta: Mapping[str, Any] = field(default_factory=dict)       # 证券资料（清单 meta: true）
    extras: Mapping[str, Any] = field(default_factory=dict)     # 日线附加列（清单 limits: true）：前收、涨停价、除权日
    products: Mapping[str, Any] = field(default_factory=dict)   # 清单 products 声明的插件定时任务的当前产出目录（只读）

    def __post_init__(self) -> None:
        if self.now.tzinfo is None:
            raise ValueError("ctx.now 必须带时区（北京时间）")


Facts = Any
ComputeFn = Callable[[Bars, Context], Facts]


class Incremental(Protocol):
    """可选的增量接口：update 的结果必须和整段重算一致（7.3）。"""

    def init_state(self, bars: Bars, ctx: Context) -> Any: ...
    def update(self, state: Any, new_bars: Bars, ctx: Context) -> tuple[Any, Facts]: ...


# --------------------------------------------------------------------------- #
# 规范序列化：逐字节比对、结果缓存、金样都用这一份
# --------------------------------------------------------------------------- #
def _plain(x: Any) -> Any:
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, (int, np.integer)) and not isinstance(x, bool):
        return int(x)
    if isinstance(x, (float, np.floating)):
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            raise ValueError("facts 里不能有 NaN/Inf：缺失请用 None 明确表示")
        return v
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, datetime):
        if x.tzinfo is None:
            return x.isoformat()          # 旧代码里的无时区时间按原样保留（约定为北京时间）
        return x.astimezone(BEIJING).isoformat()
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, Mapping):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if isinstance(x, np.ndarray):
        return [_plain(v) for v in x.tolist()]
    raise TypeError(f"facts 里不支持的类型 {type(x).__name__}")


def canonical_bytes(facts: Facts) -> bytes:
    """键排序、无多余空白、UTF-8、浮点用最短往返表示（repr）。"""
    return json.dumps(_plain(facts), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")
