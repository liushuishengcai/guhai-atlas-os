"""测试用的假通达信目录（vipdoc 日线、5 分钟线、证券名称文件）和隔离的数据目录。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from atlas_core.bars.vipdoc import DAY_DTYPE, MIN_DTYPE

from atlas_os import config as config_mod
from atlas_os.tdx import TNF_HEADER, TNF_NAME_AT, TNF_RECORD


def trading_days(n: int, start=date(2026, 9, 1)) -> list[int]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.year * 10000 + d.month * 100 + d.day)
        d += timedelta(days=1)
    return out


DAYS = trading_days(40)


def write_day(path, rows):
    a = np.zeros(len(rows), dtype=DAY_DTYPE)
    for i, (d, c) in enumerate(rows):
        a[i] = (d, round(c * 100), round(c * 1.02 * 100), round(c * 0.98 * 100), round(c * 100), c * 1e6, 1000, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    a.tofile(path)


def write_fund_day(path, rows, scale=1000):
    """场内基金日线：价格 ×1000 存（通达信的格式），量是份、额是元（额 ÷ 量 = 收盘价）。"""
    a = np.zeros(len(rows), dtype=DAY_DTYPE)
    for i, (d, c) in enumerate(rows):
        a[i] = (d, round(c * scale), round(c * 1.01 * scale), round(c * 0.99 * scale), round(c * scale), c * 2e6, 2_000_000, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    a.tofile(path)


def write_lc5(path, day: int, closes: list[float]):
    """一天 48 根 5 分钟线：9:35 起到 11:30，13:05 起到 15:00。"""
    mins = [570 + 5 * k for k in range(1, 25)] + [780 + 5 * k for k in range(1, 25)]
    y, m, d = day // 10000, day // 100 % 100, day % 100
    a = np.zeros(len(mins), dtype=MIN_DTYPE)
    for i, mm in enumerate(mins):
        c = closes[i % len(closes)]
        a[i] = ((y - 2004) * 2048 + m * 100 + d, mm, c, c + 0.1, c - 0.1, c, c * 100, 100, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    a.tofile(path)


def write_tnf(path, items: dict[str, str]):
    buf = bytearray(TNF_HEADER)
    for code, name in items.items():
        rec = bytearray(TNF_RECORD)
        rec[:6] = code.encode("ascii")
        nb = name.encode("gbk")
        rec[TNF_NAME_AT:TNF_NAME_AT + len(nb)] = nb
        buf += rec
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


@pytest.fixture
def tdx_root(tmp_path):
    root = tmp_path / "new_tdx"
    v = root / "vipdoc"
    write_day(v / "sh" / "lday" / "sh000001.day", [(d, 3000 + i) for i, d in enumerate(DAYS)])
    write_day(v / "sz" / "lday" / "sz399001.day", [(d, 10000 + i) for i, d in enumerate(DAYS)])
    write_day(v / "sh" / "lday" / "sh600000.day", [(d, 10 + i * 0.1) for i, d in enumerate(DAYS)])
    write_day(v / "sz" / "lday" / "sz000001.day", [(d, 12) for d in DAYS])
    write_day(v / "sh" / "lday" / "sh880301.day", [(d, 1900) for d in DAYS])
    write_lc5(v / "sh" / "fzline" / "sh600000.lc5", DAYS[-1], [10.0, 10.2, 10.1])
    hq = root / "T0002" / "hq_cache"
    write_tnf(hq / "shs.tnf", {"000001": "上证指数", "600000": "浦发银行", "600519": "贵州茅台", "510300": "沪深300ETF"})
    write_tnf(hq / "szs.tnf", {"000001": "平安银行", "399001": "深证成指", "000005": "*ST星源", "159915": "创业板ETF"})
    write_fund_day(v / "sh" / "lday" / "sh510300.day", [(d, 4.1 + i * 0.001) for i, d in enumerate(DAYS)])
    # 行业：tdxhy.cfg（市场|代码|通达信行业|||研究行业）+ incon.dat（分段的代码 → 名称）
    (hq / "tdxhy.cfg").write_bytes("1|600000|T1001|||X500102\r\n1|600519|T030501|||X210205\r\n"
                                   "0|000001|T1001|||\r\n0|000005|T110201|||X530101\r\n".encode("gbk"))
    (root / "incon.dat").write_bytes(("#TDXNHY\r\nT10|金融\r\nT1001|银行\r\nT11|建筑地产\r\n######\r\n"
                                      "#TDXRSHY\r\nX21|食品饮料\r\nX2102|酿酒\r\nX50|银行\r\nX53|房地产\r\n######\r\n").encode("gbk"))
    return root


@pytest.fixture
def days():
    return DAYS


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("ATLAS_OS_HOME", str(h))
    return h


@pytest.fixture
def cfg(home, tdx_root):
    c = config_mod.Config()
    c.data.tdx_root = str(tdx_root)
    c.data.panel_start = 20260101
    c.quotes.sources = []          # 测试不连外网、不连通达信：要实时来源的测试自己注入假来源
    c.ensure_dirs()
    return c
