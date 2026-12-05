"""市场阶段表（20% 规则、短波段并掉、震荡、风格、首尾相接）和分阶段报告（阶段切分、三类汇总、压力区间、
牛熊覆盖度从第一次有信号算起、风格暴露）。"""
from pathlib import Path

import numpy as np
import pytest

from atlas_core.backtest.phases import (RULES, compute_phases, merge_short, phase_report, style_exposure, table_hash,
                                        turning_points)


def path(*legs, start=100.0):
    """按 (目标价, 天数) 一段段线性走出一条收盘价。"""
    out = [start]
    for target, n in legs:
        out += list(np.linspace(out[-1], target, n + 1)[1:])
    return np.array(out)


def dates(n):
    return np.arange(20050104, 20050104 + n, dtype=np.int64)      # 只是编号


R = {**RULES, "start": 0}


def test_turning_points_20pct():
    c = path((130, 50), (100, 50), (125, 50))                    # 涨 30% → 跌 23% → 涨 25%
    pts = turning_points(c, 0.2)
    assert [k for _, k in pts] == ["trough", "peak", "trough"]
    assert pts[1][0] == 50 and pts[2][0] == 100
    c2 = path((115, 50), (100, 50), (112, 50))                   # 都不到 20%：没有转折点
    assert turning_points(c2, 0.2) == []


def test_short_rally_inside_bear_is_merged():
    # 高点 200 → 跌到 120 → 10 天急涨 25% 到 150 → 再跌到 80：中间那段反弹不到 80 天，并掉
    c = path((200, 100), (120, 100), (150, 10), (80, 100), (130, 120), start=100)
    pts = turning_points(c, 0.2)
    assert len(pts) == 5
    m = merge_short(c, pts, 80)
    assert [k for _, k in m] == ["trough", "peak", "trough"] and c[m[1][0]] == 200 and c[m[2][0]] == 80


def test_phases_contiguous_with_range_prefix():
    # 低点 100 后在 100～108 之间磨 100 天，再涨到 160：前一截是震荡，后一截是牛市；之后跌 30% 是熊市
    flat = [(108, 25), (100, 25), (108, 25), (101, 25)]
    c = path((130, 40), (100, 40), *flat, (160, 60), (112, 60), start=100)
    d = dates(c.size)
    ph = compute_phases(d, c, {}, R)
    kinds = [p["kind"] for p in ph]
    assert "range" in kinds and kinds[-1] == "bear" and kinds.count("bull") >= 1
    for a, b in zip(ph, ph[1:]):                                 # 首尾相接，相邻不同类
        assert int(np.searchsorted(d, b["start"])) == int(np.searchsorted(d, a["end"])) + 1
        assert a["kind"] != b["kind"]
    assert ph[0]["start"] == d[0] and ph[-1]["end"] == d[-1] and ph[-1]["ongoing"]
    rng = [p for p in ph if p["kind"] == "range"][0]
    assert rng["days"] >= R["min_range"] and abs(rng["index_return"]) < 0.10


def test_style_large_small():
    c = path((150, 100), (100, 100))
    d = dates(c.size)
    big = (d, path((180, 100), (110, 100)))
    small = (d, path((130, 100), (70, 100)))
    ph = compute_phases(d, c, {"sh000300": big, "sh000852": small}, R)
    bull = [p for p in ph if p["kind"] == "bull"][0]
    assert bull["style"] == "large" and bull["large_return"] > bull["small_return"] + 0.1


def test_hash_ignores_ongoing_end():
    c = path((150, 100), (100, 100), (110, 30))
    d = dates(c.size)
    a = compute_phases(d, c, {}, R)
    b = compute_phases(d[:-5], c[:-5], {}, R)
    assert a[-1]["end"] != b[-1]["end"]
    assert table_hash(a, [], R) == table_hash(b, [], R)
    assert table_hash(a, [{"name": "x", "start": 1, "end": 2}], R) != table_hash(a, [], R)


