"""调度：按北京时间和交易日历触发插件定时任务；重启后补跑；任务幂等；可超时、低优先级。

拷自平台 atlas_platform/scheduler/core.py（提交 2d95cad），改动：
- 状态存本机业务库的 job_schedule 表（平台是单独的 SQLite 文件）；
- 跑任务的办法由调用方给（runner：plugins/jobs.py 起插件任务子进程），没有平台的默认子进程命令；
- 「旧系统保护开关」换成 paused：本机正在建库时插件任务往后推（建库和插件任务都是重活，不同时跑）；
- 平台任务 daily_data / minute_data（清单 job.after 能写的）在本机由 mark_done 记：K 线库更新到了运行日就记成功。
规则同平台：
- 每个任务每个「运行日」最多成功一次（唯一键 job + run_date）；失败或要求稍后重试的，按 retry_minutes 再试，直到 give_up_at；
- 补跑：看最近 catchup_days 天，错过的按日期从早到晚补。只在交易日运行的任务按交易日数，其他按自然日数；
- 交易日历不知道的日子，只在交易日运行的任务不运行，记 calendar_unknown，不猜；
- 任务结果：0 成功；75（RETRY_LATER）条件还不满足、稍后再试；其他失败；
- start_due 并行（最多 MAX_PARALLEL 个任务同时跑，同一任务同一运行日不重叠）。
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from atlas_core.calendar import TradingCalendar
from atlas_core.clock import BEIJING, MarketClock

from .db import Database

log = logging.getLogger("atlas_os.scheduler")

RETRY_LATER = 75
MAX_PARALLEL = 2
MAX_LOOKBACK_DAYS = 31     # 按交易日往回数补跑范围时最多看这么多自然日（长假也够）
PAUSED_RECHECK_S = 30      # 有时间窗的任务遇到暂停，隔这么久再看


@dataclass
class Job:
    name: str
    at: str                              # 北京时间 HH:MM
    argv: list[str] = field(default_factory=list)    # 平台是子进程命令行；本机给 runner 的参数（插件 id、任务 id、params）
    trading_days_only: bool = True
    catchup_days: int = 3
    retry_minutes: int = 30
    give_up_at: str = "23:30"
    timeout_s: int = 3600
    env: dict = field(default_factory=dict)
    background: bool = True              # 后台重活：暂停时推迟
    weekdays: tuple | None = None
    after: str | None = None             # 排在这个任务之后：它同一运行日成功（done）了才跑
    window_minutes: int | None = None    # 过了 at 这么多分钟还没跑上就不跑（记 missed），不重试、不补跑
    gate: object = None                  # 到点先问一下要不要跑：返回 False 记 skipped


class Scheduler:
    def __init__(self, jobs: list[Job], db: Database, calendar: TradingCalendar | None, runner,
                 clock: MarketClock | None = None, paused=None):
        self.jobs = jobs
        self.db = db
        self.calendar = calendar
        self.clock = clock or MarketClock()
        self.runner = runner
        self.paused = paused or (lambda: False)
        self._running: set = set()
        self._lock = threading.Lock()

    def _is_trading(self, d: date):
        return None if self.calendar is None else self.calendar.is_trading(d)

    def _at(self, d: date, hhmm: str) -> datetime:
        h, m = map(int, hhmm.split(":"))
        return datetime(d.year, d.month, d.day, h, m, tzinfo=BEIJING)

    def lookback(self, job: Job, today: date) -> list[date]:
        """要检查的运行日（从早到晚，含今天）。只在交易日运行的任务往回数够 catchup_days 个交易日，
        中间的休市日也列出来（照旧记 skipped）；日历不知道的日子按一个交易日算，不无限往回找。其他任务按自然日。"""
        if job.catchup_days <= 0:
            return [today]
        if not job.trading_days_only:
            return [today - timedelta(days=k) for k in range(job.catchup_days, -1, -1)]
        d, n = today, 0
        while n < job.catchup_days and (today - d).days < MAX_LOOKBACK_DAYS:
            d -= timedelta(days=1)
            t = self._is_trading(d)
            n += 1 if t is None else int(bool(t))
        return [d + timedelta(days=i) for i in range((today - d).days + 1)]

    def due(self, now: datetime | None = None) -> list[tuple[Job, date, str]]:
        """现在该跑的 (任务, 运行日, 原因)。"""
        now = now or self.clock.now()
        out = []
        with self.db.write() as db:
            for job in self.jobs:
                for d in self.lookback(job, now.date()):
                    k = (now.date() - d).days
                    if now < self._at(d, job.at):
                        continue
                    row = db.execute("SELECT status, next_try FROM job_schedule WHERE job=? AND run_date=?",
                                     (job.name, d.isoformat())).fetchone()
                    if row and row[0] in ("done", "skipped", "missed"):
                        continue
                    if job.window_minutes is not None and row and row[0] == "failed":
                        continue                      # 一天多轮的任务：这一轮失败了等下一轮，不重试
                    if k == 0 and now > self._at(d, job.give_up_at) and row:
                        continue                      # 当天：过了放弃时间不再重试
                    if k > 0 and row and row[0] not in ("retry", "calendar_unknown"):
                        continue                      # 过去的日子：只补没跑过的和「稍后重试」的
                    if job.weekdays is not None and d.weekday() not in job.weekdays:
                        if not row:
                            self._mark(db, job, d, "skipped", "不在运行的星期")
                        continue
                    if job.trading_days_only:
                        t = self._is_trading(d)
                        if t is None:
                            self._mark(db, job, d, "calendar_unknown", "交易日历未知，不运行")
                            continue
                        if not t:
                            self._mark(db, job, d, "skipped", "非交易日")
                            continue
                    if row and row[1] and now.isoformat() < row[1]:
                        continue
                    if job.window_minutes is not None and now > self._at(d, job.at) + timedelta(minutes=job.window_minutes):
                        if not row or row[0] in ("retry", "calendar_unknown"):
                            self._mark(db, job, d, "missed", f"过了 {job.window_minutes} 分钟没跑上，这一轮不补")
                        continue
                    if job.gate is not None and not row:
                        try:
                            want = bool(job.gate())
                        except Exception as e:  # noqa: BLE001
                            log.warning("任务 %s 的到点检查出错：%s", job.name, e)
                            want = True
                        if not want:
                            self._mark(db, job, d, "skipped", "没有打开自动运行")
                            continue
                    if job.after:
                        dep = db.execute("SELECT status FROM job_schedule WHERE job=? AND run_date=?",
                                         (job.after, d.isoformat())).fetchone()
                        if not dep or dep[0] != "done":
                            continue                  # 前置任务当天还没成功：等它
                    out.append((job, d, "catchup" if d < now.date() else "scheduled"))
        return out

    def _mark(self, db, job: Job, d: date, status: str, msg: str, next_try: str | None = None, **times):
        db.execute("""INSERT INTO job_schedule(job, run_date, status, message, next_try, attempts, last_start, last_end)
                      VALUES (?,?,?,?,?,?,?,?)
                      ON CONFLICT(job, run_date) DO UPDATE SET status=excluded.status, message=excluded.message,
                        next_try=excluded.next_try, attempts=job_schedule.attempts + excluded.attempts,
                        last_start=coalesce(excluded.last_start, job_schedule.last_start),
                        last_end=coalesce(excluded.last_end, job_schedule.last_end)""",
                   (job.name, d.isoformat(), status, msg, next_try, times.get("attempt", 0),
                    times.get("start"), times.get("end")))

    def mark_done(self, name: str, d: date, msg: str = "") -> None:
        """外部条件满足（例如 K 线库更新到了这一天，即平台任务 daily_data 的「成功」）：记成 done，排在它后面的任务就能跑了。"""
        with self.db.write() as db:
            db.execute("""INSERT INTO job_schedule(job, run_date, status, message, attempts, last_end) VALUES (?,?,'done',?,0,?)
                          ON CONFLICT(job, run_date) DO NOTHING""",
                       (name, d.isoformat(), msg, self.clock.now().isoformat(timespec="seconds")))

    def run_once(self, now: datetime | None = None) -> list[tuple[str, str, str]]:
        return [self._run_one(job, d, now) for job, d, _why in self.due(now)]

    def start_due(self, pool, now: datetime | None = None) -> list[str]:
        """把现在该跑、又没在跑的任务交给线程池（并行）；返回这次交出去的任务名。"""
        started = []
        for job, d, _why in self.due(now):
            key = (job.name, d.isoformat())
            with self._lock:
                if key in self._running or len(self._running) >= MAX_PARALLEL:
                    continue
                self._running.add(key)

            def go(job=job, d=d, key=key):
                try:
                    return self._run_one(job, d, None)
                except Exception:  # noqa: BLE001
                    log.exception("任务 %s 出错", job.name)
                finally:
                    with self._lock:
                        self._running.discard(key)
            pool.submit(go)
            started.append(job.name)
        return started

    def running(self) -> list[tuple[str, str]]:
        with self._lock:
            return sorted(self._running)

    def _run_one(self, job: Job, d: date, now: datetime | None) -> tuple[str, str, str]:
        start = now or self.clock.now()
        if job.background and self._paused():
            wait = timedelta(seconds=PAUSED_RECHECK_S) if job.window_minutes is not None else timedelta(minutes=5)
            with self.db.write() as db:
                self._mark(db, job, d, "retry", "正在建库，推迟运行", (start + wait).isoformat(), attempt=0,
                           start=start.isoformat(), end=start.isoformat())
            return (job.name, d.isoformat(), "deferred")
        t0 = time.monotonic()
        code, msg = self.runner(job, d)
        end = start + timedelta(seconds=time.monotonic() - t0)
        if code == 0:
            status, nxt = "done", None
        elif job.window_minutes is not None:
            status, nxt = "failed", None
        else:
            status = "retry" if code == RETRY_LATER else "failed"
            nxt = (end + timedelta(minutes=job.retry_minutes)).isoformat()
        with self.db.write() as db:
            self._mark(db, job, d, status, msg[-2000:], nxt, attempt=1, start=start.isoformat(), end=end.isoformat())
        return (job.name, d.isoformat(), status)

    def _paused(self) -> bool:
        try:
            return bool(self.paused())
        except Exception:  # noqa: BLE001
            return False

    def status(self, prefix: str = "", limit: int = 30) -> list[dict]:
        with self.db.read() as db:
            rows = db.execute("SELECT job, run_date, status, attempts, last_end, next_try, substr(message, -300) AS message "
                              "FROM job_schedule WHERE job LIKE ? ORDER BY run_date DESC, job LIMIT ?",
                              (prefix + "%", limit)).fetchall()
        return [dict(r) for r in rows]
