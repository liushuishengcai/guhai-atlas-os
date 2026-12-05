"""建库子进程和每日自动建库。"""
import time
from datetime import date, datetime, timedelta

import numpy as np

from atlas_core.bars.vipdoc import DAY_DTYPE
from atlas_core.clock import BEIJING, MarketClock

from atlas_os import jobs
from atlas_os.gateway import State


def at(d: date, hh: int, mm: int = 0) -> MarketClock:
    return MarketClock(fixed=datetime(d.year, d.month, d.day, hh, mm, tzinfo=BEIJING))


def ymd(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def set_clock(st: State, clock: MarketClock) -> None:
    st.clock = st.auto_build.clock = st.builder.clock = st.quotes.clock = clock


def wait(st: State) -> dict:
    for _ in range(600):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    return st.build_job


def append_day(path, day: int, close: float) -> None:
    a = np.fromfile(path, dtype=DAY_DTYPE)
    r = np.zeros(1, dtype=DAY_DTYPE)
    r[0] = (day, round(close * 100), round(close * 102), round(close * 98), round(close * 100), close * 1e6, 1000, 0)
    np.concatenate([a, r]).tofile(path)


def test_auto_build_when_tdx_has_new_day(cfg, days, tdx_root):
    last = ymd(days[-1])
    st = State(cfg, clock=at(last, 20))
    assert "还没建过库" in st.auto_build.check()["reason"]
    st.start_build()
    j = wait(st)
    assert j["state"] == "done" and j["trigger"] == "manual" and j["securities"] > 0
    assert st.bars.status()["last_day"] == days[-1]
    assert "已经是最新" in st.auto_build.check()["reason"]
    # 用户在通达信里下载了下一个交易日的盘后数据
    new = next_weekday(last)
    nd = new.year * 10000 + new.month * 100 + new.day
    for sym, c in (("sh000001", 3100.0), ("sh600000", 15.0)):
        append_day(tdx_root / "vipdoc" / "sh" / "lday" / f"{sym}.day", nd, c)
    set_clock(st, at(new, 10, 30))
    assert st.auto_build.check()["action"] == "skip"           # 盘中不建
    set_clock(st, at(new, 9, 5))
    assert "9:00–15:05" in st.auto_build.check()["reason"]       # 开盘前这一段也不建
    cfg.data.auto_build = False
    set_clock(st, at(new, 16))
    assert "关了自动更新" in st.auto_build.check()["reason"]
    cfg.data.auto_build = True
    out = st.auto_build.check()
    assert out["action"] == "build" and out["target"] == nd
    j = wait(st)
    assert j["state"] == "done" and j["trigger"] == "auto"
    assert st.bars.status()["last_day"] == nd                    # 服务里的 K 线自动切到新版本
    assert st.bars.load("sh600000", "1d", "none", 1)["close"][-1] == 15.0


class FakeBuilder:
    def __init__(self):
        self.job, self.calls = {"state": "idle"}, 0

    @property
    def running(self):
        return self.job.get("state") == "running"

    def start(self, trigger):
        self.calls += 1
        self.job = {"state": "running", "trigger": trigger}


class FakeBars:
    def status(self):
        return {"ready": True, "last_day": 20261201}


def test_auto_build_retry_after_failure(cfg, monkeypatch):
    from atlas_core.calendar import TradingCalendar
    b = FakeBuilder()
    a = jobs.AutoBuild(cfg, at(date(2026, 12, 2), 20), b, FakeBars(),
                       lambda: TradingCalendar.from_days([20261201, 20261202], known_to=20261210))
    monkeypatch.setattr(jobs.TdxLocal, "check", lambda self: {"last_day": 20261202})
    now = [1000.0]
    monkeypatch.setattr(jobs._time, "monotonic", lambda: now[0])
    assert a.check()["action"] == "build" and b.calls == 1
    assert a.check()["reason"] == "正在建库"
    b.job = {"state": "failed", "trigger": "auto", "error": "磁盘满了"}
    r = a.check()
    assert r["action"] == "skip" and "磁盘满了" in r["reason"] and b.calls == 1
    now[0] += 3601
    assert a.check()["action"] == "build" and b.calls == 2       # 1 小时后再试


def test_build_failure_is_reported(cfg):
    cfg.data.tdx_root = str(cfg.home / "nope")                   # 目录不对：子进程报错，原因带回来
    st = State(cfg)
    st.start_build()
    j = wait(st)
    assert j["state"] == "failed" and j["error"]
