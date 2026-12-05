"""本地创作（O2 第 1 批）：我的公式、策略、回测记录、条件选股；计算在子进程里跑。"""
import re
import time

import pytest
from starlette.testclient import TestClient

from atlas_os.gateway import State, create_app


def client(state):
    return TestClient(create_app(state), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))


def local_token(c) -> str:
    return re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)


def built(cfg):
    import shutil
    from pathlib import Path
    lday = Path(cfg.data.tdx_root) / "vipdoc" / "sh" / "lday"         # 回测基准（沪深300、中证1000）：拿上证指数的日线顶替
    for sym in ("sh000300", "sh000852"):
        shutil.copyfile(lday / "sh000001.day", lday / f"{sym}.day")
    st = State(cfg)
    st.start_build()
    for _ in range(400):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    assert st.build_job["state"] == "done", st.build_job
    return st


def add_corp(st):
    """测试的通达信目录没有 gbbq（加密格式）：建库后直接用合成的股本事件补上复权、ST、市值分位层（回测要用）。"""
    import numpy as np
    from atlas_core.bars.corp import build_corp_layers
    from atlas_core.bars.gbbq import GBBQ_DTYPE
    from atlas_core.bars.st import build_st_layer
    from atlas_core.bars.universe import build_cap_rank
    d = st.bars.panel().dir
    ev = np.array([(1, b"600000", 20200101, 5, 100, 1000, 100, 1000), (0, b"000001", 20200101, 5, 100, 2000, 100, 2000)],
                  dtype=GBBQ_DTYPE)
    build_corp_layers(d, ev)
    build_st_layer(d)
    build_cap_rank(d)


STRATEGY = {"mode": "blocks", "universe": {"scope": ["all"], "exclude_st": True, "exclude_new_days": 0, "exclude_bj": True},
            "buy": {"op": "all", "items": [{"block": "ma_cross_up", "params": {"F": 3, "S": 5}}]}, "rank": None,
            "sell": {"take_profit": None, "stop_loss": 8, "max_hold": 5, "rank_exit": None, "cond": None},
            "position": {"mode": "equal", "n": 2}, "timing": None}


@pytest.fixture
def st(cfg):
    s = State(cfg)
    yield s
    s.compute.close()


@pytest.fixture
def ready(cfg):
    s = built(cfg)
    yield s
    s.compute.close()


def api(state):
    c = client(state)
    c.headers.update({"X-Atlas-Token": local_token(c)})
    return c


# ---------------------------------------------------------------- 公式
def test_formula_crud_versions(st):
    c = api(st)
    r = c.post("/api/v1/formula/check", json={"source": "A:MA(C,N);", "params": [{"name": "N", "min": 1, "max": 50, "default": 5}]}).json()
    assert r["ok"] and r["outputs"] == ["A"] and r["params"][0]["name"] == "N"
    bad = c.post("/api/v1/formula/check", json={"source": "A:MA(C,;"}).json()
    assert not bad["ok"] and bad["error"]["line"] == 1

    r = c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "我的均线", "pane": "main", "source": "A:MA(C,5);"})
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["version"] == 1 and f["params"] == []
    # 同类重名不行；保存时报错带行列号
    assert c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "我的均线", "source": "A:C;"}).status_code == 409
    e = c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "坏的", "source": "A:MA(C,;"})
    assert e.status_code == 400 and e.json()["error"]["code"] == "formula_error" and e.json()["error"]["formula_error"]["line"] == 1
    # 改公式出新版本；只改说明不出新版本
    f2 = c.put(f"/api/v1/me/formulas/{f['id']}", json={"source": "A:MA(C,10);"}).json()
    assert f2["version"] == 2
    assert c.put(f"/api/v1/me/formulas/{f['id']}", json={"note": "说明"}).json()["version"] == 2
    vs = c.get(f"/api/v1/me/formulas/{f['id']}/versions").json()["items"]
    assert [v["version"] for v in vs] == [2, 1]
    back = c.post(f"/api/v1/me/formulas/{f['id']}/restore", json={"version": 1}).json()
    assert back["source"] == "A:MA(C,5);" and back["version"] == 3
    # 列表按种类
    c.post("/api/v1/me/formulas", json={"kind": "screen", "name": "选股一", "source": "XG:C>0;"})
    assert [x["name"] for x in c.get("/api/v1/me/formulas?kind=indicator").json()["items"]] == ["我的均线"]
    assert len(c.get("/api/v1/me/formulas").json()["items"]) == 2
    assert c.delete(f"/api/v1/me/formulas/{f['id']}").json() == {"ok": True}
    assert c.get(f"/api/v1/me/formulas/{f['id']}").status_code == 404
    with st.db.read() as conn:                     # 历史版本跟着删
        assert conn.execute("SELECT count(*) FROM user_formula_versions WHERE formula_id=?", (f["id"],)).fetchone()[0] == 0
    assert c.get("/api/v1/formula/docs").json()["categories"]


