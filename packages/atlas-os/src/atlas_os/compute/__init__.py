"""本机计算（O2 第 1 批）：公式、选股、回测在计算子进程里跑，网关不做计算（同平台 6.2）。

和平台的不同：没有 Redis 请求队列，网关直接把任务交给进程内的 ComputePool（pool.py，拷自平台）；
- 进程池用到时才起（第一次算公式、选股、回测），空闲 IDLE_CLOSE 秒后关掉，平时不占内存；
- 进程数按设置 [compute] workers（0 = 自动：2 个）；全市场任务（选股、回测）同时只跑 1 个，另一个进程留给图上的公式；
- 结果缓存只在进程内存里（同一公式、同一段 K 线、同一面板版本的结果直接给）。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool

from ..errors import ApiError

IDLE_CLOSE = 600.0
HEAVY = {"formula.screen": "heavy", "backtest.run": "heavy"}
WORKER_MAX_BYTES = 1536 << 20
WORKER_MAX_TASKS = 2000
# 插件子进程的错误码 → HTTP 状态（没列的 502）
ERROR_STATUS = {"not_found": 404, "bad_period": 400, "bad_value": 400, "not_ready": 503, "not_enough": 422,
                "blocked": 403, "not_allowed": 403, "module_conflict": 409, "bad_manifest": 409}


def auto_workers(n: int) -> int:
    return int(n) if n and n > 0 else 2


class Compute:
    """init / heavy 给了就用它们起进程池（插件子进程用：init 里 _tasks 指定任务表）；configure() 换 init 时关掉旧的池。"""

    def __init__(self, panel_dir: Path, home: Path, workers: int = 0, *, init: dict | None = None, heavy: dict | None = None,
                 name: str = "atlas-compute-idle"):
        self.panel_dir, self.home = Path(panel_dir), Path(home)
        self.workers = auto_workers(workers)
        self._init, self._heavy, self._name = init, heavy, name
        self._pool = None
        self._lock = threading.Lock()
        self._busy = 0
        self._last = time.monotonic()
        self._stop = threading.Event()
        self._reaper: threading.Thread | None = None

    @property
    def frames_dir(self) -> Path:
        return self.home / "compute" / "frames"

    def pool(self):
        with self._lock:
            if self._pool is None:
                from .pool import ComputePool
                if self._init is None:
                    self.frames_dir.mkdir(parents=True, exist_ok=True)
                    init = {"panel_dir": str(self.panel_dir), "frames_dir": str(self.frames_dir)}
                else:
                    init = self._init
                self._pool = ComputePool(self.workers, init=init, user_quota=self.workers, heavy=self._heavy or HEAVY, heavy_quota=1,
                                         worker_max_bytes=WORKER_MAX_BYTES, worker_max_tasks=WORKER_MAX_TASKS)
                if self._reaper is None:
                    self._reaper = threading.Thread(target=self._reap, name=self._name, daemon=True)
                    self._reaper.start()
            return self._pool

    def _reap(self) -> None:
        while not self._stop.wait(30):
            with self._lock:
                if self._pool is not None and self._busy == 0 and time.monotonic() - self._last > IDLE_CLOSE:
                    p, self._pool = self._pool, None
                else:
                    p = None
            if p is not None:
                p.close()

    def run_sync(self, kind: str, payload: dict, *, timeout: float, cache_key: str | None = None,
                 priority: str = "interactive"):
        from .pool import TaskError
        with self._lock:
            self._busy += 1
        try:
            fut = self.pool().submit(kind, payload, priority=priority, timeout=timeout, cache_key=cache_key)
            try:
                return fut.result(timeout + 30)
            except TaskError as e:
                if e.code == "timeout":
                    raise ApiError("timeout", f"计算超过 {int(timeout)} 秒，已停止", 504) from None
                if self._init is not None:                    # 插件子进程：保留插件给的错误码和说明
                    if e.code[:1].isupper():                  # 插件代码抛了普通异常（类名当代码）：插件的问题
                        raise ApiError("plugin_error", f"插件出错（{e.code}）：{e}", 502) from None
                    raise ApiError(e.code, str(e), ERROR_STATUS.get(e.code, 502)) from None
                raise ApiError("compute_failed", f"计算出错：{e}", 500) from None
        finally:
            with self._lock:
                self._busy -= 1
                self._last = time.monotonic()

    async def run(self, kind: str, payload: dict, **kw):
        return await run_in_threadpool(lambda: self.run_sync(kind, payload, **kw))

    def status(self) -> dict:
        p = self._pool
        return {"running": p is not None, "workers": self.workers,
                **({"busy": p.metrics()["busy"], "queue": p.queue_length()} if p is not None else {})}

    def configure(self, init: dict) -> None:
        """换进程的初始参数（插件装卸、开发者模式文件改了）：关掉旧的池，下次用到时按新参数起。"""
        with self._lock:
            p, self._pool, self._init = self._pool, None, init
        if p is not None:
            p.close()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            p, self._pool = self._pool, None
        if p is not None:
            p.close()

