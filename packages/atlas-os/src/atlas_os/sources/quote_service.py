"""来源：平台 atlas_platform/sources/quote_service.py（提交 ee590f4），原样照搬。O3 时收回 atlas-core，两边共用一份。

报价合并（需求文档第 14 节「报价合并」、15.5 第 1 条）：全站共用报价，同一时刻同一只股票只取一次。

- 短缓存：同一只股票 ttl 秒内（默认 2 秒）直接用上次的结果；
- 单飞：同一只股票正在取时，后来的请求等同一次结果，不再发请求；
- 批量：一次请求里没命中的证券合成一批交给路由（路由再按来源的批量上限切分）；
- 错误也短暂缓存（默认 1 秒），避免来源出问题时被并发请求反复打；
- 缓存只在 ttl 内有效，过了就重新取，绝不拿旧报价冒充实时（附录 B 第 2 条）。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import Future

from atlas_core.errors import DataError

from .base import Quote
from .router import Router


class QuoteService:
    def __init__(self, router: Router, ttl: float = 2.0, err_ttl: float = 1.0, monotonic=time.monotonic):
        self.router = router
        self.ttl, self.err_ttl = ttl, err_ttl
        self._mono = monotonic
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Quote | DataError]] = {}
        self._inflight: dict[str, Future] = {}
        self.counters = {"requested": 0, "cache_hit": 0, "coalesced": 0, "fetched": 0, "batches": 0}

    def get(self, symbols: list[str], timeout: float = 10.0) -> dict[str, Quote | DataError]:
        symbols = list(dict.fromkeys(symbols))
        out: dict[str, Quote | DataError] = {}
        wait: dict[str, Future] = {}
        mine: dict[str, Future] = {}
        now = self._mono()
        with self._lock:
            self.counters["requested"] += len(symbols)
            for s in symbols:
                hit = self._cache.get(s)
                if hit and now - hit[0] <= (self.ttl if isinstance(hit[1], Quote) else self.err_ttl):
                    out[s] = hit[1]
                    self.counters["cache_hit"] += 1
                elif s in self._inflight:
                    wait[s] = self._inflight[s]
                    self.counters["coalesced"] += 1
                else:
                    f: Future = Future()
                    self._inflight[s] = mine[s] = f
        if mine:
            self._fetch(mine)
        for s, f in {**mine, **wait}.items():
            try:
                out[s] = f.result(timeout)
            except TimeoutError:
                out[s] = DataError("timeout", "等待报价超时", "quote_service")
        return out

    def _fetch(self, mine: dict[str, Future]) -> None:
        syms = list(mine)
        try:
            res = self.router.quotes(syms)
        except Exception as e:  # noqa: BLE001  路由本身出错：每只都给结构化错误，不让等待者永远挂着
            res = {s: DataError("source_failed", f"路由异常：{type(e).__name__}", "quote_service") for s in syms}
        t = self._mono()
        with self._lock:
            self.counters["batches"] += 1
            self.counters["fetched"] += len(syms)
            for s in syms:
                v = res.get(s) or DataError("missing", "路由没有返回结果", "quote_service")
                if not (isinstance(v, DataError) and v.code == "backoff"):   # 退避结果不缓存，下一轮直接重排
                    self._cache[s] = (t, v)
                self._inflight.pop(s, None)
                mine[s].set_result(v)
            if len(self._cache) > 20_000:                                   # 粗清理：丢掉过期的
                cut = t - max(self.ttl, self.err_ttl)
                self._cache = {k: v for k, v in self._cache.items() if v[0] >= cut}
