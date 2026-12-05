"""来源：平台 atlas_platform/compute/pool.py（提交 c8adc66）；改了四处：工作进程用开源版的任务表（compute/tasks.py；
init 里的 _tasks 可以换成别的任务表模块，插件子进程用 atlas_os.plugins.worker）、低于正常的优先级（用户自己的电脑，计算不和前台抢）、
Windows 上不装 psutil 也能读私有内存。O3 时收回 atlas-core，两边共用一份。

计算进程池（需求文档 6.2、15.5 第 6 条、8.5 可观测）。

- 进程数可配置；每个工作进程各自内存映射同一份面板库（操作系统共享页缓存，不重复占内存）。
- 分队列：交互请求 > 定时任务 > 回测 > 离线预算；同一优先级先来先做。
- 配额：每个用户、每个插件同时最多占几个进程，一个重插件或一个用户拖不慢所有人。
- 超时：单个任务超时就终止它所在的进程并重启，任务返回结构化错误 timeout；进程崩溃同样自动重启。
- 单飞与结果共享：带 cache_key 的任务，同一个 key 正在算时后来的直接等同一个结果；算完放进结果缓存（全站共享）。
- 统计：按插件累计次数、失败、超时、CPU 秒数（定价参考、异常插件下线）。

只做「调度与隔离」，计算内容由 TASKS 注册表决定（见 tasks.py）。
- 结果缓存两级：进程内存（LRU）→ result_store（Redis，跨进程、跨网关共享；可选）。
  2026-12-02 改（常驻 4.6 GB）：网关提交前已经先查 Redis，进程内存这一级只是补漏——改成限条数、限单条和总字节、
  带过期（跟着请求的 ttl，最多 cache_ttl）；结果存 Redis 的过期也跟着请求的 ttl（插件数据、分钟线的键一个时间片就换）。
- 保护开关（16.4）：paused() 返回真时，回测和离线任务留在队列里不派发，交互和定时任务照常。
- 全市场任务限流（2026-12-02）：选股一组、回测一组，每组同时最多 heavy_quota 个（默认 1），其余排队；
  两组分开是因为回测要十几分钟，和选股抢一个名额的话网关那边等选股的请求会超时。
- 计算进程换新（2026-12-02）：私有内存超过 worker_max_bytes 或做满 worker_max_tasks 个任务，空下来时换一个新进程
  （Python 的内存碎片、插件跨轮缓存只增不还）。
"""
from __future__ import annotations

import heapq
import itertools
import logging
import multiprocessing as mp
import os
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, field
from multiprocessing.connection import wait

PRIORITY = {"interactive": 0, "scheduled": 1, "backtest": 2, "offline": 3}
# 全市场任务：任务种类 → 限流组
HEAVY_KINDS = {"formula.screen": "screen", "plugin.screen": "screen",
               "backtest.run": "backtest", "work.check": "backtest", "strategy.record": "backtest"}
_MISS = object()
log = logging.getLogger("atlas.compute")


class TaskError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(order=True)
class _Item:
    prio: int
    seq: int
    kind: str = field(compare=False)
    payload: dict = field(compare=False)
    user: str = field(compare=False)
    plugin: str = field(compare=False)
    timeout: float = field(compare=False)
    cache_key: str | None = field(compare=False)
    futures: list = field(compare=False, default_factory=list)
    queued_at: float = field(compare=False, default=0.0)
    affinity: str | None = field(compare=False, default=None)
    ttl: float | None = field(compare=False, default=None)


def _private_bytes() -> int:
    """本进程的私有内存（Windows 的 private bytes；别的系统用 RSS）；取不到给 0。"""
    try:
        import psutil
        mi = psutil.Process().memory_info()
        return int(getattr(mi, "private", 0) or mi.rss)
    except Exception:  # noqa: BLE001
        pass
    if os.name != "nt":
        return 0
    try:                                       # 开源版：没有 psutil 时用 Windows 接口（PROCESS_MEMORY_COUNTERS_EX.PrivateUsage）
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                               "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                                               "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return int(pmc.PrivateUsage)
    except Exception:  # noqa: BLE001
        pass
    return 0


