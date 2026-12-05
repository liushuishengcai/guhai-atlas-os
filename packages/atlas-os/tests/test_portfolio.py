"""交易管理（单用户 SQLite 版）：和平台同样的规则。"""
import sqlite3
from datetime import datetime

import pytest

from atlas_core.clock import BEIJING, MarketClock

from atlas_os.db import Database
from atlas_os.errors import ApiError
from atlas_os.portfolio import Portfolio

SECS = [{"symbol": "sh600000", "code": "600000", "name": "浦发银行", "kind": "stock"},
        {"symbol": "sz000001", "code": "000001", "name": "平安银行", "kind": "stock"},
        {"symbol": "sh000001", "code": "000001", "name": "上证指数", "kind": "index"},
        {"symbol": "sh600519", "code": "600519", "name": "贵州茅台", "kind": "stock"}]


@pytest.fixture
def pf(tmp_path):
    p = Portfolio(Database(tmp_path / "t.sqlite3"), MarketClock(datetime(2026, 12, 2, 10, 0, tzinfo=BEIJING)))
    p.replace_securities(SECS)
    return p


def test_search(pf):
    assert pf.search("600519")[0]["name"] == "贵州茅台"
    assert pf.search("茅台")[0]["symbol"] == "sh600519"
    r = pf.search("000001")
    assert {x["symbol"] for x in r} == {"sz000001", "sh000001"} and r[0]["kind"] == "stock"


def test_replace_securities_refuses_empty(pf):
    with pytest.raises(ApiError):
        pf.replace_securities([])
    assert pf.securities_count() == 4


def test_holding_lifecycle_and_log(pf):
    h = pf.add_holding({"symbol": "600519", "cost": "1500.5", "shares": 100, "buy_date": "2026-11-20"})
    assert h["symbol"] == "sh600519" and h["cost"] == 1500.5 and h["name"] == "贵州茅台"
    with pytest.raises(ApiError) as e:
        pf.add_holding({"symbol": "sh600519", "cost": 1, "shares": 1})
    assert e.value.code == "exists"
    pf.update_holding("sh600519", {"cost": 1490})
    r = pf.sell_holding("sh600519", {"price": 1600, "shares": 40})
    assert r["pnl"] == round((1600 - 1490) * 40, 2) and not r["removed"] and r["holding"]["shares"] == 60
    r = pf.sell_holding("sh600519", {"price": 1600})
    assert r["removed"] and r["left"] == 0
    acts = [x["action"] for x in pf.log()]
    assert acts == ["sell", "sell", "edit", "add"]
    assert pf.log()[2]["patch"] == {"cost": {"from": 1500.5, "to": 1490.0}}


def test_six_digit_code_resolves_to_unique_stock(pf):
    # 000001 有平安银行（股票）和上证指数（指数）：只给 6 位代码时按「唯一的股票」认
    assert pf.add_holding({"symbol": "000001", "cost": 12, "shares": 100})["symbol"] == "sz000001"


def test_log_is_append_only(pf, tmp_path):
    pf.add_holding({"symbol": "sh600000", "cost": 10, "shares": 100})
    with pf.db.write() as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE holding_log SET note='x'")
    with pf.db.write() as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("DELETE FROM holding_log")


def test_sell_validation(pf):
    pf.add_holding({"symbol": "sh600000", "cost": 10, "shares": 100})
    for body, msg in [({"price": 0}, "大于 0"), ({"price": 11, "shares": 200}, "不能超过"),
                      ({"price": 11, "date": "2026-12-03"}, "晚于今天")]:
        with pytest.raises(ApiError) as e:
            pf.sell_holding("sh600000", body)
        assert msg in e.value.message


def test_watchlist_pools_notes(pf):
    w = pf.add_watch({"symbol": "sh600000", "target_low": 9.5, "risk_level": 3, "source": ""})
    assert w["source"] == "手动" and w["target_low"] == 9.5
    pf.add_watch({"symbol": "sz000001"})
    assert pf.reorder_watch(["sz000001", "sh600000"]) == ["sz000001", "sh600000"]
    assert [x["symbol"] for x in pf.watchlist()["items"]] == ["sz000001", "sh600000"]
    with pytest.raises(ApiError):
        pf.reorder_watch(["sz000001"])
    n = pf.add_stock_note("sh600000", "回踩年线")
    assert pf.watchlist()["items"][1]["notes"]["count"] == 1
    pf.delete_stock_note(n["id"])
    assert pf.watchlist()["items"][1]["notes"]["count"] == 0
    p = pf.create_pool("低估")
    r = pf.add_members(p["id"], ["600000", "sz000001", "sh999999", "600000"])
    assert r == {"added": 2, "already": 0, "unknown": ["sh999999"]}
    assert pf.pools()["pools"][0]["size"] == 2
    pf.delete_pool(p["id"])
    assert pf.pools()["pools"] == []


def test_meta_and_diary(pf):
    m = pf.set_meta({"total_asset": 100000.123, "cash": 5000})
    assert m["total_asset"] == 100000.123
    d = pf.add_diary("2026-12-02", "缩量，观望")
    assert pf.diary()[0]["id"] == d["id"]
    with pytest.raises(ApiError):
        pf.add_diary("2026-12-10", "未来")


def test_migrate_v2_to_v3_keeps_data(tmp_path):
    """老库（第 2 版）升级：证券表换成能存场内基金的新表，原来的行原样保留，其他表不动。"""
    from atlas_os import db as db_mod
    path = tmp_path / "old.sqlite3"
    c = db_mod.connect(path)
    for i in range(2):
        for stmt in db_mod._split(db_mod.MIGRATIONS[i]):
            c.execute(stmt)
    c.execute("PRAGMA user_version = 2")
    c.execute("INSERT INTO securities (symbol, code, name, kind, updated_at) VALUES ('sh600519', '600519', '贵州茅台', 'stock', 'x')")
    c.execute("INSERT INTO holdings (symbol, cost, shares, created_at, updated_at) VALUES ('sh600519', '1400', '100', 'x', 'x')")
    c.close()
    p = Portfolio(Database(path), MarketClock(datetime(2026, 12, 2, 10, 0, tzinfo=BEIJING)))
    with p.db.read() as r:
        assert r.execute("PRAGMA user_version").fetchone()[0] == len(db_mod.MIGRATIONS)
        assert r.execute("SELECT name FROM securities WHERE symbol='sh600519'").fetchone()[0] == "贵州茅台"
        assert r.execute("SELECT count(*) FROM holdings").fetchone()[0] == 1
        idx = {x[0] for x in r.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='securities'")}
        assert {"securities_code", "securities_name"} <= idx
    p.replace_securities(SECS + [{"symbol": "sh510300", "code": "510300", "name": "沪深300ETF", "kind": "fund"}])
    assert p.search("510300")[0]["kind"] == "fund"
