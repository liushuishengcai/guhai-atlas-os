"""M1 数据层：除权除息、股本、前复权、事件合并、ST 推断、漏除权处理。"""
import numpy as np
import pytest

from atlas_core.bars.corp import build_corp_layers, merge_events, neutralize_missing_events, qfq_affine
from atlas_core.bars.gbbq import GBBQ_DTYPE, default_path, read_gbbq, symbols_of
from atlas_core.bars.quality import classify_jumps
from atlas_core.bars.st import NOT_ST, ST, UNKNOWN, infer_columns
from atlas_core.bars.store import DailyPanel, build_daily_panel
from atlas_core.bars.vipdoc import DAY_DTYPE

DATES = [20231226, 20231227, 20231228, 20240102, 20240103, 20240104, 20240105, 20240108, 20240109]


def _day(path, rows):
    a = np.zeros(len(rows), dtype=DAY_DTYPE)
    for i, (d, o, h, l, c) in enumerate(rows):
        a[i] = (d, round(o * 100), round(h * 100), round(l * 100), round(c * 100), 1e6, 1000, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    a.tofile(path)


def _ev(sym, date, cat, f1=0, f2=0, f3=0, f4=0):
    mk = {"sz": 0, "sh": 1, "bj": 2}[sym[:2]]
    return (mk, sym[2:].encode(), date, cat, f1, f2, f3, f4)


@pytest.fixture
def panel(tmp_path):
    vip = tmp_path / "vipdoc"
    _day(vip / "sh" / "lday" / "sh000001.day", [(d, 3000, 3000, 3000, 3000) for d in DATES])
    # 600000：01-04 每 10 股派 10 元送 10 股（参考价 (20-1)/2 = 9.5）；01-08 收盘 8.0 是一次漏记的除权（跌 -16%）
    _day(vip / "sh" / "lday" / "sh600000.day",
         [(20231226, 20, 20, 20, 20), (20231227, 20, 20, 20, 20), (20231228, 20, 20, 20, 20),
          (20240102, 20, 20, 20, 20), (20240103, 20, 20, 20, 20), (20240104, 9.5, 9.6, 9.4, 9.6),
          (20240105, 9.6, 9.6, 9.5, 9.5), (20240108, 8.0, 8.0, 8.0, 8.0), (20240109, 8.1, 8.2, 8.0, 8.1)])
    build_daily_panel(vip, tmp_path / "panel", start=20231201)
    ev = np.array([_ev("sh600000", 20240104, 1, f1=10, f3=10),
                   _ev("sh600000", 20230101, 5, 100, 1000, 100, 1000),       # 面板之前的股本
                   _ev("sh600000", 20240105, 5, 100, 1000, 200, 2000)], dtype=GBBQ_DTYPE)
    build_corp_layers(tmp_path / "panel", ev)
    return tmp_path / "panel"


def test_ex_ref_cash_mult_and_adj_factor(panel):
    p = DailyPanel(panel)
    col = lambda f: np.asarray(p.field(f)[3:, 0], dtype=float)        # 从 2024-01-02 起看
    assert np.isnan(float(p.field("ex_ref")[0, 0])) and col("ex_ref")[1] == 20
    assert abs(col("ex_ref")[2] - 9.5) < 1e-6                        # 除权参考价
    assert abs(col("cash_div")[2] - 1.0) < 1e-6 and col("share_mult")[2] == 2.0
    adj = col("adj_factor")
    assert adj[0] == 1 and abs(adj[2] - 20 / 9.5) < 1e-5 and abs(adj[3] - adj[2]) < 1e-7
    sh = col("shares_total")
    assert sh[0] == 1000 and sh[2] == 1000 and sh[3] == 2000         # 变动日起生效，之前不回填


def test_neutralize_missing_event(panel):
    p = DailyPanel(panel)
    k = classify_jumps(p)
    assert np.nonzero(k["suspect"][:, 0])[0].tolist() == [7]          # 01-08 跌 15.8%
    mask = k["suspect"]
    del p, k                      # Windows：文件被内存映射时不能替换，先释放
    import gc; gc.collect()
    n = neutralize_missing_events(panel, mask)
    p = DailyPanel(panel)
    assert n == 1 and bool(np.load(panel / "corp_inferred.npy")[7, 0])
    assert abs(float(p.field("ex_ref")[7, 0]) - 8.0) < 1e-6                         # 当天涨跌幅记为 0
    assert abs(float(p.field("share_mult")[7, 0]) - 9.5 / 8.0) < 1e-6              # 持仓价值不变
    adj = np.asarray(p.field("adj_factor")[:, 0], dtype=float)
    hfq = np.asarray(p.field("close")[:, 0], dtype=float) * adj
    assert abs(hfq[7] / hfq[6] - 1) < 1e-6


def test_qfq_affine_order_matches_old_formula():
    dates = np.array([20240102, 20240103, 20240104])
    raw = np.array([20.0, 10.0, 4.0])
    ev = np.array([_ev("sh600000", 20240103, 1, f1=10, f3=10), _ev("sh600000", 20240104, 1, f1=2, f3=10)], dtype=GBBQ_DTYPE)
    q = qfq_affine(raw, dates, ev, as_of=20240104)
    # 第一天：先经第一次 (20-1)/2=9.5，再经第二次 (9.5-0.2)/2=4.65
    assert abs(q[0] - 4.65) < 1e-9 and abs(q[1] - (10 - 0.2) / 2) < 1e-9 and q[2] == 4.0
    assert qfq_affine(raw, dates, ev, as_of=20240103)[0] == 9.5      # 不用 as_of 之后的事件


def test_merge_events_prefers_local():
    local = np.array([_ev("sh600000", 20240104, 1, f1=1.234567)], dtype=GBBQ_DTYPE)
    extra = np.array([_ev("sh600000", 20240104, 1, f1=1.23), _ev("sz000002", 20240105, 1, f3=3)], dtype=GBBQ_DTYPE)
    m, src = merge_events(local, extra)
    assert m.size == 2 and src.tolist() == ["gbbq", "extra"]
    assert abs(float(m[0]["f1"]) - 1.234567) < 1e-6 and symbols_of(m).tolist() == ["sh600000", "sz000002"]


def test_st_inference_segments():
    # 第 1、3 天封在 +5%（10.5、10.71）、期间没有越界 → 第 1–3 天为 ST；第 4 天最高 11.4 超过 +5% → 之后非 ST
    dates = np.arange(20200101, 20200108)
    c = np.array([10, 10.5, 10.2, 10.71, 11.4, 11.3, 11.2])[:, None]
    h = np.array([10, 10.5, 10.3, 10.71, 11.4, 11.4, 11.3])[:, None]
    l = c - 0.05
    ref = np.r_[np.nan, c[:-1, 0]][:, None]
    st, segs = infer_columns(dates, ["sh600000"], c, h, l, ref, min_seals=2)
    assert st[:, 0].tolist() == [UNKNOWN, ST, ST, ST, NOT_ST, NOT_ST, NOT_ST] and segs == 1
    st1, _ = infer_columns(dates, ["sh688001"], c, h, l, ref)                 # 科创板无法推断
    assert (st1 == UNKNOWN).all()


@pytest.mark.skipif(not default_path().exists(), reason="本机没有通达信 gbbq")
def test_real_gbbq_decodes():
    r = read_gbbq(default_path())
    s = symbols_of(r)
    m = (s == "sh600519") & (r["date"] == 20250626) & (r["category"] == 1)
    assert r.size > 100_000 and m.sum() == 1 and abs(float(r[m]["f1"][0]) - 276.73) < 1e-3


def test_versioned_publish_and_reopen(tmp_path):
    from atlas_core.bars.store import current_version, new_version_dir, prune, publish
    vip = tmp_path / "vipdoc"
    _day(vip / "sh" / "lday" / "sh000001.day", [(d, 3000, 3000, 3000, 3000) for d in DATES])
    _day(vip / "sh" / "lday" / "sh600000.day", [(d, 10, 10, 10, 10) for d in DATES])
    root = tmp_path / "daily"
    v1 = new_version_dir(root, 1)
    build_daily_panel(vip, v1, start=20231201)
    publish(root, v1)
    p1 = DailyPanel(root)
    assert p1.version == v1.name and current_version(root) == v1.name
    import time
    time.sleep(1.1)                                   # 版本名精确到秒
    v2 = new_version_dir(root, 2)
    build_daily_panel(vip, v2, start=20231201)
    assert p1.reopen_if_changed() is p1               # 还没发布，不切换
    publish(root, v2)
    p2 = p1.reopen_if_changed()
    assert p2 is not p1 and p2.version == v2.name
    p1.field("close")                                 # 让 p1 映射着 v1 的文件
    first = prune(root, keep=1)                       # Windows 上删不掉，跳过，不报错
    del p1
    import gc; gc.collect()
    assert v1.name in first + prune(root, keep=1) and v2.exists() and not v1.exists()
