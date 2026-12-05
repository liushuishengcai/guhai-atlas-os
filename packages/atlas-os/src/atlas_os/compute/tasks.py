"""计算进程里能执行的任务（开源版的任务表；对应平台 atlas_platform/compute/tasks.py 里与插件、Redis 无关的部分）。

每个工作进程启动时打开一次面板库（内存映射，多个进程共用操作系统的页缓存），面板换了版本自动切过去。
插件任务（O2 第 2 批）以后加在这里。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field


@dataclass
class WorkerContext:
    panel_dir: str = ""
    frames_dir: str = ""             # 公式选股的全市场矩阵（数据目录 compute/frames）
    _panel: object = field(default=None, repr=False)

    def panel(self):
        from atlas_core.bars.store import DailyPanel
        if self._panel is None:
            self._panel = DailyPanel(self.panel_dir)
        else:
            self._panel = self._panel.reopen_if_changed()       # 建库发布新版本后自动切换
        return self._panel


def formula_run(ctx: WorkerContext, **kw) -> dict:
    from .formula_task import run
    return run(ctx, **kw)


def formula_screen(ctx: WorkerContext, **kw) -> dict:
    from .formula_task import screen
    return screen(ctx, **kw)


def backtest_run(ctx: WorkerContext, **kw) -> dict:
    from .backtest_task import run
    return run(ctx, **kw)


# 测试用
def sleep(ctx: WorkerContext, seconds: float, tag: str = "") -> dict:
    start = time.time()
    time.sleep(seconds)
    return {"tag": tag, "pid": os.getpid(), "start": start, "end": time.time()}


def crash(ctx: WorkerContext) -> None:
    os._exit(3)


TASKS = {"formula.run": formula_run, "formula.screen": formula_screen, "backtest.run": backtest_run,
         "sleep": sleep, "crash": crash}
