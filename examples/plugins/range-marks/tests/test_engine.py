from pathlib import Path

from atlas_examples_range_marks.engine import swings
from atlas_sdk.testing import Plugin, run_golden, sample_bars

ROOT = Path(__file__).resolve().parents[1]


def test_swings_on_a_hand_made_series():
    high = [1, 2, 3, 9, 3, 2, 1, 2, 3, 4, 5, 4]
    low = [x - 0.5 for x in high]
    low[6] = 0.1
    pts = swings(high, low, k=2)
    assert (3, "high", 9) in pts
    assert (6, "low", 0.1) in pts
    assert all(2 <= i < len(high) - 2 for i, _, _ in pts)     # 最近 k 根还没确认，不标


def test_confirmed_points_do_not_change():
    """多给几根 K 线，已经确认的波段点不变（不重画）。"""
    p = Plugin(ROOT)
    full = sample_bars(300, seed=7)
    early = p.engine(full.head(250))["swings"]
    late = p.engine(full)["swings"]
    late_t = {(s["t"], s["kind"]) for s in late}
    first_t = late[0]["t"]
    assert all((s["t"], s["kind"]) in late_t for s in early if s["t"] >= first_t)


def test_range():
    bars = sample_bars(100, seed=2)
    r = Plugin(ROOT).engine(bars)["range"]
    assert r["n"] == 60
    assert r["hi"] == round(float(max(bars.high[-60:])), 2)
    assert r["lo"] == round(float(min(bars.low[-60:])), 2)


def test_golden():
    """金样：同样输入逐字节相同（改了算法要重新确认后再写金样：atlas_sdk.testing.write_golden）。"""
    res = run_golden(ROOT)
    assert res and all(r.ok for r in res), [r.detail for r in res if not r.ok]
