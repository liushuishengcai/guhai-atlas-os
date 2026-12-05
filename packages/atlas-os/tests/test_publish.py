"""发布作品和插件（O4 第 1、3 批，atlas_os/publish.py）、策略订阅与信号（O4 第 2 批，atlas_os/signals.py）：
本机预检、上传定义、新建 / 修改作品、提交（策略在跑标准回测时 202）、本机有新改动的提示、截图、插件包；
拉信号（今天有成交的变成本机消息、以前的只记下看到哪天）、订阅转发、轮询间隔。
平台用假的（FakeO4：test_marketplace 的 FakeShop 加 /publish/v1、/signals/v1），约定同平台 gateway/publish_routes.py、signals_routes.py。"""
from __future__ import annotations

import base64
import importlib.util
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from atlas_core.clock import BEIJING
from atlas_os.gateway import State, create_app
from atlas_os.signals import RISK, Signals

_spec = importlib.util.spec_from_file_location("_shop_helpers_o4", Path(__file__).parent / "test_marketplace.py")
_m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m)
FakeShop, URL, connect = _m.FakeShop, _m.URL, _m.connect

DEF = {"universe": {"scope": ["all"]}, "buy": {"op": "all", "items": [{"block": "ma_cross_up", "params": {"F": 5, "S": 20}}]},
       "sell": {"max_hold": 10}, "position": {"mode": "equal", "n": 5}}
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()


class FakeO4(FakeShop):
    """FakeShop 加 /publish/v1、/signals/v1。"""

    def __init__(self, key):
        super().__init__(key)
        self.sources: dict = {}
        self.pworks: dict = {}
        self.bt_left = 0                          # 策略提交时还要「在跑标准回测」几次
        self.no_publish = False                   # True：设备没有 publish 权限（以前连接的）
        self.packages: list = []
        self.feed: list = []
        self.subs: dict = {}
        self.got: list = []
        self.n = 100

    def _id(self) -> int:
        self.n += 1
        return self.n

    def __call__(self, method, url, body, headers, timeout):
        path = url[len(URL):] if url.startswith(URL) else url
        if not path.startswith(("/publish/v1/", "/signals/v1/")):
            return super().__call__(method, url, body, headers, timeout)
        if self.down:
            raise OSError("network down")
        if not self.access.get((headers.get("Authorization") or "")[7:]):
            return 401, {"error": {"code": "invalid_token", "message": "x"}}
        self.got.append((method, path, body))
        err = lambda code, status=400, **kw: (status, {"error": {"code": code, "message": code, **kw}})   # noqa: E731
        if path.startswith("/publish/v1/") and self.no_publish:
            return err("insufficient_scope", 403, scope="publish")
        if path == "/publish/v1/developer":
            return 200, {"can_submit": {"ok": True}, "works": list(self.pworks.values()), "income": {"frozen": 0, "withdrawable": 30},
                         "subscribers": {}, "web": {"developer": "/#/developer"}}
        if path == "/publish/v1/sources":
            sid = body.get("source_id")
            content = {k: body.get(k) for k in ("source", "params", "pane", "definition")}
            if sid in self.sources:
                s = self.sources[sid]
                if s["content"] != content:
                    s.update(content=content, version=s["version"] + 1)
                return 200, {"id": sid, "version": s["version"], "name": body["name"], "created": False}
            sid = self._id()
            self.sources[sid] = {"kind": body["kind"], "content": content, "version": 1}
            return 200, {"id": sid, "version": 1, "name": body["name"], "created": True}
        if path == "/publish/v1/works":
            if method == "GET":
                return 200, {"items": list(self.pworks.values())}
            if any(w["source_id"] == body["source_id"] for w in self.pworks.values()):
                return err("exists", 409)
            wid = self._id()
            self.pworks[wid] = {"id": wid, "kind": body["kind"], "source_id": body["source_id"], "name": body["name"],
                                "mode": body.get("mode", "sell"), "pricing": body.get("pricing"), "versions": [], "status": "draft"}
            return 200, self.pworks[wid]
        if m := re.fullmatch(r"/publish/v1/works/(\d+)(/\w+)?", path):
            w = self.pworks.get(int(m.group(1)))
            if not w:
                return err("not_found", 404)
            act = m.group(2)
            if act is None and method == "PUT":
                w.update({k: v for k, v in body.items() if k in ("name", "summary", "description", "mode", "images")})
            elif act is None and method == "DELETE":
                del self.pworks[w["id"]]
                return 200, {"ok": True}
            elif act == "/price":
                w["pricing"] = body["pricing"]
            elif act == "/submit":
                if w["kind"] == "strategy" and self.bt_left > 0:
                    self.bt_left -= 1
                    return 202, {"state": "backtesting", "backtest": {"id": 9, "status": "running"}}
                src = self.sources[w["source_id"]]
                v = {"id": self._id(), "version": len(w["versions"]) + 1, "source_version": src["version"], "status": "checked"}
                w["versions"].insert(0, v)
                w["status"] = "reviewing"
                return 200, v
            return 200, w
        if path == "/publish/v1/images":
            return 200, {"id": 55}
        if path == "/publish/v1/plugin-packages":
            if method == "POST":
                self.packages.append((body["filename"], base64.b64decode(body["data"])))
                return 200, {"id": len(self.packages), "status": "queued"}
            return 200, {"uploads": [{"filename": f} for f, _ in self.packages], "can_upload": True}
        if path.startswith("/signals/v1/feed"):
            since = {}
            for part in parse_qs(urlparse(path).query).get("since", [""])[0].split(","):
                if ":" in part:
                    a, b = part.split(":")
                    since[int(a)] = int(b)
            return 200, {"items": [x for x in self.feed if x["day"] > since.get(x["work_id"], 0)]}
        if path == "/signals/v1/subs":
            return 200, {"items": [{"work_id": w, **s} for w, s in self.subs.items()], "balance": 100}
        if m := re.fullmatch(r"/signals/v1/works/(\d+)/(sub|book|record)(\?.*)?", path):
            wid = int(m.group(1))
            if m.group(2) == "sub" and method == "POST":
                self.subs.setdefault(wid, {"name": "金叉"})["on"] = bool(body.get("on"))
            return 200, {"work_id": wid, **self.subs.get(wid, {})}
        return err("not_found", 404)

    def raw(self, method, url, headers, timeout, limit):
        if url[len(URL):].startswith("/publish/v1/images/"):
            return 200, b"\x89PNG img", "image/png"
        return super().raw(method, url, headers, timeout, limit)


