"""本地网关的安全（方案 5.3）和接口：Host 校验、本机令牌、局域网配对、只限本机的操作。"""
import re
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from atlas_os.gateway import State, create_app
from atlas_os.security import host_allowed

PORT = 17800
LOCAL = ("127.0.0.1", 50001)
LAN = ("192.0.2.20", 50002)               # 文档保留网段（RFC 5737），当作局域网里的另一台设备


@pytest.fixture
def state(cfg):
    return State(cfg)


def client(state, peer=LOCAL, host="127.0.0.1"):
    return TestClient(create_app(state), base_url=f"http://{host}:{PORT}", client=peer)


def local_token(c) -> str:
    html = c.get("/").text
    return re.search(r'name="atlas-local-token" content="([^"]+)"', html).group(1)


def test_host_allowed():
    assert host_allowed("127.0.0.1:17800", "127.0.0.1", PORT)
    assert host_allowed("localhost:17800", "127.0.0.1", PORT)
    assert host_allowed("[::1]:17800", "::1", PORT)
    assert host_allowed("192.0.2.5:17800", "192.0.2.5", PORT)          # 连接实际到达的地址
    assert not host_allowed("evil.example.com:17800", "127.0.0.1", PORT)   # DNS 重绑定
    assert not host_allowed("127.0.0.1:80", "127.0.0.1", PORT)
    assert not host_allowed("127.0.0.1", "127.0.0.1", PORT)
    assert not host_allowed("", "127.0.0.1", PORT)


def test_bad_host_rejected(state):
    c = client(state)
    r = c.get("/api/v1/ping", headers={"host": "attacker.example:17800"})
    assert r.status_code == 421


def test_token_required(state):
    c = client(state)
    assert c.get("/api/v1/ping").json()["ok"]
    r = c.get("/api/v1/me/holdings")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unpaired"
    tok = local_token(c)
    r = c.get("/api/v1/me/holdings", headers={"X-Atlas-Token": tok})
    assert r.status_code == 200 and r.json()["holdings"] == []
    assert c.get("/api/v1/me/holdings", headers={"X-Atlas-Token": "x" * 40}).status_code == 401


def test_local_token_not_given_to_lan(state):
    lan = client(state, LAN, "192.0.2.5")
    assert 'atlas-local-token" content="' not in lan.get("/").text.replace('content=""', "")
    tok = local_token(client(state))
    # 局域网连进来的即使拿到本机令牌也不认
    assert lan.get("/api/v1/me/holdings", headers={"X-Atlas-Token": tok}).status_code == 401


def test_pairing_flow(state):
    loc = client(state)
    tok = local_token(loc)
    H = {"X-Atlas-Token": tok}
    lan = client(state, LAN, "192.0.2.5")
    r = lan.post("/api/v1/pair/request", json={"name": "我的手机"}).json()
    assert len(r["code"]) == 6
    assert lan.get(f"/api/v1/pair/status/{r['request']}").json()["status"] == "pending"
    pend = loc.get("/api/v1/pair/pending", headers=H).json()["items"]
    assert pend[0]["code"] == r["code"] and pend[0]["ip"] == LAN[0]
    assert loc.post("/api/v1/pair/decide", headers=H, json={"id": pend[0]["id"], "approve": True}).json()["ok"]
    s = lan.get(f"/api/v1/pair/status/{r['request']}").json()
    assert s["status"] == "approved" and s["token"]
    assert lan.get(f"/api/v1/pair/status/{r['request']}").json()["status"] == "expired"   # 令牌只发一次
    D = {"X-Atlas-Token": s["token"]}
    assert lan.get("/api/v1/me/holdings", headers=D).status_code == 200
    # 配对的设备不能做只限本机的操作
    assert lan.get("/api/v1/pair/pending", headers=D).status_code == 403
    assert lan.post("/api/v1/setup/tdx", headers=D, json={"root": "C:/"}).status_code == 403
    assert lan.get("/api/v1/setup/dirs", headers=D).status_code == 403              # 列本机目录、找通达信只限本机
    assert lan.get("/api/v1/setup/tdx/find", headers=D).status_code == 403
    assert lan.post("/api/v1/data/build", headers=D).status_code == 403
    # 移除后失效
    devs = loc.get("/api/v1/devices", headers=H).json()["items"]
    assert devs[0]["name"] == "我的手机"
    assert loc.delete(f"/api/v1/devices/{devs[0]['id']}", headers=H).status_code == 200
    assert lan.get("/api/v1/me/holdings", headers=D).status_code == 401


