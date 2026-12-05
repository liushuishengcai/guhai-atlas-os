from pathlib import Path

import pytest

from atlas_sdk.testing import Plugin

ROOT = Path(__file__).resolve().parents[1]
HEAD = "date,open,high,low,close,volume,amount\n"


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "sh000001.csv").write_text(HEAD + "2025-01-02,3300,3320,3290,3310,30000000000,400000000000\n"
                                           "2025-01-03,3310,3330,3300,3325,31000000000,410000000000\n", encoding="utf-8")
    # Excel 存的：带 BOM、日期写 20250102、千分位
    (tmp_path / "sh600519.csv").write_text("\ufeff" + HEAD + '20250102,1500,1520,1490,1510,"3,000,000",4530000000\n'
                                           "20250103,1510,1530,1500,1525,2500000,3810000000\n", encoding="utf-8")
    (tmp_path / "sz000002.csv").write_text(HEAD + "2025-01-02,8,8.2,7.9,8.1,,100\n", encoding="utf-8")   # 有空值
    (tmp_path / "5m").mkdir()
    (tmp_path / "5m" / "sh600519.csv").write_text("time,open,high,low,close,volume,amount\n"
                                                  "2025-01-03 09:35,1510,1512,1508,1511,10000,15110000\n"
                                                  "2025-01-03 09:40,1511,1515,1510,1514,8000,12100000\n", encoding="utf-8")
    (tmp_path / "securities.csv").write_text("symbol,name,kind,industry,list_date\nsh600519,贵州茅台,stock,白酒,2001-08-27\n"
                                             "sh000001,上证指数,index,,\n", encoding="utf-8")
    return {"dir": str(tmp_path)}


def test_universe(folder):
    assert Plugin(ROOT).datasource("csv", "universe", settings=folder) == ["sh000001", "sh600519", "sz000002"]


def test_daily(folder):
    p = Plugin(ROOT)
    got = p.datasource("csv", "daily", {"symbols": ["sh600519", "sz000002", "sh688000"], "start": 20250103}, settings=folder)
    assert list(got) == ["sh600519"]                          # 有空值的整只不用、没有的不给
    assert list(got["sh600519"]["date"]) == [20250103]
    raw = p.datasource("csv", "daily", {"symbols": ["sz000002"], "start": 0}, settings=folder, check=False)
    assert "第 2 行有空值" in raw["sz000002"]["error"]
    full = p.datasource("csv", "daily", {"symbols": ["sh600519"], "start": 0}, settings=folder)
    assert full["sh600519"]["volume"][0] == 3_000_000


def test_minute(folder):
    m = Plugin(ROOT).datasource("csv", "minute", {"symbol": "sh600519", "period": "5m", "count": 1}, settings=folder)
    assert len(m) == 1 and m["close"][0] == 1514


def test_securities(folder):
    rows = Plugin(ROOT).datasource("csv", "securities", settings=folder)
    assert {r["symbol"]: r["kind"] for r in rows} == {"sh600519": "stock", "sh000001": "index"}
    assert rows[0]["list_date"] == 20010827


def test_missing_folder():
    with pytest.raises(RuntimeError, match="还没填"):
        Plugin(ROOT).datasource("csv", "universe", settings={})