@pytest.fixture
def o4(cfg):
    st = State(cfg)
    cloud = FakeO4(Ed25519PrivateKey.generate())
    st.market.http, st.market.http_raw = cloud, cloud.raw
    st.market._start_poll = lambda: None
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    c.headers.update({"X-Atlas-Token": re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)})
    connect(st, c, cloud)
    yield st, c, cloud
    st.market.stop()
    st.plugin_rt.close()


def test_publish_works(o4):
    st, c, cloud = o4
    f = c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "量比", "source": "A:V/MA(V,5);"}).json()
    s = c.get(f"/api/v1/publish/items/indicator/{f['id']}").json()
    assert s["published"] is None and s["precheck"] == [] and not s["changed"]
    assert c.get(f"/api/v1/publish/items/screen/{f['id']}").status_code == 404                 # 类型对不上

    # 第一次发布：上传定义 → 新建作品 → 提交
    r = c.post(f"/api/v1/publish/items/indicator/{f['id']}", json={"form": {"mode": "share", "description": "量比。"}}).json()
    wid = r["work"]["id"]
    assert r["submit"]["status"] == "checked" and cloud.pworks[wid]["mode"] == "share"
    sent = [b for m, p, b in cloud.got if p == "/publish/v1/sources"][0]
    assert sent == {"kind": "indicator", "source_id": None, "name": "量比", "note": "", "source": "A:V/MA(V,5);", "params": [], "pane": "sub"}
    assert c.get("/api/v1/publish/local").json() == {f"indicator:{f['id']}": {"work_id": wid, "version": 1, "changed": False}}

    # 本机改了：提示有新改动；再发布是同一个作品的新版本
    c.put(f"/api/v1/me/formulas/{f['id']}", json={"source": "A:V/MA(V,10);"})
    s = c.get(f"/api/v1/publish/items/indicator/{f['id']}").json()
    assert s["changed"] and s["work"]["id"] == wid and s["published"]["version"] == 1
    r = c.post(f"/api/v1/publish/items/indicator/{f['id']}", json={"form": {"summary": "新版"}}).json()
    assert r["work"]["id"] == wid and r["submit"]["version"] == 2 and r["submit"]["source_version"] == 2
    assert len(cloud.pworks) == 1 and cloud.pworks[wid]["summary"] == "新版"
    assert not c.get("/api/v1/publish/local").json()[f"indicator:{f['id']}"]["changed"]
    cloud.pworks[wid]["name"] = "量比（网页上改的名）"                  # 提交新版本不带介绍：不改作品名
    c.put(f"/api/v1/me/formulas/{f['id']}", json={"source": "A:V/MA(V,20);"})
    r = c.post(f"/api/v1/publish/items/indicator/{f['id']}", json={"form": {}}).json()
    assert r["submit"]["version"] == 3 and cloud.pworks[wid]["name"] == "量比（网页上改的名）"

    # 上次建好作品但本机没记上：按私有内容找回来，不重复建
    with st.db.write() as cx:
        cx.execute("UPDATE published SET work_id=NULL")
    r = c.post(f"/api/v1/publish/items/indicator/{f['id']}", json={"form": {}}).json()
    assert r["work"]["id"] == wid and len(cloud.pworks) == 1

    # 策略：选股范围用本机的池子不让发布；提交时平台在跑标准回测返回 202，再提交就好
    bad = c.post("/api/v1/me/strategies", json={"name": "池子", "definition": {**DEF, "universe": {"scope": ["watch"]}}}).json()
    r = c.post(f"/api/v1/publish/items/strategy/{bad['id']}", json={"form": {}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "precheck" and "观察池" in r.json()["error"]["message"]
    sg = c.post("/api/v1/me/strategies", json={"name": "金叉", "definition": DEF}).json()
    cloud.bt_left = 1
    r = c.post(f"/api/v1/publish/items/strategy/{sg['id']}", json={"form": {"mode": "share", "pricing": {"intraday": {"30": 300}}}}).json()
    assert r["submit"]["state"] == "backtesting"
    swid = r["work"]["id"]
    assert c.post(f"/api/v1/publish/works/{swid}/submit").json()["status"] == "checked"
    assert cloud.pworks[swid]["pricing"] == {"intraday": {"30": 300}}

    # 从市场下载的别人的作品不能再发布
    cp = st.formulas.create({"kind": "screen", "name": "放量", "source": "XG:V>MA(V,5)*2;"}, origin={"work_id": 3, "author": "老王"})
    assert "市场下载" in c.get(f"/api/v1/publish/items/screen/{cp['id']}").json()["precheck"][0]

    # 开发者中心：作品带上本机的对应；网页入口给全地址
    d = c.get("/api/v1/publish/developer").json()
    mine = {w["id"]: w["local"] for w in d["works"]}
    assert mine[wid] == {"kind": "indicator", "id": f["id"], "name": "量比", "changed": False}
    assert d["web"]["developer"] == URL + "/#/developer"

    # 截图、插件包；改东西只限本机（局域网设备不行）
    assert c.post("/api/v1/publish/images", json={"data": PNG}).json() == {"id": 55}
    assert c.get("/api/v1/publish/images/55").content == b"\x89PNG img"
    raw = b"PK\x03\x04fake"
    assert c.post("/api/v1/publish/plugin-packages", json={"filename": "C:/x/demo-1.0.0.atlaspkg",
                                                           "data": base64.b64encode(raw).decode()}).json()["status"] == "queued"
    assert cloud.packages == [("demo-1.0.0.atlaspkg", raw)]
    assert c.get("/api/v1/publish/plugin-packages").json()["uploads"] == [{"filename": "demo-1.0.0.atlaspkg"}]
    lan = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("192.168.1.5", 50002))
    assert lan.post(f"/api/v1/publish/works/{wid}/submit").status_code in (401, 403)

    # 删了本机作品：对应关系也删（平台上的作品不动）
    c.delete(f"/api/v1/me/formulas/{f['id']}")
    assert f"indicator:{f['id']}" not in c.get("/api/v1/publish/local").json() and wid in cloud.pworks

    # 以前连接的设备没有 publish 权限：提示解绑后重新连接
    cloud.no_publish = True
    r = c.get("/api/v1/publish/developer")
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope" and "重新连接" in r.json()["error"]["message"]


def test_signals(o4):
    st, c, cloud = o4
    today = int(st.clock.now().strftime("%Y%m%d"))
    trade = {"symbol": "sh600519", "side": "B", "price": 1500.0, "shares": 100, "name": "贵州茅台"}
    cloud.feed = [
        {"work_id": 7, "name": "金叉", "day": today, "source": "intraday", "title": "策略「金叉」今天 14:30 调仓",
         "lines": ["买入：贵州茅台 1500.00×100＝15.0 万"], "trades": [trade]},
        {"work_id": 8, "name": "放量", "day": 20261120, "source": "intraday", "title": "策略「放量」11-20 14:30 调仓",
         "lines": ["卖出：…"], "trades": [trade]},                                # 以前的：只记下看到哪天，不发消息
        {"work_id": 9, "name": "空仓", "day": today, "source": "intraday", "title": "策略「空仓」", "lines": [], "trades": []},
    ]
    r = c.post("/api/v1/signals/poll").json()
    assert r["sent"] == 1 and len(r["items"]) == 3
    with st.db.read() as cx:
        rows = [dict(x) for x in cx.execute("SELECT source, kind, title, risk, tag, url FROM notifications").fetchall()]
        seen = {x["work_id"]: x["day"] for x in cx.execute("SELECT work_id, day FROM signal_seen").fetchall()}
    assert rows == [{"source": "market", "kind": "signal", "title": "策略「金叉」今天 14:30 调仓", "risk": RISK, "tag": "调仓",
                     "url": "/#/strategies?tab=subs&work=7"}]
    assert seen == {7: today, 8: 20261120, 9: today}
    assert c.post("/api/v1/signals/poll").json() == {"items": [], "sent": 0}            # 带上看到的日期：不再给
    assert parse_qs(urlparse(cloud.got[-1][1]).query)["since"] == [f"7:{today},8:20261120,9:{today}"]
    # 换账号重新连接（设备号变了）：看到哪天各记各的，新连接照样收到今天的调仓
    dev0 = st.market.device_id()
    st.market.device_id = lambda: "another-device"
    r = c.post("/api/v1/signals/poll").json()
    assert r["sent"] == 1 and "since" not in parse_qs(urlparse(cloud.got[-1][1]).query)
    st.market.device_id = lambda: dev0
    assert c.post("/api/v1/signals/poll").json() == {"items": [], "sent": 0}            # 换回来：原来的记录还在

    # 订阅、账本转发；订阅开关只限本机
    assert c.post("/api/v1/signals/works/7/sub", json={"on": True, "days": 30, "idem": "sub-7-test-1"}).json()["on"] is True
    assert ("POST", "/signals/v1/works/7/sub", {"on": True, "days": 30, "idem": "sub-7-test-1"}) in cloud.got
    subs = c.get("/api/v1/signals/subs").json()
    assert subs["items"][0]["seen_day"] == today and subs["last_poll"]["sent"] == 0
    assert c.get("/api/v1/signals/works/7/book").json()["work_id"] == 7
    c.get("/api/v1/signals/works/7/record?seg=backtest")
    assert cloud.got[-1][1] == "/signals/v1/works/7/record?seg=backtest"

    # 连不上：如实报错，不动看到的日期
    cloud.down = True
    assert c.post("/api/v1/signals/poll").json()["error"]["code"] == "market_unreachable"


def test_signal_poll_interval(cfg):
    state = State(cfg)
    class Clock:
        def __init__(self, s):
            self.t = datetime.fromisoformat(s).replace(tzinfo=BEIJING)

        def now(self):
            return self.t
    s = lambda t: Signals(None, state.db, None, Clock(t)).wait_seconds()       # noqa: E731
    assert s("2026-12-07 14:30") == 20 and s("2026-12-07 14:56") == 600 and s("2026-12-07 16:50") == 60
    assert s("2026-12-07 10:00") == 600 and s("2026-12-05 14:30") == 1800      # 周六
