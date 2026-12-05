"""指数日线成交量单位：面板库的指数文件原样存 vipdoc 的「手」，读取时换成股（和个股日线、盘中报价一致，旧系统同样做法）；
周、月、季线由日线汇总也是股；文件里标了 volume_unit="shares" 的不再乘；没有成交量的旧版本给 NaN（不拿 0 冒充）。"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from atlas_core.bars.corp import _index_bars, _index_cache, panel_bars
from atlas_core.bars.resample import resample
from atlas_core.bars.vipdoc import INDEX_LOT, index_day_volume_mult

DATES = np.array([20261116, 20261117, 20261118, 20261119, 20261120, 20261123, 20261124], dtype=np.int32)


def _panel(tmp_path, with_volume=True, unit=None):
    d = tmp_path / "panel"
    d.mkdir(exist_ok=True)
    n = DATES.size
    close = np.array([[3400.0 + i, 10000.0 + i] for i in range(n)])
    arrs = {f: close for f in ("open", "high", "low", "close")}
    arrs["amount"] = np.array([[6.0e11, 7.0e11]] * n)
    if with_volume:
        arrs["volume"] = np.array([[4.5e8, 5.4e8]] * n)              # 手：额÷量≈1300 元
    extra = {"volume_unit": np.array(unit)} if unit else {}
    np.savez(d / "index_daily.npz", symbols=np.array(["sh000001", "sz399001"]), names=np.array(["上证指数", "深证成指"]),
             **arrs, **extra)
    _index_cache.clear()
    return SimpleNamespace(dir=d, dates=DATES, col_of={})


def test_index_daily_volume_in_shares(tmp_path):
    p = _panel(tmp_path)
    b = _index_bars(p, "sh000001", None)
    assert b.volume.tolist() == [4.5e10] * DATES.size                 # 手 × 100
    assert b.amount.tolist() == [6.0e11] * DATES.size                 # 额不动
    # 额÷量落在点位以下的「元/股」量级（个股是股价），不再是 1300 多
    assert 5 < float(b.amount[-1] / b.volume[-1]) < 50
    # panel_bars（K 线接口、插件取数都走它）同样是股；limit 截尾不影响
    b2 = panel_bars(p, "sz399001", limit=3)
    assert b2.volume.tolist() == [5.4e10] * 3


def test_resampled_periods_same_unit(tmp_path):
    """周线 = 当周日线量之和，都是股；最后一根不会和盘中报价（股）差 100 倍。"""
    p = _panel(tmp_path)
    d = panel_bars(p, "sh000001")
    w = resample(d, "1w")
    assert w.volume.tolist() == [4.5e10 * 5, 4.5e10 * 2]
    for per in ("1mo", "1q"):
        assert float(resample(d, per).volume.sum()) == pytest.approx(float(d.volume.sum()))


def test_marked_shares_not_converted_twice(tmp_path):
    p = _panel(tmp_path, unit="shares")
    assert _index_bars(p, "sh000001", None).volume.tolist() == [4.5e8] * DATES.size
    assert index_day_volume_mult({}) == INDEX_LOT == 100.0
    assert index_day_volume_mult({"volume_unit": np.array("lots")}) == 100.0
    assert index_day_volume_mult({"volume_unit": np.array("shares")}) == 1.0


def test_old_version_without_volume_is_nan(tmp_path):
    p = _panel(tmp_path, with_volume=False)
    b = _index_bars(p, "sh000001", None)
    assert np.isnan(b.volume).all() and b.close.size == DATES.size
