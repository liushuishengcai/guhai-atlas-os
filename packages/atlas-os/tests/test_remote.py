"""远程插件与收费作品（O3 第 3 批，atlas_os/remote.py）：远程插件的安装规则、图层 / 列 / 数据函数 / 选股器转发（402 原样、
离线用最近一次的结果、K 线对不上带 mismatch）、按用户任务一轮（个人数据按权限、消息和存储写回本机）、收费作品、价格和购买。
平台用假的（FakeRemote：test_marketplace 的 FakeShop 加 /remote/v1 和计费接口），约定同平台 gateway/remote_routes.py。"""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from starlette.testclient import TestClient

from atlas_os.gateway import create_app
from atlas_os.plugins import PluginStorage
from atlas_os.plugins import package as pk
from atlas_os.remote import align_work

_spec = importlib.util.spec_from_file_location("_shop_helpers", Path(__file__).parent / "test_marketplace.py")
_m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m)
FakeShop, URL, connect = _m.FakeShop, _m.URL, _m.connect
_gspec = importlib.util.spec_from_file_location("_gateway_helpers_remote", Path(__file__).parent / "test_gateway.py")
_g = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(_g)

PID = "guhai/holding-demo"
MANIFEST = {
    "id": PID, "name": "持仓演示", "version": "1.0.0", "runtime": "remote", "scope": "per_user", "publisher": "guhai",
    "risk_level": "signal", "description": "测试用的远程插件显示包。", "permissions": ["read:holdings", "notify", "storage"],
    "settings": [{"key": "style", "label": "风格", "choices": {"a": "稳健", "b": "激进"}, "default": "a"}],
    "provides": {
        "engine": {"entry": "demo:facts", "periods": ["1d"]},
        "layer": {"entry": "web/layer.js"},
        "column": [{"id": "pnl", "place": "holdings", "title": "盈亏", "headers": ["盈亏"], "entry": "demo:col", "web": "web/col.js",
                    "params": ["cost", "buy_date"]}],
        "data": [{"id": "summary", "entry": "demo:summary", "user": True}, {"id": "board", "entry": "demo:board"}],
        "screener": [{"id": "hot", "title": "热门", "summary": "选热门股", "entry": "demo:screen"}],
        "job": [{"id": "check", "title": "检查持仓", "entry": "demo:job", "audience": "installed", "schedule": "15:10",
                 "on_demand": {"per_day": 3}}],
    },
}