def _lower_priority() -> None:
    """开源版：计算进程低于正常优先级（Windows BELOW_NORMAL，其他系统 nice 10）。"""
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetPriorityClass(ctypes.c_void_p(k32.GetCurrentProcess()), 0x00004000)
        else:
            os.nice(10)
    except Exception:  # noqa: BLE001
        pass


def _worker_main(conn, init: dict) -> None:
    """工作进程：收任务 → 执行 → 回结果。开源版：低于正常优先级；任务表模块按 init 的 _tasks 选（默认 compute.tasks）。"""
    _lower_priority()
    import importlib
    init = dict(init)
    tasks = importlib.import_module(init.pop("_tasks", "atlas_os.compute.tasks"))
    ctx = tasks.WorkerContext(**init)
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        if msg is None:
            return
        tid, kind, payload = msg
        t0 = time.process_time()
        try:
            res = tasks.TASKS[kind](ctx, **payload)
            ok, val = True, res
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", type(e).__name__)
            text = e.message if isinstance(getattr(e, "message", None), str) else str(e)     # 数据错误只给说明，不带「[代码] … (来源)」
            ok, val = False, (str(code), text[:500])
        res = None
        conn.send((tid, ok, val, time.process_time() - t0, _private_bytes()))      # 末项：做完后的私有内存（换新进程用）
        val = None


# 并行靠多进程；子进程里的 BLAS 只用 1 个线程。否则 Windows 上 OpenBLAS 按 CPU 线程数预分配缓冲，
# 光 import numpy 每个进程就占约 360MB 私有内存（M1 实测）。
_WORKER_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
_env_lock = threading.Lock()


class _Worker:
    def __init__(self, ctx, init, idx):
        self.idx = idx
        self.parent, child = ctx.Pipe()
        self.proc = ctx.Process(target=_worker_main, args=(child, init), daemon=True, name=f"atlas-compute-{idx}")
        with _env_lock:                       # spawn 时子进程继承当时的环境变量；起完马上恢复
            old = {k: os.environ.get(k) for k in _WORKER_ENV}
            os.environ.update(_WORKER_ENV)
            try:
                self.proc.start()
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        child.close()
        self.item: _Item | None = None
        self.started = 0.0
        self.tasks = 0                        # 这个进程做过几个任务
        self.mem = 0                          # 上一个任务做完时的私有内存（字节）


