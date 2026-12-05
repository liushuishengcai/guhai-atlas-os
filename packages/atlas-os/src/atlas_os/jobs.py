"""后台工作：建库子进程和每日自动建库（方案 4.1 的调度线程；O1 第 3 项）。

建库放到子进程里跑（`atlas-os build --progress-json`）：低于正常的优先级、OPENBLAS_NUM_THREADS=1，
不和本地服务抢 CPU，也不让建库的内存留在服务进程里。子进程每行输出一个 JSON 进度，这里读进 job。

自动建库：每 5 分钟看一次，下面几条都满足才建一次——
- 设置里开着「收盘后自动更新」，设了通达信目录，建过库（第一次建库由用户在向导里点）；
- 现在不在交易时段：交易日 9:00–15:05 不建（盘中不做全市场计算，这也是平台的约定）；
- 通达信里上证指数日线的最后一天比本地 K 线库新（用户在通达信里做了「盘后数据下载」）；
- 同一个目标交易日失败过的，1 小时内不再试。
选了插件数据源（O2 第 3 批）时，不看通达信，改成：K 线库落后于最近一个已收盘的交易日，就起建库子进程（--if-newer：
先从数据源增量同步，数据源也还没有新的一天就不建）；同一个目标交易日 1 小时内只试一次（数据源一般晚些才更新）。

同一个线程里顺带做每日自动备份（backup.Backups.daily：今天还没有就备一份，只备业务库，很快）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time as _time
from datetime import time

from atlas_core.clock import MarketClock

from . import config as config_mod
from .errors import ApiError
from .sources.base import session_at
from .tdx import TdxLocal

QUIET_FROM, QUIET_TO = time(9, 0), time(15, 5)   # 交易日这段时间不自动建库
CHECK_EVERY = 300.0
FIRST_CHECK = 60.0
RETRY_AFTER = 3600.0


class Builder:
    """一次只跑一个建库子进程；job 是给界面看的状态。"""

    def __init__(self, cfg: config_mod.Config, clock: MarketClock, on_done=None):
        self.cfg, self.clock, self.on_done = cfg, clock, on_done
        self.job: dict = {"state": "idle"}
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return self.job.get("state") == "running"

    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    def start(self, trigger: str = "manual", if_newer: bool = False) -> dict:
        plugin = self.cfg.plugin_source
        if not plugin and not self.cfg.data.tdx_root:
            raise ApiError("no_tdx", "先设置通达信目录", 409)
        if not self._lock.acquire(blocking=False):
            raise ApiError("busy", "正在建库，请等这一次完成", 409)
        try:
            cmd = [sys.executable, "-m", "atlas_os", "build", "--progress-json", "--start", str(self.cfg.data.panel_start)]
            if plugin:
                cmd += ["--if-newer"] if if_newer else []
            else:
                cmd += ["--tdx", self.cfg.data.tdx_root]
            env = {**os.environ, "ATLAS_OS_HOME": str(self.cfg.home), "OPENBLAS_NUM_THREADS": "1",
                   "PYTHONIOENCODING": "utf-8"}
            kw: dict = {}
            if os.name == "nt":
                kw["creationflags"] = 0x08000000 | 0x00004000          # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
            else:
                kw["preexec_fn"] = lambda: os.nice(10)                 # noqa: PLW1509
            self.cfg.logs_dir.mkdir(parents=True, exist_ok=True)
            with open(self.cfg.logs_dir / "build.log", "ab") as err:
                self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL,
                                              env=env, **kw)
        except Exception:
            self._lock.release()
            raise
        self.job = {"state": "running", "step": "准备", "trigger": trigger, "source": plugin or "tdx", "started": self._now(),
                    "error": None}
        threading.Thread(target=self._watch, args=(self._proc,), name="atlas-build", daemon=True).start()
        return self.job

    def _watch(self, p: subprocess.Popen) -> None:
        job, last = self.job, None
        try:
            for raw in iter(p.stdout.readline, b""):
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if "step" in msg:
                    job["step"] = msg["step"]
                last = msg
            code = p.wait()
            if last and last.get("done"):
                job.update(state="done", step="数据源还没有新的交易日，没有建库" if last.get("skipped") else "完成",
                           skipped=bool(last.get("skipped")), securities=last.get("securities"), result=last.get("result"),
                           finished=self._now())
                if self.on_done and not last.get("skipped"):
                    self.on_done()
            else:
                err = (last or {}).get("error") or f"建库进程意外退出（退出码 {code}），详情见 logs/build.log"
                job.update(state="failed", error=err, finished=self._now())
        except Exception as e:  # noqa: BLE001
            job.update(state="failed", error=f"{type(e).__name__}：{e}", finished=self._now())
        finally:
            self._proc = None
            self._lock.release()

    def stop(self) -> None:
        p = self._proc
        if p is not None and p.poll() is None:
            p.terminate()                            # 建到一半的版本目录没发布，下次建库时清理
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


class AutoBuild:
    def __init__(self, cfg: config_mod.Config, clock: MarketClock, builder: Builder, bars, calendar, backups=None):
        self.cfg, self.clock, self.builder, self.bars, self.calendar = cfg, clock, builder, bars, calendar
        self.backups = backups
        self.last_backup: dict = {}                  # 最近一次自动备份的结果（失败时有 error）
        self.last: dict = {}                         # 最近一次检查的结论（给设置页看）
        self._failed: dict[int, float] = {}          # 目标交易日 → 上次失败的时刻
        self._tried: dict[int, float] = {}           # 插件数据源：目标交易日 → 上次试的时刻（数据源还没更新时 1 小时后再试）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> dict:
        """看一次要不要建；要就启动建库。返回结论（也记在 self.last）。"""
        out = {"at": self.clock.now().isoformat(timespec="seconds")}
        why = self._why_not()
        if isinstance(why, str):
            out.update(action="skip", reason=why)
        else:
            tdx_day, panel_day = why
            plugin = bool(self.cfg.plugin_source)
            try:
                if plugin:
                    self.builder.start("auto", if_newer=True)
                else:
                    self.builder.start("auto")
                if plugin:
                    self._tried[tdx_day] = _time.monotonic()
                out.update(action="build", target=tdx_day,
                           reason=(f"K 线库只到 {panel_day}，从数据源同步 {tdx_day} 的数据" if plugin else
                                   f"通达信有了新的交易日 {tdx_day}（本地到 {panel_day}）"))
            except ApiError as e:
                out.update(action="skip", reason=e.message)
        self.last = out
        return out

    def _why_not(self):
        if not self.cfg.data.auto_build:
            return "设置里关了自动更新"
        if not self.cfg.data.tdx_root and not self.cfg.plugin_source:
            return "还没设置通达信目录"
        if self.builder.running:
            return "正在建库"
        st = self.bars.status()
        if not st.get("ready"):
            return "还没建过库（第一次请在设置里点「重新建库」）"
        now = self.clock.now()
        cal = self.calendar()
        if session_at(now, cal).phase in ("auction", "live", "break", "closing"):
            return "交易时段不建库"
        if cal.is_trading(now.date()) and QUIET_FROM <= now.time() < QUIET_TO:
            return "交易日 9:00–15:05 不建库"
        panel_day = st.get("last_day")
        if self.cfg.plugin_source:
            return self._plugin_due(now, cal, panel_day)
        try:
            tdx_day = TdxLocal(self.cfg.data.tdx_root).check().get("last_day")
        except Exception as e:  # noqa: BLE001
            return f"读通达信日线失败：{type(e).__name__}"
        if not tdx_day or not panel_day or tdx_day <= panel_day:
            self._failed.clear()
            return f"本地 K 线已经是最新（到 {panel_day}）；通达信里做了盘后数据下载后会自动更新"
        j = self.builder.job
        if j.get("state") == "failed" and j.get("trigger") == "auto":
            self._failed.setdefault(tdx_day, _time.monotonic())
        t = self._failed.get(tdx_day)
        if t is not None and _time.monotonic() - t < RETRY_AFTER:
            return f"上次自动建库失败（{j.get('error') or '原因见日志'}），1 小时后再试"
        self._failed.pop(tdx_day, None)
        return tdx_day, panel_day

    def _plugin_due(self, now, cal, panel_day):
        """插件数据源：最近一个已收盘的交易日比 K 线库新，就该同步、建库。"""
        d = now.date()
        day = d if cal.is_trading(d) and now.time() >= QUIET_TO else cal.prev_trading(d)
        if day is None:
            return "交易日历还不知道最近的交易日"
        target = day.year * 10000 + day.month * 100 + day.day
        if panel_day and panel_day >= target:
            self._tried.clear()
            return f"本地 K 线已经是最新（到 {panel_day}）"
        j = self.builder.job
        t = self._tried.get(target)
        if t is not None and _time.monotonic() - t < RETRY_AFTER:
            if j.get("state") == "failed" and j.get("trigger") == "auto":
                return f"上次自动更新失败（{j.get('error') or '原因见日志'}），1 小时后再试"
            return f"数据源还没有 {target} 的数据，1 小时后再看"
        return target, panel_day

    def _run(self) -> None:
        if self._stop.wait(FIRST_CHECK):
            return
        while not self._stop.is_set():
            self.backup()
            try:
                self.check()
            except Exception as e:  # noqa: BLE001
                self.last = {"at": self.clock.now().isoformat(timespec="seconds"), "action": "error",
                             "reason": f"{type(e).__name__}：{e}"}
            if self._stop.wait(CHECK_EVERY):
                return

    def backup(self) -> None:
        if self.backups is None:
            return
        try:
            made = self.backups.daily()
            if made:
                self.last_backup = {"at": made["at"], "name": made["name"]}
        except Exception as e:  # noqa: BLE001
            self.last_backup = {"at": self.clock.now().isoformat(timespec="seconds"),
                                "error": f"{type(e).__name__}：{e}"}

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="atlas-autobuild", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None
