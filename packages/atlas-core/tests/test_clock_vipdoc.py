from datetime import datetime, timezone

import numpy as np
import pytest

from atlas_core.bars.vipdoc import DAY_DTYPE, read_day_file
from atlas_core.clock import BEIJING, MarketClock, to_beijing
from atlas_core.errors import NotFound


def test_clock_is_beijing_regardless_of_local_tz():
    utc = datetime(2026, 11, 20, 1, 45, tzinfo=timezone.utc)   # 北京 09:45
    c = MarketClock(fixed=utc)
    assert c.now().utcoffset().total_seconds() == 8 * 3600
    assert c.now().hour == 9 and c.now().minute == 45
    assert c.in_session()
    assert not MarketClock(fixed=datetime(2026, 11, 21, 2, 0, tzinfo=timezone.utc)).in_session()  # 周六


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        to_beijing(datetime(2026, 1, 1))


def _write(path, rows):
    a = np.zeros(len(rows), dtype=DAY_DTYPE)
    for i, (d, o, h, l, c) in enumerate(rows):
        a[i] = (d, o, h, l, c, 1e6, 10000, 0)
    a.tofile(path)


def test_read_day_file_cleans_bad_and_duplicate_rows(tmp_path):
    p = tmp_path / "sh600000.day"
    _write(p, [
        (20240102, 1000, 1100, 990, 1050),
        (20240103, 1050, 1060, 1000, 1010),
        (20240103, 1050, 1070, 1000, 1020),   # 同日重复：保留最后一条
        (0, 0, 0, 0, 0),                      # 未写完的全零尾记录
        (20240104, 1000, 900, 950, 980),      # 高 < 低：坏记录
    ])
    b = read_day_file(p)
    assert b.date.tolist() == [20240102, 20240103]
    assert b.close.tolist() == [10.5, 10.2]


def test_volume_is_unsigned_and_lot_days_converted(tmp_path):
    """成交量是无符号 32 位：超过 21.5 亿股不能读成负数；超过 42.9 亿股的那天通达信存「手」，A 股按价格核对后换成股。"""
    a = np.zeros(3, dtype=DAY_DTYPE)
    a[0] = (20251013, 250, 260, 245, 255, 2.5 * 3_000_000_000, 3_000_000_000, 0)   # 30 亿股：以前读成负数
    a[1] = (20251014, 255, 270, 250, 260, 2.6 * 5_000_000_000, 50_000_000, 0)      # 50 亿股，存成 5000 万手
    a[2] = (20251015, 260, 262, 255, 258, 2.58 * 1_000_000, 1_000_000, 0)          # 平常的一天
    p = tmp_path / "sh600010.day"
    a.tofile(p)
    b = read_day_file(p)
    assert b.volume.tolist() == [3_000_000_000.0, 5_000_000_000.0, 1_000_000.0]
    # 指数、板块本来就存「手」：不做换算
    q = tmp_path / "sh000001.day"
    a.tofile(q)
    assert read_day_file(q).volume.tolist() == [3_000_000_000.0, 50_000_000.0, 1_000_000.0]


def test_missing_file_is_structured_error(tmp_path):
    with pytest.raises(NotFound) as e:
        read_day_file(tmp_path / "nope.day")
    assert e.value.code == "not_found"
