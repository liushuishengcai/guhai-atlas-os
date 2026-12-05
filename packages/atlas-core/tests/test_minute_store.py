"""全市场分钟线库：只追加更新的、同一时刻不改、只留最近 KEEP 根、取不到数据的记下来、只读打开不能写。"""
import sqlite3

import numpy as np
import pytest

from atlas_core.bars import minute_store
from atlas_core.bars.minute_store import MinuteStore


def rows(ts, base=10.0):
    return [[t, base, base + 1, base - 1, base + 0.5, 100.0, 1000.0] for t in ts]


def test_merge_appends_only_newer(tmp_path):
    s = MinuteStore(tmp_path / "m.sqlite3")
    assert s.merge({"sh600000": rows([3, 1, 2]), "sz000001": []}) == 1
    b = s.get("sh600000")
    assert b["t"].tolist() == [1, 2, 3] and b["t"].dtype == np.int64 and b["close"].tolist() == [10.5] * 3
    assert s.merge({"sh600000": rows([2, 3], base=99.0)}) == 0              # 已有的时刻不改
    assert s.merge({"sh600000": rows([3, 4, 4], base=20.0)}) == 1           # 只接比最后一根新的，同一时刻只留一根
    b = s.get("sh600000")
    assert b["t"].tolist() == [1, 2, 3, 4] and b["close"].tolist() == [10.5, 10.5, 10.5, 20.5]
    assert s.last() == {"sh600000": 4} and s.get("sz000001") is None


def test_keep_and_empty_and_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(minute_store, "KEEP", 5)
    s = MinuteStore(tmp_path / "m.sqlite3")
    s.merge({"sh600000": rows(range(1, 9))})
    assert s.get("sh600000")["t"].tolist() == [4, 5, 6, 7, 8]
    s.mark_empty(["sh900001"], 100)
    assert s.last()["sh900001"] == 100
    s.merge({"sh900001": rows([200])})                                     # 后来有数据了：从空名单里拿掉
    assert s.last()["sh900001"] == 200
    s.set_meta(day="2026-11-20", share=0.99)
    assert s.meta() == {"day": "2026-11-20", "share": "0.99"}


def test_readonly(tmp_path):
    MinuteStore(tmp_path / "m.sqlite3").merge({"sh600000": rows([1])})
    ro = MinuteStore(tmp_path / "m.sqlite3", readonly=True)
    assert ro.get("sh600000")["t"].tolist() == [1]
    with pytest.raises(sqlite3.OperationalError):
        ro.merge({"sh600000": rows([2])})