def test_formula_run_in_worker(st):
    c = api(st)
    n = 30
    bars = {"t": [1788000000 + i * 86400 for i in range(n)], "open": [10.0 + i for i in range(n)], "high": [11.0 + i for i in range(n)],
            "low": [9.0 + i for i in range(n)], "close": [10.0 + i for i in range(n)], "volume": [1000.0] * n, "amount": [1e6] * n}
    r = c.post("/api/v1/formula/run", json={"source": "A:MA(C,5);", "bars": bars, "period": "1d"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] and out["outputs"][0]["name"] == "A"
    vals = out["outputs"][0]["values"]
    assert vals[3] is None and vals[4] == pytest.approx(12.0)
    assert st.compute.status()["running"]
    assert c.post("/api/v1/formula/run", json={"source": "A:C;"}).status_code == 400          # 没带 K 线


# ---------------------------------------------------------------- 策略
def test_strategy_crud(st):
    c = api(st)
    blocks = c.get("/api/v1/strategy/blocks").json()
    assert blocks["categories"] and blocks["templates"]
    chk = c.post("/api/v1/strategy/check", json={"definition": STRATEGY}).json()
    assert chk["ok"] and "买入" in chk["definition"]["formula"]
    assert not c.post("/api/v1/strategy/check", json={"definition": {"mode": "blocks"}}).json()["ok"]
    s = c.post("/api/v1/me/strategies", json={"name": "均线", "definition": STRATEGY}).json()
    assert s["version"] == 1 and s["definition"]["formula"]
    assert c.post("/api/v1/me/strategies", json={"name": "均线", "definition": STRATEGY}).status_code == 409
    d2 = {**STRATEGY, "position": {"mode": "equal", "n": 3}}
    s2 = c.put(f"/api/v1/me/strategies/{s['id']}", json={"definition": d2}).json()
    assert s2["version"] == 2
    assert c.get(f"/api/v1/me/strategies/{s['id']}?version=1").json()["definition"]["position"]["n"] == 2
    assert [v["version"] for v in c.get(f"/api/v1/me/strategies/{s['id']}/versions").json()["items"]] == [2, 1]
    ad = c.post("/api/v1/strategy/adopt", json={"definition": s2["definition"], "formula": "买入:C>MA(C,5);"}).json()
    assert ad["ok"] and ad["definition"]["mode"] == "formula"
    assert c.delete(f"/api/v1/me/strategies/{s['id']}").json() == {"ok": True}
    assert c.get("/api/v1/me/strategies").json()["items"] == []


# ---------------------------------------------------------------- 条件选股
def test_screen_with_my_formula(ready):
    c = api(ready)
    idx = c.get("/api/v1/screen").json()
    assert idx["screeners"] == [] and idx["formulas"] == []
    ids = [s["id"] for s in idx["scopes"]]
    assert ids[:5] == ["all", "main", "sh", "sz", "cyb"] and "watch" in ids
    f = c.post("/api/v1/me/formulas", json={"kind": "screen", "name": "收盘过线", "source": "XG:C>LIM;",
                                            "params": [{"name": "LIM", "min": 0, "max": 100, "default": 1}]}).json()
    ind = c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "指标", "source": "A:C;"}).json()
    assert c.post("/api/v1/screen/runs", json={"formula": ind["id"]}).status_code == 400            # 指标不能选股
    r = c.post("/api/v1/screen/runs", json={"formula": f["id"], "scope": ["all"]})
    assert r.status_code == 200, r.text
    res = r.json()
    syms = {h["symbol"] for h in res["hits"]}
    assert syms == {"sh600000", "sz000001"}, res                                # 面板里的两只股票（指数另存，不在结果里）
    assert res["title"] == "我的选股公式：收盘过线" and res["day"] and res["scope"]["label"] == "全 A"
    assert all(h["name"] for h in res["hits"]) and "XG=1" in res["hits"][0]["note"]
    # 参数：sz000001 收盘一直 12，sh600000 最后约 13.9
    hi = c.post("/api/v1/screen/runs", json={"formula": f["id"], "params": {"LIM": 13}, "scope": "sh,sz"}).json()
    assert [h["symbol"] for h in hi["hits"]] == ["sh600000"] and hi["scope"]["label"] == "上证＋深证"
    assert c.post("/api/v1/screen/runs", json={"formula": f["id"], "params": {"LIM": 1000}}).status_code == 400
    # 范围：观察池 / 自建股票池
    c.post("/api/v1/me/watchlist", json={"symbol": "sz000001"})
    w = c.post("/api/v1/screen/runs", json={"formula": f["id"], "scope": ["watch"]}).json()
    assert [h["symbol"] for h in w["hits"]] == ["sz000001"] and w["total"] == 1
    pid = c.post("/api/v1/me/pools", json={"name": "空池"}).json()["id"]
    e = c.post("/api/v1/screen/runs", json={"formula": f["id"], "scope": [f"pool:{pid}"]})
    assert e.status_code == 400 and e.json()["error"]["code"] == "scope_empty"
    assert c.post("/api/v1/screen/runs", json={"formula": f["id"], "scope": ["pool:9999"]}).json()["error"]["code"] == "scope_invalid"
    # 记录
    runs = c.get("/api/v1/screen/runs").json()["runs"]
    assert [x["count"] for x in runs] == [1, 1, 2] and runs[0]["plugin"] == "me/formula"
    one = c.get(f"/api/v1/screen/runs/{runs[-1]['id']}").json()
    assert {h["symbol"] for h in one["hits"]} == syms
    assert c.get("/api/v1/screen").json()["latest"]["id"] == runs[0]["id"]


