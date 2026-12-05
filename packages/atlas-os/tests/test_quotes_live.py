"""实时行情（D15）：路由顺序、过期判断、和本地收盘价的衔接、TQ 子进程协议、推送。全部用假来源，不连外网和通达信。"""
import asyncio
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError, SourceFailed

from atlas_os.gateway import State, create_app
from atlas_os.sources.base import Component, Quote
from atlas_os.sources.tencent import TencentQuotes
from atlas_os.sources.tq import ANCHOR_TEXT, TqQuotes, parse_row, tq_status


def at(d: date, hh: int, mm: int = 0, ss: int = 0) -> MarketClock:
    return MarketClock(fixed=datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=BEIJING))


def ymd(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


@dataclass
class Fake(Component):
    """假来源：按 prices 给报价；fail=True 整批失败；lag 秒前的来源时钟。"""
    name: str = "fake"
    provides: frozenset = frozenset({"quote", "index"})
    prices: dict = field(default_factory=dict)
    fail: bool = False
    lag: float = 2.0
    clock: MarketClock = field(default_factory=MarketClock)
    calls: int = 0

    def fetch_quotes(self, symbols):
        self.calls += 1
        if self.fail:
            raise SourceFailed("假来源连不上", self.name)
        now = self.clock.now()
        sa = now - timedelta(seconds=self.lag)
        return {s: Quote(s, p, p - 1, p - 0.5, p + 0.5, p - 1.5, 10000.0, 10000.0 * p, self.name, sa, now)
                if (p := self.prices.get(s)) else DataError("missing", "没有", self.name) for s in symbols}


def built(cfg, clock, comps):
    st = State(cfg, clock=clock, quote_components=comps)
    st.start_build()
    for _ in range(400):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    assert st.build_job["state"] == "done", st.build_job
    st.quotes.configure()                         # 建库后日历变了
    return st


def tok(c):
    import re
    return {"X-Atlas-Token": re.search(r'atlas-local-token" content="([^"]+)', c.get("/").text).group(1)}


def test_live_first_then_eod(cfg, days):
    d = next_weekday(ymd(days[-1]))               # 本地数据之后的下一个交易日（按工作日推算）
    clock = at(d, 10, 5)
    a = Fake(name="a", prices={"sh600000": 15.0}, clock=clock)
    b = Fake(name="b", prices={"sh600000": 99.0, "sz000001": 12.5}, clock=clock)
    st = built(cfg, clock, [a, b])
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    H = tok(c)
    o = c.get("/api/v1/quotes?symbols=sh600000,sz000001", headers=H).json()
    q = o["data"]["sh600000"]
    assert q["price"] == 15.0 and q["source"] == "a" and q["phase"] == "live" and q["name"] == "浦发银行"
    assert q["valid_until"] == pytest.approx(clock.now().timestamp() - 2 + 30, abs=1)
    assert o["data"]["sz000001"]["source"] == "b"           # 第一个来源没有的问第二个

    st.quotes.svc._cache.clear()
    a.lag = b.lag = 120                                      # 盘中来源时钟落后 2 分钟：过期，不用本地收盘价顶替
    e = c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["errors"]["sh600000"]
    assert e["code"] == "stale" and e["evidence"]["eod"]["close"] == 13.9

    st.quotes.svc._cache.clear()
    a.fail = b.fail = True                                   # 收盘后实时来源都连不上：本地收盘价也是旧的 → 如实报旧
    st.quotes.clock = at(d, 20)
    st.quotes.router.clock = st.quotes.clock
    assert c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["errors"]["sh600000"]["code"] == "stale"


def test_eod_used_when_live_fails_after_close(cfg, days):
    last = ymd(days[-1])
    clock = at(last, 20)
    a = Fake(name="a", fail=True, clock=clock)
    st = built(cfg, clock, [a])
    q, _ = st.quotes.snapshot(["sh600000"])
    assert q["sh600000"]["source"] == "tdx-local" and q["sh600000"]["price"] == 13.9
    assert q["sh600000"]["valid_until"] == datetime.combine(next_weekday(last), datetime.min.time().replace(hour=9, minute=15),
                                                            BEIJING).timestamp()


def test_sources_settings_and_tq_anchor(cfg):
    st = State(cfg, quote_components=None)
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    H = tok(c)
    srcs = c.get("/api/v1/quotes/sources", headers=H).json()["sources"]
    assert [s["name"] for s in srcs] == ["tq", "tencent"] and not any(s["on"] for s in srcs)
    assert srcs[0]["available"] is False                    # 假通达信目录里没有 TQ
    r = c.post("/api/v1/setup/tq", headers=H, json={"enable": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "tq_unavailable"
    # 放一个假 tqcenter：变成「有 TQ、没启用」
    root = Path(cfg.data.tdx_root)
    sysdir = root / "PYPlugins" / "sys"
    (root / "PYPlugins" / "user").mkdir(parents=True, exist_ok=True)
    sysdir.mkdir(parents=True, exist_ok=True)
    (sysdir / "tqcenter.py").write_text("tq = None\n", encoding="utf-8")
    assert tq_status(cfg.data.tdx_root, "guhai_atlas_os.py")["available"]
    r = c.post("/api/v1/setup/tq", headers=H, json={"enable": True}).json()
    anchor = root / "PYPlugins" / "user" / "guhai_atlas_os.py"
    assert anchor.read_text(encoding="utf-8") == ANCHOR_TEXT and r["sources"][0]["enabled"] and r["sources"][0]["on"]
    r = c.post("/api/v1/setup/tq", headers=H, json={"enable": False}).json()
    assert not anchor.exists() and not r["sources"][0]["on"]
    r = c.post("/api/v1/setup/quotes", headers=H, json={"sources": ["tencent", "tq"]})
    assert [s["name"] for s in r.json()["sources"]] == ["tencent", "tq"]
    from atlas_os import config as config_mod
    assert config_mod.load().quotes.sources == ["tencent", "tq"]
    assert c.post("/api/v1/setup/quotes", headers=H, json={"sources": ["tdxapi"]}).status_code == 400
    c.post("/api/v1/setup/quotes", headers=H, json={"sources": []})
    lan = TestClient(create_app(st), base_url="http://192.0.2.5:17800", client=("192.0.2.20", 50002))
    assert lan.post("/api/v1/setup/tq", json={"enable": True}).status_code == 401


def test_tq_parse_row():
    f = datetime(2026, 12, 3, 10, 0, 5, tzinfo=BEIJING)
    row = {"code": "600519.SH", "snap": {"Now": 1480, "LastClose": 1470, "Open": 1471, "Max": 1490, "Min": 1465,
                                         "Volume": 20000, "Amount": 296000}, "more": {"HqDate": "20261203", "HqTime": 95958}}
    q = parse_row("sh600519", row, f)
    assert q.price == 1480 and q.volume == 2_000_000 and q.amount == 2_960_000_000 and q.source_at.hour == 9
    assert parse_row("sh600519", {**row, "more": {"HqDate": "20261203"}}, f).code == "unverified_clock"
    pushed = {**row, "more": {"HqDate": "20261203"}, "pushed_ago": 3.0}
    assert parse_row("sh600519", pushed, f).source_at == datetime(2026, 12, 3, 10, 0, 2, tzinfo=BEIJING)
    old = {**pushed, "more": {"HqDate": "20261202"}}
    assert parse_row("sh600519", old, f).code == "unverified_clock"   # 推送过，但行情日不是今天
    bad = {**row, "snap": {**row["snap"], "Amount": 1}}
    assert parse_row("sh600519", bad, f).code == "invalid"            # 单位核对不上：不猜


def test_tq_restart_when_pushes_stop():
    c = TqQuotes(tdx_root="", phase_of=lambda: "live", restart_gap=300)
    closed = []
    c.close = lambda: closed.append(1)
    c._watch({"since": 200, "pinned_ago": 5})
    assert not closed                                                 # 推送正常
    c._watch({"since": 30, "pinned_ago": None})
    assert not closed                                                 # 刚订上，还在等
    c._watch({"since": 200, "pinned_ago": None})
    assert closed == [1] and c.restarts == 1                          # 盘中 90 秒以上没推送：换新进程
    c._watch({"since": 200, "pinned_ago": 150})
    assert closed == [1]                                              # 5 分钟内不再换
    c2 = TqQuotes(tdx_root="", phase_of=lambda: "closed")
    c2.close = lambda: closed.append(2)
    c2._watch({"since": 900, "pinned_ago": None})
    assert closed == [1]                                              # 收盘后本来就没推送


FAKE_TQ = '''
import json, threading, time
class _TQ:
    """照 2026-12 实测的通达信 TQ：快照没有时刻，扩展行情只有行情日；订阅后推送 {"Code": ...}；不存在的代码返回空。"""
    _callback_lock = threading.RLock()
    _sub_hq_update = []
    def initialize(self, path):
        import os
        if not os.path.exists(path):
            raise RuntimeError("请确认是否打开通达信客户端")
        print("TQ数据接口初始化成功")                # 真的 tqcenter 也往标准输出打字
        self.subs = {}
        self.pushing = {"605378.SH"}                 # 通达信那边还记着上次没退订的
        threading.Thread(target=self._pump, daemon=True).start()
    def _data_callback_transfer(self, data_str):
        code = json.loads(data_str)["Code"]
        cb = self.subs.get(code)
        if cb is None:
            print("未注册该代码对应的回调函数:", code)
            return None
        return cb(data_str)
    def _pump(self):
        while True:
            time.sleep(0.1)
            for code in list(self.pushing):
                self._data_callback_transfer(json.dumps({"Code": code}).encode())
    def subscribe_hq(self, stock_list, callback):
        for c in stock_list:
            self.subs[c] = callback
            self.pushing.add(c)
        return "{}"
    def unsubscribe_hq(self, stock_list):
        for c in stock_list:
            self.subs.pop(c, None)
            self.pushing.discard(c)
        return "{}"
    def get_market_snapshot(self, code):
        if code.startswith("6000"):
            return {}
        return {"Now": "10.50", "LastClose": "10.00", "Open": "10.10", "Max": "10.60", "Min": "10.00", "Volume": "1000",
                "Amount": "105.00"}
    def get_more_info(self, code):
        return {"HqDate": "20261203"}
    def close(self):
        pass
tq = _TQ()
'''


def test_tq_worker_protocol(tmp_path):
    root = tmp_path / "tdx"
    (root / "PYPlugins" / "sys").mkdir(parents=True)
    (root / "PYPlugins" / "user").mkdir(parents=True)
    (root / "PYPlugins" / "sys" / "tqcenter.py").write_text(FAKE_TQ, encoding="utf-8")
    clock = MarketClock(fixed=datetime(2026, 12, 3, 10, 0, 8, tzinfo=BEIJING))
    log = tmp_path / "tq-worker.log"
    c = TqQuotes(tdx_root=str(root), clock=clock, timeout=20, log_path=log)
    with pytest.raises(DataError) as e:                      # 没启用（没有锚点文件）
        c.fetch_quotes(["sh600000"])
    assert e.value.code == "not_enabled"
    (root / "PYPlugins" / "user" / "guhai_atlas_os.py").write_text(ANCHOR_TEXT, encoding="utf-8")
    c.known = lambda syms: {s for s in syms if s != "sz000099"}
    try:
        out = c.fetch_quotes(["sh600000", "sz000001", "sh601398", "sz000099"])
        assert out["sh600000"].code == "missing"                        # TQ 取不到（不存在）
        assert out["sz000099"].code == "missing" and "本地证券表" in out["sz000099"].message
        assert out["sz000001"].code == "unverified_clock"               # 第一次问才订上，还没推送：不能用
        time.sleep(0.5)
        out = c.fetch_quotes(["sh600000", "sz000001", "sh601398"])
        q = out["sz000001"]
        assert q.price == 10.5 and q.volume == 100000 and q.amount == 1_050_000
        assert abs((clock.now() - q.source_at).total_seconds()) < 1     # 来源时钟 = 取数时刻 − 推送距今
        assert out["sh600000"].code == "missing" and c.subs["active"] == 3   # 上证指数 + 两只
        assert c.subs["orphans_dropped"] == 1                           # 上次遗留的订阅退掉了
        h = c.health()
        assert h.ok and h.detail["pinned_ago"] is not None and h.detail["pushes"] > 0
    finally:
        c.close()
    assert "TQ" in log.read_text(encoding="utf-8", errors="replace")     # 打的字进了日志，没混进协议


def test_tencent_parse():
    f = ["1", "贵州茅台", "600519", "1480.00", "1470.00", "1471.00", "20000"] + ["0"] * 23 + ["20261203100005"] + \
        ["0", "0", "1490.00", "1465.00", "1480.00/20000/2960000000", "0", "296000"]
    q = TencentQuotes().parse("sh600519", f, datetime(2026, 12, 3, 10, 0, 8, tzinfo=BEIJING))
    assert q.price == 1480 and q.volume == 2_000_000 and q.amount == 2_960_000_000 and q.name == "贵州茅台"


def test_push_changed_only(cfg, days):
    d = next_weekday(ymd(days[-1]))
    clock = at(d, 10, 5)
    a = Fake(name="a", prices={"sh600000": 15.0}, clock=clock)
    st = built(cfg, clock, [a])

    async def go():
        q = st.quotes.subscribe(asyncio.get_running_loop(), ["sh600000"])
        st.quotes.tick()
        it = await asyncio.wait_for(q.get(), 2)
        assert it["price"] == 15.0
        st.quotes.svc._cache.clear()
        st.quotes.tick()                                     # 没变化：不推
        await asyncio.sleep(0.05)
        assert q.empty()
        a.prices["sh600000"] = 15.2
        st.quotes.svc._cache.clear()
        st.quotes.tick()
        assert (await asyncio.wait_for(q.get(), 2))["price"] == 15.2
        st.quotes.unsubscribe(q)

    asyncio.run(go())
    assert st.quotes.last_tick["wanted"] == 1 and st.quotes.interval() == 3.0


def test_live_calendar_holidays():
    """K 线库之后的日子按工作日推算，去掉休市日表里的（2027 春节：2 月 5 日、8–12 日；调休上班的周日也不开市）。"""
    from atlas_core.calendar import TradingCalendar
    from atlas_os.quotes import live_calendar
    panel = TradingCalendar.from_days([20270201, 20270202, 20270203])
    cal = live_calendar(panel, date(2027, 2, 3))
    assert cal.is_trading(date(2027, 2, 4)) is True
    assert not any(cal.is_trading(date(2027, 2, x)) for x in (5, 8, 9, 10, 11, 12, 13, 14))
    assert cal.is_trading(date(2027, 2, 15)) is True
