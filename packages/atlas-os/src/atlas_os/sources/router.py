"""来源：平台 atlas_platform/sources/router.py（提交 ee590f4）；改了一处：来源顺序完全按用户的设置，不再强制把 TQ 排最后（平台那条规则是为了让 TQ 优先给旧系统用；开源版的 TQ 是用户自己的通达信）。O3 时收回 atlas-core，两边共用一份。

数据源路由（需求文档第 14 节、附录 B 第 11 条）。

- 每类数据项按设置排好来源顺序；
- 前一个来源没给出合格结果的证券，交给下一个来源；只有合格（时效通过）的才算拿到；
- 某个来源整批失败（连不上、超时、格式错）就进入退避：1、2、4……最长 60 秒内跳过它；
- 退避期内没人能给的证券返回 backoff 错误（不是 failed），调用方放回队列稍后再取；
- 每个来源记调用次数、失败、延迟（p50/p95），给容量监控看板用。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from atlas_core.calendar import TradingCalendar
from atlas_core.clock import MarketClock
from atlas_core.errors import DataError

from .base import Component, Quote, assess

DEFAULT_POLICY = {
    "quote": ["tq", "tencent"],
    "index": ["tq", "tencent"],
}


@dataclass
class _Backoff:
    fails: int = 0
    until: float = 0.0


@dataclass
class _Stat:
    calls: int = 0
    failures: int = 0
    symbols: int = 0
    accepted: int = 0
    rejected: dict = field(default_factory=lambda: defaultdict(int))
    lat: deque = field(default_factory=lambda: deque(maxlen=500))
    last_error: str = ""
    last_ok: float = 0.0


def _pct(xs, p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(p * len(s)))], 1)


class Router:
    def __init__(self, components: list[Component], calendar: TradingCalendar, *, clock: MarketClock | None = None,
                 policy: dict[str, list[str]] | None = None, max_age: float = 30.0, max_backoff: float = 60.0,
                 monotonic=time.monotonic, sleep=time.sleep):
        self.components = {c.name: c for c in components}
        self.calendar = calendar
        self.clock = clock or MarketClock()
        self.policy = policy or DEFAULT_POLICY
        self.max_age = max_age
        self.max_backoff = max_backoff
        self._mono = monotonic
        self._sleep = sleep
        self._backoff: dict[str, _Backoff] = defaultdict(_Backoff)
        self._last_call: dict[str, float] = {}
        self._stats: dict[str, _Stat] = defaultdict(_Stat)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    # ------------------------------------------------------------------ 顺序
    def order(self, item: str) -> list[Component]:
        names = self.policy.get(item) or list(self.components)
        comps = [self.components[n] for n in names if n in self.components and item in self.components[n].provides]
        return comps

    def in_backoff(self, name: str) -> float:
        """还要退避几秒（0 表示可用）。"""
        return max(0.0, self._backoff[name].until - self._mono())

    def _fail(self, name: str, err: str) -> None:
        b = self._backoff[name]
        b.fails += 1
        b.until = self._mono() + min(self.max_backoff, 2 ** (b.fails - 1))
        st = self._stats[name]
        st.failures += 1
        st.last_error = err

    def _ok(self, name: str) -> None:
        self._backoff[name] = _Backoff()
        self._stats[name].last_ok = time.time()

    # ------------------------------------------------------------------ 取报价
    def quotes(self, symbols: list[str], item: str = "quote") -> dict[str, Quote | DataError]:
        remaining = list(dict.fromkeys(symbols))
        result: dict[str, Quote | DataError] = {}
        tried: dict[str, list] = defaultdict(list)
        backoff_wait: list[float] = []
        for comp in self.order(item):
            if not remaining:
                break
            wait = self.in_backoff(comp.name)
            if wait > 0:
                backoff_wait.append(wait)
                for s in remaining:
                    tried[s].append({"source": comp.name, "code": "backoff", "retry_after": round(wait, 1)})
                continue
            got = self._call(comp, remaining)
            if isinstance(got, DataError):
                for s in remaining:
                    tried[s].append({"source": comp.name, "code": got.code})
                continue
            now = self.clock.now()
            st = self._stats[comp.name]
            left = []
            for s in remaining:
                v = got.get(s)
                if isinstance(v, Quote):
                    v = assess(v, now, self.calendar, self.max_age)
                if isinstance(v, Quote) or (isinstance(v, DataError) and v.code == "no_trade"):
                    result[s] = v                # 时效合格的「今天没成交」也是确定的结论，不再问下一个来源
                    st.accepted += 1
                else:
                    code = v.code if isinstance(v, DataError) else "missing"
                    st.rejected[code] += 1
                    tried[s].append({"source": comp.name, "code": code,
                                     **({"source_at": v.evidence.get("source_at")}
                                        if isinstance(v, DataError) and v.evidence.get("source_at") else {})})
                    left.append(s)
            remaining = left
        for s in remaining:
            att = tried[s]
            codes = {a["code"] for a in att}
            if not att:
                result[s] = DataError("no_source", f"没有能提供 {item} 的数据源", "router")
            elif codes == {"backoff"}:
                result[s] = DataError("backoff", "数据源都在退避期，稍后重试", "router",
                                      {"attempts": att, "retry_after": round(min(backoff_wait), 1)})
            else:
                code = "stale" if "stale" in codes else "source_failed"
                result[s] = DataError(code, "所有数据源都没有给出合格的报价", "router", {"attempts": att})
        return result

    def _call(self, comp: Component, symbols: list[str]) -> dict | DataError:
        out: dict = {}
        with self._locks[comp.name]:                     # 同一来源串行，并守住最小间隔（保护生产服务）
            for i in range(0, len(symbols), comp.max_batch):
                chunk = symbols[i:i + comp.max_batch]
                gap = comp.min_interval - (self._mono() - self._last_call.get(comp.name, -1e9))
                if gap > 0:
                    self._sleep(gap)
                st = self._stats[comp.name]
                st.calls += 1
                st.symbols += len(chunk)
                t0 = time.perf_counter()
                try:
                    part = comp.fetch_quotes(chunk)
                except DataError as e:
                    self._last_call[comp.name] = self._mono()
                    self._fail(comp.name, e.message)
                    return e
                except Exception as e:  # noqa: BLE001  组件自身的 bug 也按来源失败处理，不让整条链挂掉
                    self._last_call[comp.name] = self._mono()
                    self._fail(comp.name, type(e).__name__)
                    return DataError("source_failed", f"{comp.name} 异常：{type(e).__name__}", comp.name)
                self._last_call[comp.name] = self._mono()
                st.lat.append((time.perf_counter() - t0) * 1000)
                out.update(part)
            self._ok(comp.name)
        return out

    # ------------------------------------------------------------------ 统计
    def stats(self) -> dict:
        out = {}
        for name in self.components:
            st = self._stats[name]
            out[name] = {"calls": st.calls, "failures": st.failures, "symbols": st.symbols, "accepted": st.accepted,
                         "rejected": dict(st.rejected), "p50_ms": _pct(st.lat, 0.5), "p95_ms": _pct(st.lat, 0.95),
                         "backoff_s": round(self.in_backoff(name), 1), "last_error": st.last_error,
                         "last_ok": st.last_ok, "uses_tq": self.components[name].uses_tq}
        return out