class ComputePool:
    def __init__(self, processes: int = 4, init: dict | None = None, user_quota: int = 2,
                 plugin_quota: int | None = None, cache_size: int = 512, result_store=None, paused=None, *,
                 cache_item_bytes: int = 256_000, cache_bytes: int = 64_000_000, cache_ttl: float = 600.0,
                 heavy: dict | None = None, heavy_quota: int = 1,
                 worker_max_bytes: int | None = None, worker_max_tasks: int | None = None):
        """进程内存缓存：最多 cache_size 条、单条（序列化后）不超过 cache_item_bytes、合计不超过 cache_bytes，
        最多存 cache_ttl 秒；字节数由 result_store.set 返回（没有 result_store 时只按条数）。
        heavy：任务种类 → 限流组（默认 HEAVY_KINDS），每组同时最多 heavy_quota 个。
        worker_max_bytes / worker_max_tasks：计算进程超过就在空下来时换新（None 不换）。"""
        self._ctx = mp.get_context("spawn")
        self._init = init or {}
        self.n = processes
        self.user_quota = user_quota
        self.plugin_quota = plugin_quota or max(1, processes - 1)
        self._q: list[_Item] = []
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._inflight: dict[str, _Item] = {}
        self._home: OrderedDict[str, int] = OrderedDict()     # affinity → 上次算它的进程
        self._cache: OrderedDict[str, tuple] = OrderedDict()       # key → (结果, 字节数或 None, 过期时刻)
        self._cache_size = cache_size
        self._cache_item_bytes = cache_item_bytes
        self._cache_max_bytes = cache_bytes
        self._cache_ttl = cache_ttl
        self._cache_bytes = 0
        self.heavy = HEAVY_KINDS if heavy is None else heavy
        self.heavy_quota = heavy_quota
        self.worker_max_bytes = worker_max_bytes
        self.worker_max_tasks = worker_max_tasks
        self.recycled = 0
        self.result_store = result_store            # 有 get(key)/set(key, value) 即可，例如 infra.kv.ResultCache
        self._paused_fn = paused
        self._paused = False
        self._paused_at = 0.0
        self.stats = defaultdict(lambda: {"done": 0, "failed": 0, "timeout": 0, "crashed": 0, "cpu_s": 0.0,
                                          "wait_s": 0.0, "cache_hit": 0, "coalesced": 0})
        self._workers = [_Worker(self._ctx, self._init, i) for i in range(processes)]
        self._wake_r, self._wake_w = self._ctx.Pipe(duplex=False)
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="atlas-compute-dispatch", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ 提交
    def submit(self, kind: str, payload: dict, *, priority: str = "interactive", user: str = "-", plugin: str = "-",
               timeout: float = 30.0, cache_key: str | None = None, affinity: str | None = None,
               ttl: float | None = None) -> Future:
        """affinity：同一个值的任务不同时算（例如「插件 + 股票」：有跨轮缓存的插件，后一个等前一个算完、
        直接用它留下的缓存，不各自从头算一遍）；并尽量交给上次算它的那个进程（缓存还在内存里）。
        ttl：结果缓存多久（秒），键里带时间片的给时间片长度；不给用 result_store 的默认值。"""
        fut: Future = Future()
        with self._lock:
            if cache_key is not None:
                v = self._cache_get(cache_key)
                if v is not _MISS:
                    self.stats[plugin]["cache_hit"] += 1
                    fut.set_result(v)
                    return fut
                if self.result_store is not None:
                    v = self.result_store.get(cache_key)
                    if v is not None:                      # 第二级缓存（Redis）命中：别的进程算过了（不再拷进进程内存）
                        self.stats[plugin]["cache_hit"] += 1
                        fut.set_result(v)
                        return fut
                if cache_key in self._inflight:          # 单飞：同一个计算正在排队或在算，等同一个结果
                    self._inflight[cache_key].futures.append(fut)
                    self.stats[plugin]["coalesced"] += 1
                    return fut
            it = _Item(PRIORITY.get(priority, PRIORITY["offline"]), next(self._seq), kind, payload, user, plugin, timeout, cache_key, [fut],
                       time.monotonic(), affinity, float(ttl) if ttl else None)
            if cache_key is not None:
                self._inflight[cache_key] = it
            heapq.heappush(self._q, it)
        self._wake_w.send(1)
        return fut

    def run(self, kind: str, payload: dict, **kw):
        return self.submit(kind, payload, **kw).result()

    # ------------------------------------------------------------------ 进程内存缓存（调用方持锁）
    def _cache_get(self, key: str):
        e = self._cache.get(key)
        if e is None:
            return _MISS
        if e[2] < time.monotonic():                  # 过期了
            self._cache_drop(key)
            return _MISS
        self._cache.move_to_end(key)
        return e[0]

    def _cache_drop(self, key: str) -> None:
        e = self._cache.pop(key, None)
        if e is not None and e[1]:
            self._cache_bytes = max(0, self._cache_bytes - e[1])

    def _cache_put(self, key: str, value, size: int | None, ttl: float | None) -> None:
        if size is not None and size > self._cache_item_bytes:      # 大结果只放 Redis（网关先查 Redis，进程内存只是补漏）
            self._cache_drop(key)
            return
        self._cache_drop(key)
        self._cache[key] = (value, size, time.monotonic() + min(ttl or self._cache_ttl, self._cache_ttl))
        self._cache_bytes += size or 0
        while self._cache and (len(self._cache) > self._cache_size or self._cache_bytes > self._cache_max_bytes):
            self._cache_drop(next(iter(self._cache)))

    def cache_info(self) -> dict:
        with self._lock:
            return {"entries": len(self._cache), "bytes": self._cache_bytes}

    # ------------------------------------------------------------------ 调度循环
    def _pick(self, w=None) -> _Item | None:
        busy_u, busy_p, busy_a, busy_g = defaultdict(int), defaultdict(int), set(), defaultdict(int)
        for x in self._workers:
            if x.item:
                busy_u[x.item.user] += 1
                busy_p[x.item.plugin] += 1
                if x.item.affinity:
                    busy_a.add(x.item.affinity)
                if x.item.kind in self.heavy:
                    busy_g[self.heavy[x.item.kind]] += 1
        idle = {x.idx for x in self._workers if x.item is None and x.proc.is_alive()}
        skipped, chosen = [], None
        paused = self.paused()
        while self._q:
            it = heapq.heappop(self._q)
            if paused and it.prio >= PRIORITY["backtest"]:
                skipped.append(it)
                continue
            if it.affinity and (it.affinity in busy_a or
                                (w is not None and self._home.get(it.affinity, w.idx) != w.idx
                                 and self._home[it.affinity] in idle)):
                skipped.append(it)                 # 同一只股票正在算，或者它上次的那个进程也闲着：留给它
                continue
            g = self.heavy.get(it.kind)
            if g is not None and busy_g[g] >= self.heavy_quota:
                skipped.append(it)                 # 同一组的全市场任务已经在跑：排队（内存）
                continue
            if busy_u[it.user] < self.user_quota and busy_p[it.plugin] < self.plugin_quota:
                chosen = it
                break
            skipped.append(it)
        for it in skipped:
            heapq.heappush(self._q, it)
        return chosen

    def _dispatch(self) -> None:
        with self._lock:
            for w in self._workers:
                if w.item is None and w.proc.is_alive():
                    it = self._pick(w)
                    if it is None:
                        continue
                    if it.affinity:
                        self._home[it.affinity] = w.idx
                        self._home.move_to_end(it.affinity)
                        while len(self._home) > 5000:
                            self._home.popitem(last=False)
                    w.item, w.started = it, time.monotonic()
                    self.stats[it.plugin]["wait_s"] += w.started - it.queued_at
                    w.parent.send((it.seq, it.kind, it.payload))

    def paused(self) -> bool:
        """保护开关；最多每 2 秒问一次（调度循环 50ms 一圈，不能每圈都查 Redis）。"""
        if self._paused_fn is None:
            return False
        now = time.monotonic()
        if now - self._paused_at > 2.0:
            self._paused_at = now
            try:
                self._paused = bool(self._paused_fn())
            except Exception:  # noqa: BLE001
                self._paused = False
        return self._paused

    def _finish(self, it: _Item, ok: bool, value, cpu: float = 0.0) -> None:
        st = self.stats[it.plugin]
        st["cpu_s"] += cpu
        size = None
        if ok and it.cache_key is not None and self.result_store is not None:
            # 先存 Redis（还在 _inflight 里，这期间同一个键的请求照样单飞等这个结果）；返回的字节数决定要不要放进进程内存
            size = (self.result_store.set(it.cache_key, value, ttl=it.ttl) if it.ttl
                    else self.result_store.set(it.cache_key, value))
        with self._lock:
            if it.cache_key is not None:
                self._inflight.pop(it.cache_key, None)
                if ok:
                    self._cache_put(it.cache_key, value, size, it.ttl)
        if ok:
            st["done"] += 1
        for f in it.futures:
            if ok:
                f.set_result(value)
            else:
                f.set_exception(TaskError(*value))

    def _restart(self, w: _Worker, reason: str) -> None:
        it = w.item
        w.item = None
        try:
            w.proc.kill()
            w.proc.join(5)
        except Exception:  # noqa: BLE001
            pass
        self._workers[w.idx] = _Worker(self._ctx, self._init, w.idx)
        if it is not None:
            self.stats[it.plugin][reason] += 1
            msg = "任务超时，已终止" if reason == "timeout" else "计算进程异常退出，已重启"
            self._finish(it, False, (reason, msg))

    def _maybe_recycle(self, w: _Worker) -> None:
        """刚空下来的计算进程：私有内存超了或做满任务数就换一个新的（正常退出，不算崩溃）。"""
        why = None
        if self.worker_max_bytes and w.mem > self.worker_max_bytes:
            why = f"私有内存 {w.mem / 2**20:.0f} MB"
        elif self.worker_max_tasks and w.tasks >= self.worker_max_tasks:
            why = f"做满 {w.tasks} 个任务"
        if why is None or self._stop:
            return
        try:
            w.parent.send(None)                    # 让它自己退出
            w.proc.join(3)
        except Exception:  # noqa: BLE001
            pass
        if w.proc.is_alive():
            w.proc.kill()
            w.proc.join(2)
        self._workers[w.idx] = _Worker(self._ctx, self._init, w.idx)
        self.recycled += 1
        log.info("计算进程 %s 换新（%s）", w.idx, why)

    def _loop(self) -> None:
        while not self._stop:
            self._dispatch()
            conns = [w.parent for w in self._workers if w.item] + [self._wake_r]
            sentinels = [w.proc.sentinel for w in self._workers if w.item]
            ready = wait(conns + sentinels, timeout=0.05)
            if self._wake_r in ready:
                while self._wake_r.poll():
                    self._wake_r.recv()
            for w in list(self._workers):
                if w.item is None:
                    continue
                if w.parent in ready:
                    try:
                        msg = w.parent.recv()
                    except (EOFError, OSError):
                        self._restart(w, "crashed")
                        continue
                    tid, ok, val, cpu = msg[:4]
                    it, w.item = w.item, None
                    w.tasks += 1
                    w.mem = int(msg[4]) if len(msg) > 4 else 0
                    if not ok:
                        self.stats[it.plugin]["failed"] += 1
                    self._finish(it, ok, val, cpu)
                    val = msg = None
                    self._maybe_recycle(w)
                elif not w.proc.is_alive():
                    self._restart(w, "crashed")
                elif time.monotonic() - w.started > w.item.timeout:
                    self._restart(w, "timeout")

    # ------------------------------------------------------------------ 其他
    def queue_length(self) -> dict[str, int]:
        with self._lock:
            out = defaultdict(int)
            for it in self._q:
                out[next(k for k, v in PRIORITY.items() if v == it.prio)] += 1
            return dict(out)

    def metrics(self) -> dict:
        """给容量监控看板：队列长度、忙碌进程、按插件统计。"""
        with self._lock:
            busy = sum(1 for w in self._workers if w.item)
            workers = [{"tasks": w.tasks, "mem_mb": round(w.mem / 2**20)} for w in self._workers]
            cache = {"entries": len(self._cache), "mb": round(self._cache_bytes / 1e6, 1)}
        return {"processes": self.n, "busy": busy, "queue": self.queue_length(), "paused": self._paused,
                "workers": workers, "recycled": self.recycled, "cache": cache,
                "plugins": {k: dict(v) for k, v in self.stats.items()}}

    def publish_metrics(self, r, keys, name: str = "default") -> None:
        import orjson
        r.set(keys("metrics", "pool", f"{name}:{os.getpid()}"), orjson.dumps({**self.metrics(), "updated": time.time()}),
              ex=20)

    def close(self) -> None:
        self._stop = True
        self._thread.join(2)
        for w in self._workers:
            try:
                w.parent.send(None)
            except Exception:  # noqa: BLE001
                pass
            w.proc.join(2)
            if w.proc.is_alive():
                w.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
