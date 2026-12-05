"""通达信本地数据：证券名称、建库、K 线（日线、周线、5 分钟、30 分钟）。"""
from datetime import datetime

import numpy as np
import pytest

from atlas_core.clock import BEIJING

from atlas_core.errors import DataError, NotFound
from atlas_core.plugin.contract import Bars

from atlas_os.bars import BarService, resample_30m
from atlas_os.build import build_panel
from atlas_os.tdx import TdxLocal


def test_names_and_securities(tdx_root):
    t = TdxLocal(tdx_root)
    names = t.names()
    assert names["sh600519"] == "贵州茅台" and names["sz000001"] == "平安银行"
    secs = {r["symbol"]: r for r in t.securities()}
    assert secs["sh510300"]["kind"] == "fund"              # 场内基金进证券表
    assert "sz159915" not in secs                          # 通达信里没有日线的（认购款、场外份额）不收
    assert secs["sz000005"]["is_st"] == 1 and secs["sh600000"]["is_st"] == 0
    assert secs["sh000001"]["kind"] == "index" and secs["sh000300"]["name"] == "沪深300"   # 没有文件的常驻指数用内置名
    # 行业：研究行业一级；没有研究行业的用通达信行业一级；行业文件里没有的留空
    assert secs["sh600519"]["industry"] == "食品饮料" and secs["sh600000"]["industry"] == "银行"
    assert secs["sz000001"]["industry"] == "金融" and secs["sz000005"]["industry"] == "房地产"
    assert secs["sh510300"]["industry"] == "基金"


def test_industries_missing_files(tdx_root):
    (tdx_root / "incon.dat").unlink()
    assert TdxLocal(tdx_root).industries() == {}           # 行业只是展示用：缺文件就空着，不报错
    assert all(r.get("industry", "") in ("", "基金") for r in TdxLocal(tdx_root).securities())


def test_fund_bars(tdx_root, tmp_path, days):
    build_panel(tdx_root, tmp_path / "panel", start=20260101)
    svc = BarService(tmp_path / "panel", tdx_root / "vipdoc")
    d = svc.load("sh510300", "1d", "qfq", 5)
    assert d["adjust"] == "none" and d["close"][-1] == pytest.approx(4.1 + (len(days) - 1) * 0.001)   # ÷1000，不复权
    assert d["volume"][-1] == 2_000_000
    w = svc.load("sh510300", "1w", "qfq", 600)
    assert w["close"][-1] == d["close"][-1]
    with pytest.raises(NotFound):
        svc.load("sz159915", "1d", "qfq", 5)                # 通达信没下载日线：如实报没有
    from atlas_core.bars.vipdoc import DAY_DTYPE
    f = tdx_root / "vipdoc" / "sz" / "lday" / "sz159915.day"
    # 成交量按「手」存的（2026-12-03 实测 159915 就是）：额 ÷ 量 = 价 × 100 → 换成份
    a = np.zeros(len(days), dtype=DAY_DTYPE)
    for i, x in enumerate(days):
        a[i] = (x, 2500, 2520, 2480, 2500, 2.5 * 2e6, 20_000, 0)
    a.tofile(f)
    d = svc.load("sz159915", "1d", "qfq", 5)
    assert d["close"][-1] == 2.5 and d["volume"][-1] == 2_000_000
    # 同一个文件里：前面按份存、有一天超过 21 亿份（无符号）、后面量太大改按手存（2026-12-03 实测 159915 的样子）
    n = len(days)
    for i, x in enumerate(days):
        shares = 3_000_000_000 if i == 5 else 2_000_000
        stored = shares if i < n - 10 else shares // 100
        a[i] = (x, 2500, 2520, 2480, 2500, 2.5 * shares, 0, 0)
        a["volume"][i] = np.array([stored], dtype=np.uint32).view(np.int32)[0]
    a.tofile(f)
    d = svc.load("sz159915", "1d", "qfq", 600)
    assert d["volume"][5] == 3_000_000_000 and d["volume"][-1] == 2_000_000 and d["volume"][0] == 2_000_000
    # 倍数对不上（文件里其实是 ×100 存的）：报 invalid，不猜
    for i, x in enumerate(days):
        a[i] = (x, 250, 252, 248, 250, 2.5 * 2e6, 2_000_000, 0)
    a.tofile(f)
    with pytest.raises(DataError) as e:
        svc.load("sz159915", "1d", "qfq", 5)
    assert e.value.code == "invalid"


def test_check(tdx_root, tmp_path, days):
    c = TdxLocal(tdx_root).check()
    assert c["ok"] and c["vipdoc"] and not c["gbbq"] and c["minute5"] and c["last_day"] == days[-1]
    assert not TdxLocal(tmp_path / "nope").check()["ok"]


def test_build_and_bars(tdx_root, tmp_path, days):
    root = tmp_path / "panel"
    steps = build_panel(tdx_root, root, start=20260101)
    assert steps["panel"]["symbols"] == 2 and steps["panel"]["dates"] == len(days)
    assert steps["events"]["gbbq"] == 0 and steps["calendar"]["days"] == len(days)
    assert (root / "CURRENT").exists()
    svc = BarService(root, tdx_root / "vipdoc")
    d = svc.load("sh600000", "1d", "qfq", 5)
    assert len(d["t"]) == 5 and d["close"][-1] == pytest.approx(10 + (len(days) - 1) * 0.1)
    w = svc.load("sh600000", "1w", "qfq", 600)
    weeks = {datetime(x // 10000, x // 100 % 100, x % 100).isocalendar()[:2] for x in days}
    assert len(w["t"]) == len(weeks) and w["close"][-1] == d["close"][-1]
    idx = svc.load("sh000001", "1d", "none", 3)
    assert idx["close"][-1] == 3000 + len(days) - 1
    with pytest.raises(NotFound):
        svc.load("sh688888", "1d", "qfq", 10)
    m5 = svc.load("sh600000", "5m", "qfq", 2000)
    assert len(m5["t"]) == 48 and m5["forming"] is None
    m30 = svc.load("sh600000", "30m", "none", 2000)
    assert len(m30["t"]) == 8
    with pytest.raises(NotFound):
        svc.load("sz000001", "5m", "qfq", 100)              # 没下载分钟线：报错，不给空数组


def test_build_twice_keeps_versions(tdx_root, tmp_path):
    root = tmp_path / "panel"
    build_panel(tdx_root, root, start=20260101)
    v2 = build_panel(tdx_root, root, start=20260101)["published"]
    assert (root / "CURRENT").read_text() == v2


def test_resample_30m_boundaries():
    # 2026-12-02 北京时间的几根 5 分钟线：9:35、10:00（同属 10:00 段）、10:05（10:30 段）、13:05（13:30 段）
    base = int(datetime(2026, 12, 2, tzinfo=BEIJING).timestamp())
    mins = [575, 600, 605, 785]
    t = np.array([base + m * 60 for m in mins], dtype=np.int64)
    one = np.array([1.0, 2.0, 3.0, 4.0])
    b = resample_30m(Bars("sh600000", "5m", t, one, one + 1, one - 1, one, one * 10, one * 100))
    ends = [((x + 8 * 3600) % 86400) // 60 for x in b.t]
    assert ends == [600, 630, 810]
    assert b.open.tolist() == [1.0, 3.0, 4.0] and b.close.tolist() == [2.0, 3.0, 4.0]
    assert b.high.tolist() == [3.0, 4.0, 5.0] and b.volume.tolist() == [30.0, 30.0, 40.0]