def test_screen_skips_st(ready):
    from atlas_os.screen import is_st_name
    assert is_st_name("*ST星源") and is_st_name("退市整理") and not is_st_name("浦发银行")
    out = ready.screens.finish({"hits": [{"symbol": "sh600000"}, {"symbol": "sz000001"}], "total": 2, "day": "x"},
                               {"symbols": None})
    assert len(out["hits"]) == 2
    with ready.db.write() as conn:
        conn.execute("UPDATE securities SET is_st=1 WHERE symbol='sz000001'")
    out = ready.screens.finish({"hits": [{"symbol": "sh600000"}, {"symbol": "sz000001"}], "total": 2, "day": "x"},
                               {"symbols": None})
    assert [h["symbol"] for h in out["hits"]] == ["sh600000"]


# ---------------------------------------------------------------- 回测
def wait_bt(c, rid, seconds=120):
    for _ in range(seconds * 5):
        r = c.get(f"/api/v1/backtests/{rid}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.2)
    raise AssertionError("回测没算完")


def test_backtest_runs_in_background(ready):
    add_corp(ready)
    c = api(ready)
    s = c.post("/api/v1/me/strategies", json={"name": "均线", "definition": STRATEGY}).json()
    assert c.post("/api/v1/backtests", json={"strategy_id": s["id"], "cash": 100}).status_code == 400
    assert c.post("/api/v1/backtests", json={"strategy_id": s["id"], "start": "2026-10-01", "end": "2026-09-01"}).status_code == 400
    rec = c.post("/api/v1/backtests", json={"strategy_id": s["id"], "cash": 1_000_000})
    assert rec.status_code == 200, rec.text
    rec = rec.json()
    assert rec["status"] == "running" and rec["params"]["scope_label"] == "全 A"
    busy = c.post("/api/v1/backtests", json={"strategy_id": s["id"]})                # 同一时间只跑一个
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "busy"
    done = wait_bt(c, rec["id"])
    assert done["status"] == "done", done["error"]
    r = done["result"]
    assert r["summary"]["days"] >= 20 and r["symbols_total"] == 2 and r["panel_version"]
    assert any("收盘价" in n for n in r["notes"])
    lst = c.get(f"/api/v1/backtests?strategy_id={s['id']}").json()["items"]
    assert lst[0]["id"] == rec["id"] and lst[0]["summary"] and "result" not in lst[0]


def test_backtest_failure_and_restart(cfg):
    st = built(cfg)
    try:
        c = api(st)
        s = c.post("/api/v1/me/strategies", json={"name": "短", "definition": STRATEGY}).json()
        nocorp = wait_bt(c, c.post("/api/v1/backtests", json={"strategy_id": s["id"]}).json()["id"])
        assert nocorp["status"] == "failed" and "gbbq" in nocorp["error"]           # 没有除权数据：如实说明
        add_corp(st)
        rec = c.post("/api/v1/backtests", json={"strategy_id": s["id"], "start": "2026-10-20"}).json()
        bad = wait_bt(c, rec["id"])
        assert bad["status"] == "failed" and "太短" in bad["error"]
        # 服务重启：还在跑的记为失败
        with st.db.write() as conn:
            conn.execute("UPDATE backtest_runs SET status='running', error='' WHERE id=?", (rec["id"],))
    finally:
        st.compute.close()
    st2 = State(cfg)
    try:
        r = st2.backtests.get(rec["id"])
        assert r["status"] == "failed" and "重启" in r["error"]
    finally:
        st2.compute.close()


def test_backup_counts_creation_tables(st):
    c = api(st)
    c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "甲", "source": "A:C;"})
    b = st.backups.make("manual")
    assert b["counts"]["user_formulas"] == 1 and b["counts"]["user_strategies"] == 0
