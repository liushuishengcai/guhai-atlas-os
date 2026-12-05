"""财报「何时可用」：公告日次日起；没有公告日按法定截止日次日起；只会晚、不会早。"""
import numpy as np
import pytest

from atlas_core.fundamentals import Financials, parse_tdx_announce, statutory_deadline, usable_from


def test_deadlines():
    assert statutory_deadline(20260331) == 20260430
    assert statutory_deadline(20260630) == 20260831
    assert statutory_deadline(20260930) == 20261031
    assert statutory_deadline(20251231) == 20260430          # 年报：次年 4 月 30 日
    with pytest.raises(ValueError):
        statutory_deadline(20260515)


def test_parse_tdx_announce():
    assert parse_tdx_announce(261031.0, 20260930) == 20261031
    assert parse_tdx_announce(260417, 20251231) == 20260417
    assert parse_tdx_announce(990420, 19981231) == 19990420     # 90 年代
    assert parse_tdx_announce(1231.0, 20001231) is None         # 等于报告期末：不合理（早年数据常见）
    assert parse_tdx_announce(10630, 20010630) is None
    assert parse_tdx_announce(0, 20260930) is None
    assert parse_tdx_announce(None, 20260930) is None
    assert parse_tdx_announce(261341, 20260930) is None         # 13 月
    assert parse_tdx_announce(290101, 20260930) is None         # 晚了两年多


def test_usable_from_never_early():
    assert usable_from(20260930, 20261031) == (20261101, "announce")    # 公告当天盘后才发布：次日起
    assert usable_from(20251231, None) == (20260501, "deadline")


def test_asof_picks_latest_visible_period():
    f = Financials(symbols=np.array(["sh600519"] * 3 + ["sz000001"]),
                   period=np.array([20251231, 20260331, 20260630, 20260630], dtype=np.int32),
                   announce=np.array([20260320, 20260425, 0, 20260820], dtype=np.int32),
                   usable=np.array([20260321, 20260426, 20260901, 20260821], dtype=np.int32),
                   fields=np.array([1, 314], dtype=np.int16),
                   values=np.array([[50.0, 0], [20.0, 0], [35.0, 0], [1.0, 0]], dtype=np.float32))
    assert f.asof("sh600519", 20260420, 1) == (20251231, 50.0)     # 一季报 4-25 才公布，4-20 只能看到年报
    assert f.asof("sh600519", 20260426, 1) == (20260331, 20.0)
    assert f.asof("sh600519", 20260831, 1) == (20260331, 20.0)     # 半年报没有公告日：截止日次日才可用
    assert f.asof("sh600519", 20260901, 1) == (20260630, 35.0)
    assert f.asof("sh600519", 20260101, 1) is None
