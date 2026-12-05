"""插件运行时（O2 第 2 批后半）：插件代码在单独的插件子进程池里跑（不和公式、回测的计算进程混用），装了审计钩子（D19）。

- 进程池用到时才起，空闲 10 分钟关掉（同 compute.Compute）；进程数同计算进程的设置；
- 起进程时把「已加载的代码插件」交给子进程：插件目录、版本、用户同意了的联网域名、有没有私有存储权限；
- 插件装、卸、升级、回滚、停用、改了授权，或者开发者模式文件夹里的文件改了（热重载），已加载插件的情况就变了：
  关掉旧的池，下次用到时按新情况起（子进程里导入过的插件模块随旧进程一起丢掉）；
- 结果缓存在主进程内存里（compute.pool 的进程内缓存），键带插件版本（开发者模式带文件摘要）和面板库版本。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from atlas_core.plugin.manifest import CODE_RUNTIMES

from ..compute import Compute

HEAVY = {"plugin.screen": "screen"}


def worker_init(pm, panel_dir: Path, home: Path, vipdoc: Path | None, source_dir: Path | None = None) -> dict:
    """插件子进程的初始参数：已加载的代码插件（目录、版本、用户同意了的联网域名、有没有私有存储权限）。
    插件定时任务的子进程（plugins/jobrun.py）也用这一份。"""
    snap = pm.snapshot()
    granted = {e["id"]: set(e["granted"]) for e in snap.entries}
    plugins = {}
    for pid, info in snap.plugins.items():
        if info.raw.get("runtime") not in CODE_RUNTIMES:
            continue
        g = granted.get(pid, set())
        plugins[pid] = {"root": str(info.root), "version": snap.web_version(pid),
                        "hosts": [h for h in info.network if "network:" + h in g],
                        "storage": "storage" in set(info.raw.get("permissions") or [])}
    return {"_tasks": "atlas_os.plugins.worker", "panel_dir": str(panel_dir), "vipdoc": str(vipdoc) if vipdoc else "",
            "home": str(home), "source_dir": str(source_dir) if source_dir else "", "plugins": plugins}


class PluginRuntime:
    def __init__(self, manager, panel_dir: Path, home: Path, vipdoc: Callable[[], Path | None], workers: int = 0,
                 source_dir: Callable[[], Path | None] | None = None):
        self.pm = manager
        self.panel_dir, self.home, self.vipdoc = Path(panel_dir), Path(home), vipdoc
        self.source_dir = source_dir or (lambda: None)
        self.compute = Compute(panel_dir, home, workers, init={}, heavy=HEAVY, name="atlas-plugins-idle")
        self._key: str | None = None

    def init(self) -> dict:
        return worker_init(self.pm, self.panel_dir, self.home, self.vipdoc(), self.source_dir())

    def sync(self) -> None:
        init = self.init()
        key = json.dumps(init, sort_keys=True)
        if key != self._key:
            self.compute.configure(init)
            self._key = key

    def run_sync(self, kind: str, payload: dict, *, timeout: float, cache_key: str | None = None, priority: str = "interactive"):
        self.sync()
        return self.compute.run_sync(kind, payload, timeout=timeout, cache_key=cache_key, priority=priority)

    async def run(self, kind: str, payload: dict, **kw):
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(lambda: self.run_sync(kind, payload, **kw))

    def status(self) -> dict:
        return self.compute.status()

    def close(self) -> None:
        self.compute.close()