def test_pairing_denied_and_ticket(state):
    loc = client(state)
    H = {"X-Atlas-Token": local_token(loc)}
    lan = client(state, LAN, "192.0.2.5")
    r = lan.post("/api/v1/pair/request", json={}).json()
    pid = loc.get("/api/v1/pair/pending", headers=H).json()["items"][0]["id"]
    loc.post("/api/v1/pair/decide", headers=H, json={"id": pid, "approve": False})
    assert lan.get(f"/api/v1/pair/status/{r['request']}").json()["status"] == "denied"
    t = loc.post("/api/v1/pair/new-ticket", headers=H).json()["ticket"]
    tok = lan.post("/api/v1/pair/ticket", json={"ticket": t}).json()["token"]
    assert lan.get("/api/v1/me/watchlist", headers={"X-Atlas-Token": tok}).status_code == 200
    assert lan.post("/api/v1/pair/ticket", json={"ticket": t}).status_code == 403      # 票据只能用一次


def test_local_does_not_pair(state):
    assert client(state).post("/api/v1/pair/request", json={}).status_code == 400


def test_lan_off(cfg):
    st = State(cfg, no_lan=True)                       # atlas-os run --no-lan
    lan = client(st, LAN, "192.0.2.5")
    assert lan.get("/api/v1/ping").status_code == 403
    c = client(st)
    H = {"X-Atlas-Token": local_token(c)}
    c.post("/api/v1/setup/tdx", headers=H, json={"root": cfg.data.tdx_root})       # 保存别的设置
    from atlas_os import config as config_mod
    assert config_mod.load().server.lan is True        # --no-lan 只管这一次，不写进配置

    st2 = State(cfg)                                   # 局域网开着：在电脑上关掉，立刻拒绝局域网请求
    lan2, c2 = client(st2, LAN, "192.0.2.5"), client(st2)
    assert lan2.get("/api/v1/ping").status_code == 200
    c2.post("/api/v1/setup/lan", headers={"X-Atlas-Token": local_token(c2)}, json={"lan": False})
    assert lan2.get("/api/v1/ping").status_code == 403