def display_pkg(key, manifest=None) -> bytes:
    """显示包：清单 + web/ 前端文件（平台 plugins/remote_pkg.py 打包写法同 pk.pack），key 给了就签名。"""
    root = Path(tempfile.mkdtemp(prefix="rdemo-"))
    (root / "web").mkdir()
    (root / "manifest.yaml").write_text(yaml.safe_dump(manifest or MANIFEST, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (root / "web" / "layer.js").write_text("export function render(){}\n", encoding="utf-8")
    (root / "web" / "col.js").write_text("export function cells(v){return [{text:String(v)}]}\n", encoding="utf-8")
    try:
        return pk.build(root, key)
    finally:
        shutil.rmtree(root, ignore_errors=True)


class FakeRemote(FakeShop):
    """FakeShop 加 /remote/v1、价格购买、收费作品添加。"""

    def __init__(self, key):
        super().__init__(key)
        self.got: list = []                       # [(method, path, body)]
        self.need = None                          # 下一次计算返回 402 的 code
        self.rounds: dict = {}
        self.added: set = set()
        self.last_bar = None
        self.slow = False                         # True：连上了但不回复（读超时）
        self.col_need = None                      # 列：每只都返回这个错误（平台对列是 200 + 每只的错误）
        self.timeouts: list = []                  # 每次计算请求带的超时
        self.consented: dict = {}                 # 同意过的协议 {doc: version}；没同意 points 时购买返回 409 consent_required

    def __call__(self, method, url, body, headers, timeout):
        path = url[len(URL):] if url.startswith(URL) else url
        if not (path.startswith("/remote/v1/") or re.search(r"/(billing|buy|billing-prefs|add|consent)$", path)):
            return super().__call__(method, url, body, headers, timeout)
        if self.down:
            raise OSError("network down")
        if path.startswith("/remote/v1/"):
            self.timeouts.append(timeout)
            if self.slow:
                raise TimeoutError("timed out")
        tok = (headers.get("Authorization") or "")[7:]
        if not self.access.get(tok):
            return 401, {"error": {"code": "invalid_token", "message": "x"}}
        self.got.append((method, path, body))
        if self.need and path.startswith("/remote/v1/"):
            code, self.need = self.need, None
            return 402, {"error": {"code": code, "message": "需要确认扣费或先购买", "price": 2, "unit": "symbol_day"}}
        if m := re.fullmatch(r"/remote/v1/facts/([a-z0-9-]+/[a-z0-9-]+)/(\w+)/(\w+)\?(.*)", path):
            return 200, {"facts": {"marks": [1, 2]}, "plugin": m.group(1), "version": "1.0.0", "period": m.group(2), "adjust": "qfq",
                         "last_bar": self.last_bar, "cached": False, "billing": {"charged": 2}}
        if m := re.fullmatch(r"/remote/v1/columns/([a-z0-9-]+/[a-z0-9-]+)/(\w+)", path):
            if self.col_need:
                rows = {r["symbol"]: {"error": {"code": self.col_need, "message": "需要确认扣费或购买"}} for r in body["rows"]}
                return 200, {"column": {"key": m.group(1) + "#" + m.group(2)}, "rows": rows, "need": self.col_need}
            rows = {r["symbol"]: {"value": r["params"].get("cost"), "cached": False, "billing": {"charged": 0}} for r in body["rows"]}
            return 200, {"column": {"key": m.group(1) + "#" + m.group(2)}, "rows": rows, "need": None}
        if m := re.fullmatch(r"/remote/v1/data/([a-z0-9-]+/[a-z0-9-]+)/(\w+)", path):
            out = {"value": {"params": body.get("params"), "seen": sorted((body.get("storage") or {}).keys())}, "cached": False,
                   "billing": {"charged": 0}}
            if "storage" in body:
                out["storage"] = {"last": {"n": len(body["storage"]) + 1}, "old": None}
            return 200, out
        if m := re.fullmatch(r"/remote/v1/screen/([a-z0-9-]+/[a-z0-9-]+)/(\w+)", path):
            return 200, {"day": "2026-12-04", "total": 2, "hits": [{"symbol": "sh600000", "name": "浦发银行", "note": "热"},
                                                                     {"symbol": "sz000001", "name": "平安银行", "note": "热"}],
                         "billing": {"charged": 1}, "plugin": m.group(1), "screener": m.group(2)}
        if m := re.fullmatch(r"/remote/v1/rounds/([a-z0-9-]+/[a-z0-9-]+)/(\w+)", path):
            rid = f"r{len(self.rounds) + 1:08d}"
            self.rounds[rid] = {"body": body, "polls": 0}
            return 200, {"id": rid, "state": "queued"}
        if m := re.fullmatch(r"/remote/v1/rounds/(\w+)", path):
            r = self.rounds.get(m.group(1))
            if r is None:
                return 404, {"error": {"code": "not_found", "message": "没有这一轮"}}
            if method == "DELETE":
                r["deleted"] = True
                return 200, {"ok": True}
            r["polls"] += 1
            if r["polls"] < 2:
                return 200, {"id": m.group(1), "state": "running"}
            hs = r["body"].get("holdings") or []
            return 200, {"id": m.group(1), "state": "done", "ok": True, "error": None, "result": {"users": 1, "holdings": len(hs)},
                         "notices": [{"title": f"持仓 {len(hs)} 只", "lines": ["今天收盘检查"], "dedup": "d1", "tag": "提醒",
                                      "symbol": "sh600000", "kind": "signal"}],
                         "storage": {"checked": {"times": 1}}}
        if m := re.fullmatch(r"/remote/v1/works/(\d+)/run", path):
            return 200, {"ok": True, "outputs": [{"name": "A", "values": [1, 2, 3]}],
                         "drawings": [{"type": "text", "items": [{"i": 0, "text": "x"}, {"i": 2, "text": "y"}]}],
                         "t": [100, 200, 300], "last_bar": 300, "billing": {"charged": 3}}
        if m := re.fullmatch(r"/remote/v1/works/(\d+)/screen", path):
            return 200, {"day": "2026-12-04", "total": 5000, "hits": [{"symbol": "sh600000", "name": "浦发银行", "note": "N=5"}],
                         "billing": {"charged": 1}}
        if m := re.fullmatch(r"/market/v1/plugins/([a-z0-9-]+/[a-z0-9-]+)/billing", path):
            return 200, {"mode": "member", "free": False, "per_use": {"price": 2, "unit": "symbol_day"}}
        if re.fullmatch(r"/market/v1/plugins/[a-z0-9-]+/[a-z0-9-]+/buy", path):
            if self.consented.get("points") != "v1":
                return 409, {"error": {"code": "consent_required", "message": "请先阅读并同意《积分规则》",
                                       "docs": {"points": {"version": "v1", "title": "积分规则"}}}}
            return 200, {"ok": True, "until": "2026-12-31"}
        if path == "/market/v1/consent":
            if body["agreed"].get("points") != "v1":
                return 400, {"error": {"code": "bad_version", "message": "points 的版本不是当前版本"}}
            self.consented.update(body["agreed"])
            return 200, {"ok": True, "needs_consent": []}
        if re.fullmatch(r"/market/v1/plugins/[a-z0-9-]+/[a-z0-9-]+/billing-prefs", path):
            return 200, {"auto": body["auto"], "daily_cap": body["daily_cap"]}
        if m := re.fullmatch(r"/market/v1/works/(\d+)/add", path):
            (self.added.add if method == "POST" else self.added.discard)(int(m.group(1)))
            return 200, {"ok": True}
        return 404, {"error": {"code": "not_found", "message": path}}


@pytest.fixture
def rm(cfg):
    st = _g.built(cfg)                                     # 建好 K 线库（图层要比对本机最后一根）
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    cloud = FakeRemote(key)
    st.market.http, st.market.http_raw = cloud, cloud.raw
    st.market._start_poll = lambda: None
    import atlas_os.remote as remote_mod
    remote_mod.ROUND_POLL = 0.05
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    c.headers.update({"X-Atlas-Token": re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)})
    yield st, c, cloud, key
    st.market.stop()
    st.shelf.stop()
    st.jobs.stop()
    st.plugin_rt.close()


def _put(cloud, key, manifest=None):
    raw = display_pkg(key, manifest)
    p = pk.open_package(raw)
    cloud.plugins[p.id] = {"raw": raw, "version": p.version, "sha256": p.sha256, "manifest": p.manifest}


def _install(st, c, cloud, key):
    connect(st, c, cloud)
    _put(cloud, key)
    r = c.post(f"/api/v1/market/plugins/{PID}/install").json()
    assert r["error"]["code"] == "grant_required"
    need = r["error"]["need"][0]
    assert "平台" in need["note"] and "持仓" in need["note"] and "插件存在你电脑上的数据" in need["note"]
    r = c.post(f"/api/v1/market/plugins/{PID}/install", json={"grant": ["read:holdings", "notify"]}).json()
    assert r["installed"] == PID and r["signed"], r


def wait_run(c, rid, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        out = c.get(f"/api/v1/plugin-run/{rid}").json()
        if out["state"] in ("done", "failed"):
            return out
        time.sleep(0.1)
    raise AssertionError("运行没结束")


def test_install_rules(rm, tmp_path):
    st, c, cloud, key = rm
    _install(st, c, cloud, key)
    p = next(x for x in c.get("/api/v1/plugins").json()["plugins"] if x["id"] == PID)
    assert p["loaded"] and p["runtime"] == "remote" and p["layer"] == "web/layer.js"
    assert c.get(f"/plugins/{PID}/web/col.js").status_code == 200                    # 显示文件照常给前端
    # 没签名的远程插件：开发者模式里也不装、不加载
    c.post("/api/v1/plugins/dev", json={"on": True})
    other = {**MANIFEST, "id": "guhai/other-demo"}
    r = c.post("/api/v1/plugins/install", content=display_pkg(None, other))
    assert r.status_code == 403 and r.json()["error"]["code"] == "unsigned"
    # 远程插件的文件夹不能关联
    d = tmp_path / "dev-remote"
    (d / "web").mkdir(parents=True)
    (d / "manifest.yaml").write_text(yaml.safe_dump(other, allow_unicode=True), encoding="utf-8")
    (d / "web" / "layer.js").write_text("x", encoding="utf-8")
    (d / "web" / "col.js").write_text("x", encoding="utf-8")
    r = c.post("/api/v1/plugins/dev/link", json={"path": str(d)})
    assert r.status_code == 400 and r.json()["error"]["code"] == "remote_plugin"
    # 远程插件不进插件子进程
    from atlas_os.plugins.runtime import worker_init
    assert PID not in worker_init(st.plugins, st.cfg.panel_dir, st.cfg.home, None)["plugins"]


def test_compute_forwarding(rm):
    st, c, cloud, key = rm
    _install(st, c, cloud, key)
    t = st.bars.load("sh600000", "1d", "qfq", 1)["t"][-1]
    # 图层：转发；最后一根和本机一样时没有 mismatch
    cloud.last_bar = t
    r = c.get(f"/api/v1/facts/{PID}/1d/sh600000?adjust=qfq&idem=abcdefgh12").json()
    assert r["facts"] == {"marks": [1, 2]} and r["remote"] and "mismatch" not in r
    assert cloud.got[-1][1].startswith(f"/remote/v1/facts/{PID}/1d/sh600000?adjust=qfq&idem=abcdefgh12")
    cloud.last_bar = t + 86400
    assert c.get(f"/api/v1/facts/{PID}/1d/sh600000").json()["mismatch"] == {"remote": t + 86400, "local": t}
    # 要确认扣费：402 原样给前端；带 confirm=1 再来
    cloud.need = "confirm"
    r = c.get(f"/api/v1/facts/{PID}/1d/sh600000")
    assert r.status_code == 402 and r.json()["error"]["code"] == "confirm" and r.json()["error"]["price"] == 2
    c.get(f"/api/v1/facts/{PID}/1d/sh600000?confirm=1")
    assert "confirm=1" in cloud.got[-1][1]
    # 连不上：用最近一次的结果，带 stale
    cloud.down = True
    r = c.get(f"/api/v1/facts/{PID}/1d/sh600000").json()
    assert r["facts"] == {"marks": [1, 2]} and r["stale"] and "连不上" in r["stale_reason"]
    assert c.get(f"/api/v1/facts/{PID}/1d/sz000001").json()["error"]["code"] == "market_unreachable"   # 没有上次的
    cloud.down = False
    # 平台算得慢（读超时）：单独报 market_timeout，也用上次的结果；图层等得比平台的计算上限久
    cloud.slow = True
    r = c.get(f"/api/v1/facts/{PID}/1d/sh600000").json()
    assert r["stale"] and "秒没有回复" in r["stale_reason"] and cloud.timeouts[-1] >= 125
    r = c.get(f"/api/v1/facts/{PID}/1d/sz000001")
    assert r.status_code == 504 and r.json()["error"]["code"] == "market_timeout"
    cloud.slow = False
    # 列：同意了读持仓才发成本、买入日
    assert c.post("/api/v1/me/holdings", json={"symbol": "sh600000", "cost": 10, "shares": 100}).status_code == 201
    o = c.get("/api/v1/columns/holdings").json()
    col = o["columns"][0]
    assert col["key"] == PID + "#pnl" and col["remote"] and o["rows"]["sh600000"][PID + "#pnl"]["value"] == 10
    sent = cloud.got[-1][2]
    assert sent["rows"] == [{"symbol": "sh600000", "params": {"cost": 10.0, "buy_date": None}}] and sent["options"] == {}
    cloud.col_need = "need_purchase"                                  # 每只都是「要先购买」：照实给，不顶掉上次有值的结果
    o = c.get("/api/v1/columns/holdings").json()
    assert o["columns"][0]["need"] == "need_purchase" and o["rows"]["sh600000"][PID + "#pnl"]["error"]["code"] == "need_purchase"
    cloud.col_need = None
    cloud.down = True
    o = c.get("/api/v1/columns/holdings").json()                     # 离线：上次的结果
    assert o["rows"]["sh600000"][PID + "#pnl"]["value"] == 10 and o["columns"][0]["stale"]
    cloud.down = False
    # 数据函数：按用户的带存储快照，改动写回本机；不按用户的不带
    PluginStorage(st.db, PID).put("old", 1)
    v = c.get(f"/api/v1/plugin-data/{PID}/summary").json()
    assert v["value"]["seen"] == ["old"] and cloud.got[-1][2]["storage"] == {"old": 1}
    s = PluginStorage(st.db, PID)
    assert s.get("old") is None and s.get("last") == {"n": 2}
    c.get(f"/api/v1/plugin-data/{PID}/board")
    assert "storage" not in cloud.got[-1][2]
    # 选股器：范围是板块就按板块，有观察池就发名单；本机按范围再筛、存记录
    r = c.post("/api/v1/screen/runs", json={"plugin": PID, "screener": "hot", "params": {}, "scope": ["all"]}).json()
    assert [h["symbol"] for h in r["hits"]] == ["sh600000", "sz000001"] and r["billing"] == {"charged": 1}
    assert cloud.got[-1][2]["scope"] == {"boards": ["all"]}
    c.post("/api/v1/me/watchlist", json={"symbol": "sz000001"})
    r = c.post("/api/v1/screen/runs", json={"plugin": PID, "screener": "hot", "params": {}, "scope": ["watch"]}).json()
    assert cloud.got[-1][2]["scope"] == {"symbols": ["sz000001"]} and [h["symbol"] for h in r["hits"]] == ["sz000001"]
    assert c.get("/api/v1/screen/runs").json()["runs"][0]["plugin"] == PID


def test_round(rm):
    st, c, cloud, key = rm
    _install(st, c, cloud, key)
    c.post("/api/v1/me/holdings", json={"symbol": "sh600000", "cost": 10, "shares": 100})
    c.put(f"/api/v1/me/plugins/{PID}/options", json={"key": "style", "value": "b"})
    r = c.post(f"/api/v1/plugin-runs/{PID}/check", json={})
    assert r.status_code == 200, r.text
    out = wait_run(c, r.json()["id"])
    assert out["ok"] is True, out
    assert out["result"]["result"] == {"users": 1, "holdings": 1} and out["result"]["notices"] == 1 and out["result"]["remote"]
    body = next(iter(cloud.rounds.values()))["body"]
    assert body["trigger"] == "manual" and body["holdings"][0]["symbol"] == "sh600000" and body["holdings"][0]["cost"] == 10.0
    assert body["options"]["style"] == "b" and body["account"] == {"total_asset": None, "cash": None}
    assert "watchlist" not in body and "storage" in body                        # 没申请读观察池；申请了存储
    assert next(iter(cloud.rounds.values())).get("deleted")                     # 取到结果就请平台删掉
    m = c.get("/api/v1/me/notifications").json()["items"][0]
    assert m["title"] == "持仓 1 只" and m["symbol"] == "sh600000" and m["tag"] == "提醒"
    assert PluginStorage(st.db, PID).get("checked") == {"times": 1}
    # 定时：打开自动运行才排，全站的任务不排；不等本机建库
    names = [j.name for j in st.jobs.plan()]
    assert names == []
    c.put(f"/api/v1/me/plugins/{PID}/options", json={"key": "auto@check", "value": True})
    jobs = st.jobs.plan()
    assert [j.name for j in jobs] == [f"plugin:{PID}#check@15:10"] and jobs[0].after is None


def test_works_and_billing(rm):
    st, c, cloud, key = rm
    connect(st, c, cloud)
    cloud.add_work(21, "indicator", "付费指标", pane="main", params=[{"name": "N", "min": 1, "max": 9, "default": 5}])
    cloud.works[21].update(delivery="remote", billing={"mode": "pay"})
    cloud.add_work(22, "screen", "付费选股", pane="sub", params=[])
    cloud.works[22].update(delivery="remote", billing={"mode": "author"})
    assert c.post("/api/v1/market/works/21/add").json()["added"] is True and 21 in cloud.added
    items = c.get("/api/v1/me/work-installs?kind=indicator").json()["items"]
    assert items[0]["work_id"] == 21 and items[0]["pane"] == "main" and items[0]["params"][0]["name"] == "N" and not items[0]["mine"]
    # 指标：本机 K 线不发给平台，结果按时间对齐到本机这段
    r = c.post("/api/v1/works/21/run", json={"symbol": "sh600000", "period": "1d", "bars": {"t": [200, 300, 400]}, "values": {"N": 5}}).json()
    assert "bars" not in cloud.got[-1][2] and cloud.got[-1][2]["values"] == {"N": 5}
    assert r["outputs"][0]["values"] == [2, 3, None] and r["drawings"][0]["items"] == [{"i": 1, "text": "y"}]
    assert r["mismatch"] == {"remote": 300, "local": 400} and "t" not in r
    assert c.post("/api/v1/works/22/run", json={"symbol": "sh600000"}).json()["error"]["code"] == "not_found"   # 没添加
    # 选股公式作品
    c.post("/api/v1/market/works/22/add")
    idx = c.get("/api/v1/screen").json()
    assert idx["works"][0]["id"] == 22 and idx["works"][0]["mine"]
    r = c.post("/api/v1/screen/runs", json={"work": 22, "params": {}, "scope": ["all"]}).json()
    assert r["hits"][0]["symbol"] == "sh600000" and r["title"] == "作品：付费选股" and r["billing"] == {"charged": 1}
    # 市场目录说账号上已经移除了：本机跟着删
    st.remote.sync_works([{"type": "work", "work_id": 21, "delivery": "remote", "added": False},
                          {"type": "work", "work_id": 22, "delivery": "remote", "added": True}])
    assert [w["work_id"] for w in c.get("/api/v1/me/work-installs").json()["items"]] == [22]
    assert c.delete("/api/v1/market/works/22/add").json()["added"] is False and 22 not in cloud.added
    # 价格、购买、自动扣费：转发到市场；购买只限本机
    assert c.get(f"/api/v1/me/plugins/{PID}/billing").json()["mode"] == "member"
    r = c.post(f"/api/v1/me/plugins/{PID}/buy", json={"days": 30, "idem": "abcdefgh"})   # 先要同意积分规则：协议带市场网页地址
    assert r.status_code == 409 and r.json()["error"]["docs"]["points"]["url"] == URL + "/#/docs/points"
    assert c.post("/api/v1/market/consent", json={"agreed": []}).status_code == 400
    assert c.post("/api/v1/market/consent", json={"agreed": {"points": "v0"}}).json()["error"]["code"] == "bad_version"
    assert c.post("/api/v1/market/consent", json={"agreed": {"points": "v1"}}).json()["ok"] is True
    assert c.post(f"/api/v1/me/plugins/{PID}/buy", json={"days": 30, "idem": "abcdefgh"}).json()["until"] == "2026-12-31"
    assert c.post(f"/api/v1/me/plugins/{PID}/billing-prefs", json={"auto": True, "daily_cap": 20}).json() == {"auto": True, "daily_cap": 20}
    lan = TestClient(create_app(st), base_url="http://192.0.2.10:17800", client=("192.0.2.20", 50002))
    assert lan.post(f"/api/v1/me/plugins/{PID}/buy", json={"days": 30}).status_code in (401, 403)
    assert lan.post("/api/v1/market/consent", json={"agreed": {"points": "v1"}}).status_code in (401, 403)


def test_offline_without_market(rm):
    st, c, cloud, key = rm
    _install(st, c, cloud, key)
    c.delete("/api/v1/market/connect")                     # 解绑了：远程插件如实报要先连接
    r = c.get(f"/api/v1/plugin-data/{PID}/summary")
    assert r.status_code == 409 and r.json()["error"]["code"] == "remote_offline"


def test_align_work_shapes():
    assert align_work({"ok": False, "t": [1]}, [1]) == {"ok": False}
    out = align_work({"ok": True, "outputs": [{"values": [5]}], "drawings": [], "t": [9]}, [1, 2])
    assert out["outputs"][0]["values"] == [None, None] and out["mismatch"] == {"remote": 9, "local": 2}
    assert json.dumps(out)
