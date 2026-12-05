"""插件定时任务（O2 第 3 批，清单 provides.job）：主进程这一边——排时间、起子进程、用户自己点「运行」。

- 排时间：同平台 scheduler/__main__.py 的 plugin_jobs（提交 2d95cad），只认已加载的代码插件（runtime: local / trusted）：
  - 一天一个时刻的：任务名 plugin:<插件>#<任务>，补跑最近 1 个交易日，失败 30 分钟后重试，到 23:30 为止；
  - 一天多轮（一组时刻或定频）：每个时刻一轮（任务名带 @时刻），过了 window 分钟没跑上就不跑，不补、不重试；
  - 用户定时任务（audience: installed 又有 schedule）：在「我的插件」里打开自动运行才排（默认关）；一天一次的按用户选的时间；
  - after: daily_data / minute_data（平台的行情任务）：本机是「K 线库更新到了运行日」（每日自动建库或手动建库之后）；
  - 本机正在建库时推迟（scheduler.paused）。
- 每一轮先在 plugin_runs 记一行，再起子进程 `python -m atlas_os.plugins.jobrun <运行 id>`（低优先级、不弹窗口、超时结束），
  日志在数据目录 logs/jobs/；
- 用户自己点「运行」（清单 job.on_demand）：同平台 run_routes 的规则——要同意全部授权、参数按清单校验、每天最多 per_day 次
  （北京日期）、同一任务同时只跑一轮；运行状态的形状同平台（GET /api/v1/plugin-run/{id}）。
- 远程插件（runtime: remote，O3 第 3 批）：只排面向用户的任务（audience: installed；全站的任务平台自己跑），时间、开关同上，
  不等本机建库（数据在平台）；每一轮不起子进程，交给 atlas_os/remote.py 在平台上跑（个人数据按权限带上），等结果，
  消息变成本机消息、存储改动写回本机；记录同样在 plugin_runs。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from atlas_core.clock import MarketClock
from atlas_core.plugin.manifest import CODE_RUNTIMES, job_times

from ..db import Database
from ..errors import ApiError
from ..scheduler import Job, Scheduler

log = logging.getLogger("atlas_os.jobs")
LOOP_SECONDS = 30
RUNS_KEEP_DAYS = 30
AFTER = ("daily_data", "minute_data")


def _safe(name: str) -> str:
    return "".join("_" if c in '<>:"/\\|?*#@' else c for c in name)


def _ts(iso: str | None) -> float | None:
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else None
    except ValueError:
        return None


class PluginJobs:
    def __init__(self, db: Database, home: Path, manager, clock: MarketClock | None = None, *, calendar=None, panel_day=None,
                 paused=None, api=None, on_done=None, remote=None):
        """calendar() → 交易日历；panel_day() → K 线库最后一天（yyyymmdd 或 None）；paused() → 正在建库；
        api() → (本机服务地址, 本机令牌)：任务取实时报价用；on_done()：一轮跑完（推送线程看有没有新消息）。"""
        self.db, self.home, self.pm = db, Path(home), manager
        self.clock = clock or MarketClock()
        self.calendar = calendar or (lambda: None)
        self.panel_day = panel_day or (lambda: None)
        self.api = api or (lambda: ("", ""))
        self.on_done = on_done
        self.remote = remote                   # atlas_os.remote.Remote：远程插件的一轮
        self.sched = Scheduler([], db, None, self._run_scheduled, self.clock, paused=paused)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="atlas-job")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()
        self._pruned = 0.0
        self.last_error: str | None = None

    # ------------------------------------------------------------------ 排时间
    def plan(self) -> list[Job]:
        out: list[Job] = []
        snap = self.pm.snapshot()
        for pid, info in sorted(snap.plugins.items()):
            remote = info.raw.get("runtime") == "remote"
            if info.raw.get("runtime") not in CODE_RUNTIMES and not remote:
                continue
            user = {u["id"]: u for u in info.user_jobs}
            opts = None
            for j in info.jobs:
                if not j.get("schedule"):
                    continue
                jid = j.get("id", "run")
                if remote and j.get("audience") != "installed":    # 全站的任务平台自己跑
                    continue
                tdo = bool(j.get("trading_days_only", True))
                timeout = int(j.get("timeout", 3600))
                after = j.get("after") if j.get("after") in AFTER and not remote else None
                if jid in user:
                    if opts is None:
                        opts = self.pm.options(pid)
                    if opts.get(f"auto@{jid}") is not True:
                        continue
                    if user[jid]["timed"]:
                        t = opts.get(f"time@{jid}") or user[jid]["default"]
                        out.append(Job(f"plugin:{pid}#{jid}@{t}", t, [pid, jid, t], trading_days_only=tdo, catchup_days=0,
                                       retry_minutes=5, give_up_at="23:59", timeout_s=timeout, after=after, window_minutes=5))
                        continue
                if isinstance(j["schedule"], (list, dict)):
                    every = j["schedule"].get("every") if isinstance(j["schedule"], dict) else None
                    for t in job_times(j):
                        out.append(Job(f"plugin:{pid}#{jid}@{t}", t, [pid, jid, t], trading_days_only=tdo, catchup_days=0,
                                       retry_minutes=5, give_up_at="23:59", timeout_s=timeout, after=after,
                                       window_minutes=int(j.get("window", every or 25))))
                    continue
                out.append(Job(f"plugin:{pid}#{jid}", j["schedule"], [pid, jid, ""], trading_days_only=tdo, catchup_days=1,
                               retry_minutes=30, give_up_at="23:30", timeout_s=timeout, after=after,
                               window_minutes=j.get("window")))
        return out

    def tick(self, now: datetime | None = None) -> list[str]:
        """看一遍：更新任务表和日历，K 线库更新到哪天就把 daily_data / minute_data 记成功，把该跑的交出去。"""
        self.sched.jobs = self.plan()
        self.sched.calendar = self.calendar()
        day = self.panel_day()
        if day:
            d = date(int(day) // 10000, int(day) // 100 % 100, int(day) % 100)
            for name in AFTER:
                self.sched.mark_done(name, d, "K 线库更新到了这一天")
        started = self.sched.start_due(self._pool, now)
        if time.monotonic() - self._pruned > 3600:
            self._pruned = time.monotonic()
            self.prune()
        return started

    # ------------------------------------------------------------------ 跑一轮
    def _new_run(self, pid: str, jid: str, trigger: str, run_date: str, rnd: str | None, params: dict) -> str:
        rid = secrets.token_hex(8)
        with self.db.write() as c:
            c.execute("""INSERT INTO plugin_runs (id, plugin_id, job_id, trigger, run_date, round, state, params, queued_at)
                         VALUES (?,?,?,?,?,?,'queued',?,?)""",
                      (rid, pid, jid, trigger, run_date, rnd or None, json.dumps(params, ensure_ascii=False),
                       self.clock.now().isoformat(timespec="seconds")))
        return rid

    def _exec(self, rid: str, pid: str, timeout: int) -> tuple[int, str]:
        """起子进程跑这一轮，等它结束；返回 (退出码, 日志末尾)。子进程没写回结果（崩了、超时）时这里记失败。"""
        url, token = self.api()
        env = {**os.environ, "ATLAS_OS_HOME": str(self.home), "OPENBLAS_NUM_THREADS": "1", "PYTHONIOENCODING": "utf-8",
               "ATLAS_OS_API": url or "", "ATLAS_OS_TOKEN": token or ""}
        kw: dict = {}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000 | 0x00004000          # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
        else:
            kw["preexec_fn"] = lambda: os.nice(10)                 # noqa: PLW1509
        logs = self.home / "logs" / "jobs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / f"{_safe(pid)}-{self.clock.now().date().isoformat()}.log"
        with open(path, "ab") as f:
            f.write(f"\n== {self.clock.now().isoformat(timespec='seconds')} 运行 {rid}\n".encode("utf-8"))
            f.flush()
            p = subprocess.Popen([sys.executable, "-m", "atlas_os.plugins.jobrun", rid], stdout=f, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=env, **kw)
            with self._lock:
                self._procs[rid] = p
            try:
                code = p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                code = -9
            finally:
                with self._lock:
                    self._procs.pop(rid, None)
        try:
            tail = path.read_bytes()[-1500:].decode("utf-8", "replace")
        except OSError:
            tail = ""
        with self.db.write() as c:
            r = c.execute("SELECT state FROM plugin_runs WHERE id=?", (rid,)).fetchone()
            if r and r["state"] in ("queued", "running"):
                why = f"超过 {timeout} 秒被结束" if code == -9 else f"任务进程异常退出（{code}）"
                last = [x for x in tail.strip().splitlines() if x.strip()][-1:]          # 日志最后一行（一般是出错原因）
                c.execute("UPDATE plugin_runs SET state='failed', error=?, finished_at=? WHERE id=?",
                          (why + ("：" + last[0][:300] if last else ""), self.clock.now().isoformat(timespec="seconds"), rid))
                code = code or 1
        if self.on_done is not None:
            try:
                self.on_done()
            except Exception:  # noqa: BLE001
                pass
        return code, ("超时被结束\n" if code == -9 else "") + tail

    def _exec_remote(self, rid: str, pid: str, jid: str, timeout: int) -> tuple[int, str]:
        """远程插件的一轮：在平台上跑（remote.round），结果写回运行记录。"""
        now = lambda: self.clock.now().isoformat(timespec="seconds")       # noqa: E731
        t0 = time.monotonic()
        with self.db.write() as c:
            r = c.execute("UPDATE plugin_runs SET state='running', started_at=? WHERE id=? RETURNING trigger, round, params",
                          (now(), rid)).fetchone()
        err, res = None, None
        try:
            info = self.pm.get(pid)
            if info is None:
                raise ApiError("not_installed", "插件没有加载", 404)
            if self.remote is None:
                raise ApiError("remote_offline", "远程插件不可用", 409)
            res = self.remote.round(info, jid, r["trigger"], r["round"], json.loads(r["params"] or "{}"), timeout)
            if not res["ok"]:
                e = res.get("error")
                err = (e.get("message") or e.get("code")) if isinstance(e, dict) else str(e or "平台上这一轮没成功")
        except ApiError as e:
            err = e.message
        except Exception as e:  # noqa: BLE001
            log.exception("远程插件 %s 的一轮出错", pid)
            err = f"{type(e).__name__}: {e}"
        out = None if res is None else {"result": res.get("result"), "notices": res.get("notices"), "storage": res.get("storage"),
                                        "remote": True}
        with self.db.write() as c:
            c.execute("UPDATE plugin_runs SET state=?, result=?, error=?, finished_at=?, seconds=? WHERE id=?",
                      ("failed" if err else "done", json.dumps(out, ensure_ascii=False, default=str) if out is not None else None,
                       (err or "")[:500] or None, now(), round(time.monotonic() - t0, 1), rid))
        if self.on_done is not None:
            try:
                self.on_done()
            except Exception:  # noqa: BLE001
                pass
        return (1 if err else 0), (err or "")

    def _is_remote(self, pid: str) -> bool:
        info = self.pm.get(pid)
        return info is not None and info.raw.get("runtime") == "remote"

    def _run_scheduled(self, job: Job, d: date) -> tuple[int, str]:
        pid, jid, rnd = job.argv
        rid = self._new_run(pid, jid, "scheduled", d.isoformat(), rnd, {})
        if self._is_remote(pid):
            return self._exec_remote(rid, pid, jid, job.timeout_s)
        code, tail = self._exec(rid, pid, job.timeout_s)
        with self.db.read() as c:
            r = c.execute("SELECT state, error FROM plugin_runs WHERE id=?", (rid,)).fetchone()
        msg = (r["error"] or "") if r else ""
        return (0 if r and r["state"] == "done" else (code or 1)), (msg + "\n" + tail if msg else tail)

    # ------------------------------------------------------------------ 用户自己点「运行」
    def _spec(self, pid: str, jid: str):
        info = self.pm.get(pid)
        if info is None:
            raise ApiError("not_installed", "没有安装这个插件，或者它没有加载", 404)
        spec = next((j for j in info.jobs if j.get("id", "run") == jid), None)
        return info, spec

    def start_manual(self, pid: str, jid: str, params: dict) -> dict:
        info, spec = self._spec(pid, jid)
        od = (spec or {}).get("on_demand")
        if not od:
            raise ApiError("not_found", "这个插件没有可以自己运行的任务", 404)
        with self.db.read() as c:
            g = c.execute("SELECT granted FROM plugin_installs WHERE plugin_id=?", (pid,)).fetchone()
        missing = sorted(set(info.grants) - set(json.loads(g["granted"]) if g else []))
        if missing:
            raise ApiError("grant_required", "要先同意插件申请的授权", 403, missing=missing)
        now = self.clock.now()
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self._lock, self.db.write() as c:
            busy = c.execute("""SELECT id FROM plugin_runs WHERE plugin_id=? AND job_id=? AND trigger='manual'
                                AND state IN ('queued', 'running')""", (pid, jid)).fetchone()
            if busy:
                raise ApiError("busy", "上一次还在运行，等它完成", 409, id=busy["id"])
            n = c.execute("""SELECT count(*) FROM plugin_runs WHERE plugin_id=? AND job_id=? AND trigger='manual'
                             AND queued_at >= ?""", (pid, jid, day0)).fetchone()[0]
            if n >= int(od["per_day"]):
                raise ApiError("limit", f"今天已经运行了 {od['per_day']} 次（每天最多 {od['per_day']} 次）", 429)
            rid = secrets.token_hex(8)
            c.execute("""INSERT INTO plugin_runs (id, plugin_id, job_id, trigger, run_date, state, params, queued_at)
                         VALUES (?,?,?,'manual',?,'queued',?,?)""",
                      (rid, pid, jid, now.date().isoformat(), json.dumps(params, ensure_ascii=False), now.isoformat(timespec="seconds")))
        if info.raw.get("runtime") == "remote":
            self._pool.submit(self._exec_remote, rid, pid, jid, int(spec.get("timeout", 3600)))
        else:
            self._pool.submit(self._exec, rid, pid, int(spec.get("timeout", 3600)))
        return {"id": rid, "state": "queued", "count_today": n + 1, "per_day": int(od["per_day"])}

    def _public(self, r) -> dict:
        res = json.loads(r["result"]) if r["result"] else None
        out = {"id": r["id"], "plugin": r["plugin_id"], "job": r["job_id"], "state": r["state"], "trigger": r["trigger"],
               "run_date": r["run_date"], "round": r["round"], "queued_at": _ts(r["queued_at"]),
               "started_at": _ts(r["started_at"]), "finished_at": _ts(r["finished_at"]), "seconds": r["seconds"],
               "ok": True if r["state"] == "done" else False if r["state"] == "failed" else None,
               "error": r["error"], "result": res}
        if r["trigger"] == "manual":
            info, spec = self._spec_quiet(r["plugin_id"], r["job_id"])
            od = (spec or {}).get("on_demand") or {}
            day0 = r["queued_at"][:10]
            with self.db.read() as c:
                out["count_today"] = c.execute("""SELECT count(*) FROM plugin_runs WHERE plugin_id=? AND job_id=? AND trigger='manual'
                                                  AND substr(queued_at, 1, 10)=?""", (r["plugin_id"], r["job_id"], day0)).fetchone()[0]
            out["per_day"] = int(od.get("per_day") or 0) or None
        return out

    def _spec_quiet(self, pid, jid):
        try:
            return self._spec(pid, jid)
        except ApiError:
            return None, None

    def get_run(self, rid: str) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM plugin_runs WHERE id=?", (rid,)).fetchone()
        if r is None:
            raise ApiError("not_found", "没有这次运行", 404)
        return self._public(r)

    def last_run(self, pid: str, jid: str) -> dict | None:
        with self.db.read() as c:
            r = c.execute("""SELECT * FROM plugin_runs WHERE plugin_id=? AND job_id=? AND trigger='manual'
                             ORDER BY queued_at DESC, rowid DESC LIMIT 1""", (pid, jid)).fetchone()
        return self._public(r) if r else None

    # ------------------------------------------------------------------ 「我的插件」里看
    def overview(self, pid: str) -> dict:
        """插件的任务：怎么排的（下一次什么时候）、最近几次运行。"""
        info = self.pm.get(pid)
        if info is None:
            raise ApiError("not_installed", "没有安装这个插件，或者它没有加载", 404)
        planned = [j for j in self.plan() if j.argv[0] == pid]
        user = {u["id"]: u for u in info.user_jobs}
        opts = self.pm.options(pid) if user else {}
        out = []
        for j in info.jobs:
            jid = j.get("id", "run")
            sch = j.get("schedule")
            times = job_times(j) if sch else []
            when = ("每个交易日" if j.get("trading_days_only", True) else "每天") + (
                " " + "、".join(times[:6]) + ("…" if len(times) > 6 else "") if times else "")
            if jid in user and user[jid]["timed"]:
                when = ("每个交易日 " if j.get("trading_days_only", True) else "每天 ") + str(opts.get(f"time@{jid}") or user[jid]["default"])
            with self.db.read() as c:
                runs = c.execute("""SELECT * FROM plugin_runs WHERE plugin_id=? AND job_id=? ORDER BY queued_at DESC, rowid DESC LIMIT 5""",
                                 (pid, jid)).fetchall()
            out.append({"id": jid, "title": str(j.get("title") or jid), "schedule": when if sch else None,
                        "planned": any(x.argv[1] == jid for x in planned),
                        "user_job": jid in user, "auto": opts.get(f"auto@{jid}") is True if jid in user else None,
                        "on_demand": bool(j.get("on_demand")), "after": j.get("after"),
                        "runs": [self._public(r) for r in runs]})
        return {"plugin": pid, "jobs": out}

    # ------------------------------------------------------------------ 清理、线程
    def prune(self) -> None:
        cut = (self.clock.now() - timedelta(days=RUNS_KEEP_DAYS)).isoformat()
        with self.db.write() as c:
            c.execute("DELETE FROM plugin_runs WHERE queued_at < ? AND state IN ('done', 'failed')", (cut,))
            c.execute("DELETE FROM job_schedule WHERE run_date < ?", ((self.clock.now() - timedelta(days=60)).date().isoformat(),))

    def _loop(self) -> None:
        with self.db.write() as c:                     # 上次没跑完就关了程序的：记失败
            c.execute("UPDATE plugin_runs SET state='failed', error='程序关闭时还没跑完' WHERE state IN ('queued', 'running')")
        while not self._stop.is_set():
            try:
                self.tick()
                self.last_error = None
            except Exception as e:  # noqa: BLE001  一个插件的问题不能让调度线程退出
                self.last_error = f"{type(e).__name__}: {e}"
                log.exception("插件任务调度出错")
            self._stop.wait(LOOP_SECONDS)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="atlas-plugin-jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            procs = list(self._procs.values())
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass
        self._pool.shutdown(wait=False, cancel_futures=True)