def test_setup_build_and_use(state):
    c = client(state)
    H = {"X-Atlas-Token": local_token(c)}
    assert c.get("/api/v1/setup/tdx", headers=H).json()["ok"]
    assert c.post("/api/v1/setup/tdx", headers=H, json={"root": "Z:/nope"}).status_code == 400
    root = Path(state.cfg.data.tdx_root)                                            # 页面里选目录：上一层能看到它、标成通达信
    d = c.get("/api/v1/setup/dirs", headers=H, params={"path": str(root.parent)}).json()
    assert d["path"] == str(root.parent) and {"name": root.name, "path": str(root), "tdx": True} in d["dirs"]
    assert c.get("/api/v1/setup/dirs", headers=H, params={"path": "相对路径"}).json()["error"]["code"] == "bad_path"
    assert c.get("/api/v1/setup/dirs", headers=H).json()["parent"] is None                   # 不给路径：列各个盘
    assert c.post("/api/v1/data/build", headers=H).status_code == 200
    for _ in range(200):
        st = c.get("/api/v1/data/build", headers=H).json()
        if st["state"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert st["state"] == "done", st
    s = c.get("/api/v1/system/status", headers=H).json()
    assert s["panel"]["ready"] and s["securities"] > 0 and s["local"]
    b = c.get("/api/v1/bars/1d/sh600000?limit=3", headers=H).json()
    assert len(b["t"]) == 3 and b["source"] == "tdx-local"
    assert c.get("/api/v1/bars/1d/sh688888", headers=H).status_code == 404
    assert c.get("/api/v1/bars/2h/sh600000", headers=H).status_code == 400
    assert c.get("/api/v1/securities/search?q=浦发", headers=H).json()["items"][0]["symbol"] == "sh600000"
    r = c.post("/api/v1/me/holdings", headers=H, json={"symbol": "600000", "cost": 10, "shares": 100})
    assert r.status_code == 201
    assert c.post("/api/v1/me/holdings/sh600000/sell", headers=H, json={"price": 11}).json()["removed"]
    assert [x["action"] for x in c.get("/api/v1/me/holding-log", headers=H).json()["items"]] == ["sell", "add"]
    assert c.get("/api/v1/me/chart-settings", headers=H).json()["settings"] is None        # 还没存过：null（前端用本机的）
    assert c.put("/api/v1/me/chart-settings", headers=H, json={"settings": {"ma": [5, 10]}}).json()["settings"] == {"ma": [5, 10]}
    assert c.get("/api/v1/me/chart-settings", headers=H).json()["settings"] == {"ma": [5, 10]}
    assert c.put("/api/v1/me/chart-settings", headers=H, json={"ma": [5]}).status_code == 400
    assert c.get("/api/v1/nope", headers=H).status_code == 404


def test_bad_json(state):
    c = client(state)
    r = c.post("/api/v1/me/holdings", headers={"X-Atlas-Token": local_token(c), "content-type": "application/json"},
               content=b"{oops")
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_json"


# ---------------------------------------------------------------- 前端用到的其余接口：本机用户、导航、收盘报价、通达信启动、插件空列表、我的公式
def built(cfg, clock=None):
    st = State(cfg, clock=clock)
    st.start_build()
    for _ in range(400):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    assert st.build_job["state"] == "done", st.build_job
    return st


def at(day: int, hh: int, mm: int = 0):
    from datetime import datetime
    from atlas_core.clock import BEIJING, MarketClock
    return MarketClock(fixed=datetime(day // 10000, day // 100 % 100, day % 100, hh, mm, tzinfo=BEIJING))


def test_me_nav_plugins(state):
    c = client(state)
    H = {"X-Atlas-Token": local_token(c)}
    me = c.get("/api/v1/auth/me", headers=H).json()
    assert me["local"] and me["id"] == 1 and me["roles"] == []
    keys = [it["key"] for g in c.get("/api/v1/nav", headers=H).json()["groups"] for it in g["items"]]
    assert keys == ["strategies", "indicators", "market", "developer", "holdings", "watchlist", "kline", "screen", "holding-log", "settings"]
    assert c.get("/api/v1/plugins", headers=H).json()["plugins"] == []
    assert c.get("/api/v1/columns/holdings", headers=H).json() == {"columns": [], "rows": {}}
    assert c.get("/api/v1/cards/watchlist", headers=H).json() == {"cards": []}
    assert c.get("/api/v1/me/formulas?kind=indicator", headers=H).json()["items"] == []
    s = c.get("/api/v1/system/status", headers=H).json()
    assert "home" in s and isinstance(s["lan_urls"], list)
    t = c.post("/api/v1/pair/new-ticket", headers=H).json()
    assert t["ticket"] and isinstance(t["urls"], list)


def test_quotes_eod(cfg, days):
    last = days[-1]
    st = built(cfg, at(last, 16))                               # 收盘后：最后一根的收盘就是现价
    c = client(st)
    H = {"X-Atlas-Token": local_token(c)}
    o = c.get("/api/v1/quotes?symbols=sh600000,sz000001,sh688888", headers=H).json()
    q = o["data"]["sh600000"]
    assert q["price"] == 13.9 and q["prev_close"] == 13.8 and q["phase"] == "closed" and q["flags"] == ["eod"]
    assert q["name"] == "浦发银行" and q["source"] == "tdx-local" and q["chg_pct"] == round((13.9 / 13.8 - 1) * 100, 3)
    assert o["errors"]["sh688888"]["code"] == "not_found"
    assert c.get("/api/v1/quotes?symbols=600000", headers=H).status_code == 400

    from datetime import date, timedelta
    nxt = date(last // 10000, last // 100 % 100, last % 100) + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    nd = nxt.year * 10000 + nxt.month * 100 + nxt.day
    for hh, mm, phase in ((9, 20, "auction"), (10, 5, "live"), (12, 35, "break")):   # 下一个交易日的交易时段：昨收不是现价
        st.quotes.clock = at(nd, hh, mm)
        e = c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["errors"]["sh600000"]
        assert e["code"] == "no_realtime" and e["evidence"]["close"] == 13.9 and e["evidence"]["phase"] == phase
    st.quotes.clock = at(nd, 8, 50)                             # 开盘前：昨收就是现价
    assert c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["data"]["sh600000"]["price"] == 13.9
    st.quotes.clock = at(nd, 15, 30)                            # 收盘后今天的数据还没下载：如实报旧
    assert c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["errors"]["sh600000"]["code"] == "stale"

    d = date(last // 10000, last // 100 % 100, last % 100) + timedelta(days=7)
    st.quotes.clock = at(d.year * 10000 + d.month * 100 + d.day, 20)       # 一周后的晚上：本地数据旧了
    assert c.get("/api/v1/quotes?symbols=sh600000", headers=H).json()["errors"]["sh600000"]["code"] == "stale"


def test_tdx_boot(cfg, days):
    st = built(cfg, at(days[-1], 16))
    c = client(st)
    H = {"X-Atlas-Token": local_token(c)}
    b = c.get("/api/v1/tdx/boot?symbol=sh600000&dbars=100", headers=H).json()
    assert b["bars"]["period"] == "1d" and len(b["bars"]["t"]) == len(days) and b["bars"]["limit"] == 100
    assert b["security"]["name"] == "浦发银行" and b["quote"]["price"] == 13.9 and b["user"]["local"]
    assert b["chart_settings"] is None
    c.put("/api/v1/me/chart-settings", headers=H, json={"settings": {"period": "1w", "adjust": "none", "bars": 200}})
    b = c.get("/api/v1/tdx/boot?symbol=sh600000", headers=H).json()
    assert b["bars"]["period"] == "1w" and b["bars"]["adjust"] == "none" and b["chart_settings"]["settings"]["bars"] == 200
    assert c.get("/api/v1/tdx/boot?symbol=sh600000&period=1d", headers=H).json()["bars"]["period"] == "1d"
    r = c.get("/api/v1/tdx/boot?symbol=sh688888", headers=H)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert c.get("/api/v1/tdx/boot?symbol=600000", headers=H).status_code == 400


def test_pick_build_and_entries(cfg, tmp_path):
    from atlas_os.web import pick_build
    assert pick_build("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/81.0.4044.0 Safari/537.36 tdxcef") == "legacy"
    assert pick_build("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/131.0 Safari/537.36") == "modern"
    assert pick_build("Mozilla/5.0 (iPhone; CPU iPhone OS 15_6 like Mac OS X) AppleWebKit/605.1.15") == "legacy"
    assert pick_build("") == "legacy"
    dist = tmp_path / "dist"
    for b in ("modern", "legacy"):
        (dist / b / "assets").mkdir(parents=True)
        (dist / b / "index.html").write_text(f"<html><head><title>{b}</title></head></html>", encoding="utf-8")
        (dist / b / "tdx.html").write_text(f"<html><head><title>tdx-{b}</title></head></html>", encoding="utf-8")
    st = State(cfg, web_dist=dist)
    c = client(st)
    new = {"user-agent": "Mozilla/5.0 Chrome/131.0 Safari/537.36"}
    old = {"user-agent": "Mozilla/5.0 Chrome/81.0 Safari/537.36 tdxcef"}
    r = c.get("/", headers=new)
    assert "<title>modern</title>" in r.text and r.headers["x-atlas-build"] == "modern" and "atlas-local-token" in r.text
    r = c.get("/tdx?code=600000&sc=1", headers=old)
    assert "<title>tdx-legacy</title>" in r.text and "atlas-local-token" in r.text
    lan = client(st, LAN, "192.0.2.5")
    assert "atlas-local-token" not in lan.get("/", headers=new).text
    r = c.get("/pair?ticket=abc", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?ticket=abc"
