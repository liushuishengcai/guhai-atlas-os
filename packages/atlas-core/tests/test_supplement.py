"""vipdoc 还没有的交易日用补充数据（2026-12-02 用户定：当天先用 TDXAPI 已存的日线）：SupplementedReader 和面板库构建。"""
import numpy as np
import pytest

from atlas_core.bars.store import DailyPanel, build_daily_panel
from atlas_core.bars.vipdoc import DAY_DTYPE, SupplementedReader, VipdocReader, is_a_share
from atlas_core.errors import NotFound

DATES = [20261126, 20261127, 20261130]


def _day(path, rows):
    a = np.zeros(len(rows), dtype=DAY_DTYPE)
    for i, (d, c) in enumerate(rows):
        a[i] = (d, round(c * 100), round(c * 100), round(c * 100), round(c * 100), c * 1e6, 1000, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    a.tofile(path)


@pytest.fixture
def vip(tmp_path):
    v = tmp_path / "vipdoc"
    _day(v / "sh" / "lday" / "sh000001.day", [(d, 3000) for d in DATES])
    _day(v / "sh" / "lday" / "sh600000.day", [(d, 10) for d in DATES])
    _day(v / "sz" / "lday" / "sz000001.day", [(d, 12) for d in DATES] + [(20261201, 99)])   # 客户端写到一半：比上证指数多一天
    _day(v / "sh" / "lday" / "sh880301.day", [(d, 1900) for d in DATES])                   # 板块指数：补充数据里没有
    return v


SUP = {20261201: {"sh000001": [3001, 3010, 2990, 3005, 5e8, 8e11], "sh600000": [10.1, 10.3, 10.0, 10.2, 7e7, 7e8],
                  "sz000001": [12.1, 12.3, 12.0, 12.2, 1e8, 1.2e9], "sz001999": [20, 22, 19, 21, 1e6, 2e7]},
       20261127: {"sh600000": [1, 1, 1, 1, 1, 1]}}                                          # vipdoc 已经有的日子：不用


def test_reader_appends_after_vipdoc(vip):
    rd = SupplementedReader(VipdocReader(vip), SUP)
    assert rd.vipdoc_last == 20261130 and rd.days == [20261201]
    b = rd.daily("sh600000")
    assert b.date.tolist() == DATES + [20261201] and b.close.tolist() == [10, 10, 10, 10.2]   # 11-27 仍用 vipdoc
    assert rd.daily("sz000001").close.tolist() == [12, 12, 12, 12.2]                          # vipdoc 多出来的半截不要
    assert rd.daily("sh880301").date.tolist() == DATES                                        # 板块：只到 vipdoc 最后一天
    new = rd.daily("sz001999")                                                                # 今天新上市，vipdoc 还没有文件
    assert new.date.tolist() == [20261201] and new.amount.tolist() == [2e7]
    assert "sz001999" in rd.a_share_symbols() and "sh000001" not in rd.a_share_symbols()
    with pytest.raises(NotFound):
        rd.daily("sh600999")


def test_reader_without_supplement_is_vipdoc(vip):
    rd, base = SupplementedReader(VipdocReader(vip), {}), VipdocReader(vip)
    assert rd.days == [] and rd.daily("sz000001").date.tolist() == base.daily("sz000001").date.tolist()


def test_reader_vipdoc_until(vip):
    rd = SupplementedReader(VipdocReader(vip), {20261130: {"sh000001": [1, 1, 1, 2999, 1, 1]}}, vipdoc_until=20261127)
    assert rd.vipdoc_last == 20261127 and rd.daily("sh000001").close.tolist() == [3000, 3000, 2999]
    assert rd.daily("sh600000").date.tolist() == [20261126, 20261127]


def test_panel_with_supplement(vip, tmp_path):
    rd = SupplementedReader(VipdocReader(vip), SUP)
    build_daily_panel(vip, tmp_path / "panel", start=20261101, reader=rd)
    p = DailyPanel(tmp_path / "panel")
    assert p.dates.tolist() == DATES + [20261201]
    assert p.meta["source"] == "vipdoc+tdxapi" and p.meta["supplement_days"] == [20261201] and p.meta["vipdoc_last"] == 20261130
    c = np.asarray(p.field("close"))
    assert abs(c[-1, p.col_of["sh600000"]] - 10.2) < 1e-5 and abs(c[-1, p.col_of["sz001999"]] - 21) < 1e-5
    assert np.isnan(c[:-1, p.col_of["sz001999"]]).all()
    build_daily_panel(vip, tmp_path / "plain", start=20261101)
    q = DailyPanel(tmp_path / "plain")
    assert q.meta["source"] == "vipdoc" and q.meta["supplement_days"] == [] and q.dates.tolist() == DATES


def test_is_a_share():
    assert is_a_share("sh600000") and is_a_share("sz300750") and is_a_share("bj920001")
    assert not is_a_share("sh000001") and not is_a_share("sh880301") and not is_a_share("sz399006")