def _table():
    return {"version": 3, "hash": "h", "phases": [
        {"start": 1, "end": 10, "kind": "bull", "style": "even", "index_return": 0.3},
        {"start": 11, "end": 20, "kind": "bear", "style": "large", "index_return": -0.3},
        {"start": 21, "end": 30, "kind": "range", "style": "even", "index_return": 0.0, "ongoing": True}],
        "stress": [{"name": "股灾", "start": 12, "end": 15}, {"name": "以后", "start": 40, "end": 50}]}


def test_phase_report_split_and_coverage():
    d = np.arange(1, 31)
    eq = np.concatenate([np.linspace(100, 120, 10), np.linspace(120, 90, 10), np.full(10, 90.0)])
    bench = np.concatenate([np.linspace(100, 130, 10), np.linspace(130, 91, 10), np.full(10, 91.0)])
    sells = np.zeros(30, dtype=int)
    sells[[3, 12, 13]] = 1
    r = phase_report(d, eq, bench, sells, _table(), eff_start=1)
    p = {x["kind"]: x for x in r["phases"]}
    assert p["bull"]["return"] == pytest.approx(0.2) and p["bull"]["trades"] == 1
    assert p["bear"]["return"] == pytest.approx(90 / 120 - 1) and p["bear"]["trades"] == 2      # 起点取前一天收盘
    assert p["bear"]["bench"] == pytest.approx(91 / 130 - 1) and p["bear"]["excess"] == pytest.approx(90 / 120 - 91 / 130)
    assert r["coverage"]["ok"] and r["version"] == 3
    assert r["kinds"]["bull"]["return"] == pytest.approx(0.2) and r["kinds"]["range"]["return"] == pytest.approx(0.0)
    s = {x["name"]: x for x in r["stress"]}
    assert s["股灾"]["covered"] == "full" and s["以后"]["covered"] == "none"
    # 从第 5 天才开始回测：牛市只覆盖了一部分 → 覆盖度不够
    r2 = phase_report(d[4:], eq[4:], bench[4:], sells[4:], _table(), eff_start=5)
    assert r2["phases"][0]["covered"] == "part" and not r2["coverage"]["ok"]
    # 回测区间够，但策略第 12 天才第一次出现买入信号（例如用到的数据从那时才有）：也不算覆盖
    r3 = phase_report(d, eq, bench, sells, _table(), eff_start=12)
    assert not r3["coverage"]["bull"] and not r3["coverage"]["bear"]
    assert not phase_report(d, eq, bench, sells, _table(), eff_start=None)["coverage"]["ok"]


def test_style_exposure():
    d = np.arange(1, 11)
    rank = np.zeros((10, 4), dtype=np.uint16)
    rank[:, :] = [1, 2, 3, 4]                                    # 第 0 列最大，第 3 列最小
    trades = [(2, 3, "B", 10, 100, "signal"), (6, 3, "S", 11, 100, "max_hold"), (5, 2, "B", 10, 100, "signal")]
    r = style_exposure(trades, d, rank, ["a", "b", "c", "e"], {"e": "银行", "c": "银行"})
    assert r["hold_days"] == 4 + 6 and r["cap_pct"] == pytest.approx((4 * 0 + 6 * (1 / 3)) / 10)
    assert r["small"] and r["one_industry"] and r["industries"][0] == {"name": "银行", "share": 1.0}
    assert style_exposure([], d, rank, ["a"], None) == {"hold_days": 0}


PANEL = Path(__file__).resolve().parents[3] / "var" / "panel" / "daily"


@pytest.mark.skipif(not (PANEL / "CURRENT").exists(), reason="没有本地面板库")
def test_real_index_matches_reference_periods():
    """真实上证指数：2008 年在熊市、2014 年底到 2015 年 5 月在牛市、2015 年 7 月在熊市（参考阶段，以规则为准）。"""
    from atlas_core.backtest.phases import build_table
    t = build_table(PANEL / (PANEL / "CURRENT").read_text().strip())
    ph = t["phases"]
    assert ph[0]["start"] == 20050104 and ph[-1]["ongoing"]

    def at(day):
        return [p["kind"] for p in ph if p["start"] <= day <= p["end"]][0]
    assert at(20080601) == "bear" and at(20141201) == "bull" and at(20150515) == "bull" and at(20150710) == "bear"
    assert at(20070301) == "bull" and at(20131015) == "range"
