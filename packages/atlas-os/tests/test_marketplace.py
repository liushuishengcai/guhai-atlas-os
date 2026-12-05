"""市场目录与免费下载（O3 第 2 批，atlas_os/marketplace.py）：目录、下载作品存成本地副本、装签名插件（同意权限、对不上的包、
没签名的包）、签名清单（验签、旧清单回放、吊销停用、更新提示）、只限本机。
市场用假的（FakeShop：FakeCloud 加 /market/v1），接口约定和平台 /market/v1 一样（平台那边的实现和测试在平台仓库）。
签名用测试里临时生成的 Ed25519 密钥（改插件管理器的可信公钥），不用正式密钥。"""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import secrets
import shutil
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from starlette.testclient import TestClient

from atlas_os.gateway import State, create_app
from atlas_os.marketplace import MANIFEST_PREFIX, verify_manifest
from atlas_os.plugins import package as pk

_spec = importlib.util.spec_from_file_location("_market_helpers", Path(__file__).parent / "test_market.py")
_m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m)
FakeCloud, URL, connect = _m.FakeCloud, _m.URL, _m.connect

EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "plugins"
STRATEGY = {"mode": "blocks", "universe": {"scope": ["all"], "exclude_st": True, "exclude_new_days": 0, "exclude_bj": True},
            "buy": {"op": "all", "items": [{"block": "ma_cross_up", "params": {"F": 3, "S": 5}}]}, "rank": None,
            "sell": {"take_profit": None, "stop_loss": 8, "max_hold": 5, "rank_exit": None, "cond": None},
            "position": {"mode": "equal", "n": 2}, "timing": None}


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class FakeShop(FakeCloud):
    """FakeCloud 加平台 /market/v1：目录、作品、插件、下载链接、插件包、签名清单。"""

    def __init__(self, key: Ed25519PrivateKey):
        super().__init__()
        self.key = key
        self.works, self.plugins, self.links, self.downloads = {}, {}, {}, []
        self.seq, self.revoked = 0, []
        self.manifest = None
        self.tamper = None                       # 下一次取包时改掉的内容（测包对不上）

    # ---- 准备数据
    def add_work(self, wid, kind, name, **snap):
        self.works[wid] = {"work_id": wid, "plugin_id": f"u7/work-{wid}", "kind": kind, "name": name, "version": snap.pop("version", 1),
                           "author": "老王", **snap}

    def add_plugin(self, root: Path, sign=True):
        raw = pk.build(root, self.key if sign else None)
        p = pk.open_package(raw)
        self.plugins[p.id] = {"raw": raw, "version": p.version, "sha256": p.sha256, "manifest": p.manifest}
        return p

    def sign_manifest(self, seq=None, key=None):
        self.seq = seq if seq is not None else self.seq + 1
        doc = _canonical({"format": 1, "seq": self.seq, "issued": "2026-12-04T20:00:00+08:00", "revoked": self.revoked,
                          "latest": {pid: {"version": v["version"], "sha256": v["sha256"]} for pid, v in self.plugins.items()}})
        k = key or self.key
        pub = k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.manifest = {"seq": self.seq, "doc": doc, "key": pk.key_id(pub),
                         "sig": base64.b64encode(k.sign((MANIFEST_PREFIX + doc).encode())).decode()}
        return self.manifest

    # ---- 接口
    def __call__(self, method, url, body, headers, timeout):
        if not url.startswith(URL + "/market/v1/"):
            return super().__call__(method, url, body, headers, timeout)
        path = url[len(URL):]
        self.calls.append((method, path, None))
        if self.down:
            raise OSError("network down")
        err = lambda code, status=400: (status, {"error": {"code": code, "message": code}})   # noqa: E731
        tok = (headers.get("Authorization") or "")[7:]
        s = self.access.get(tok)
        if not s or s not in self.sessions.values():
            return err("invalid_token", 401)
        if path == "/market/v1/catalog":
            items = [{"type": "work", "id": w["plugin_id"], "work_id": w["work_id"], "kind": w["kind"], "name": w["name"],
                      "version": w["version"], "author": w["author"]} for w in self.works.values()]
            items += [{"type": "plugin", "id": pid, "kind": "plugin", "name": v["manifest"]["name"], "version": v["version"],
                       "license": v["manifest"].get("license")} for pid, v in self.plugins.items()]
            return 200, {"items": items}
        if m := re.fullmatch(r"/market/v1/works/(\d+)(/download)?", path):
            w = self.works.get(int(m.group(1)))
            if not w:
                return err("not_found", 404)
            if m.group(2):
                self.downloads.append(w["plugin_id"])
                return 200, dict(w)
            return 200, {**w, "images": [5], "reviews": None}
        if m := re.fullmatch(r"/market/v1/plugins/([a-z0-9-]+/[a-z0-9-]+)(/download)?", path):
            v = self.plugins.get(m.group(1))
            if not v:
                return err("not_found", 404)
            if m.group(2):
                tok = secrets.token_urlsafe(12)
                self.links[tok] = m.group(1)
                self.downloads.append(m.group(1))
                return 200, {"url": "/market/v1/blob/" + tok, "plugin_id": m.group(1), "version": v["version"], "sha256": v["sha256"],
                             "expires_in": 300}
            return 200, {"id": m.group(1), "name": v["manifest"]["name"], "version": v["version"], "permissions": []}
        if path == "/market/v1/manifest":
            return (200, dict(self.manifest)) if self.manifest else err("not_ready", 503)
        return err("not_found", 404)

    def raw(self, method, url, headers, timeout, limit):
        path = url[len(URL):]
        if path.startswith("/market/v1/blob/"):
            pid = self.links.pop(path[16:], None)
            if not pid:
                return 404, b'{"error":{"code":"not_found","message":"expired"}}', "application/json"
            raw = self.plugins[pid]["raw"]
            if self.tamper:
                raw, self.tamper = self.tamper, None
            return 200, raw, "application/zip"
        if path.startswith("/market/v1/work-images/"):
            s = self.access.get((headers.get("Authorization") or "")[7:])
            if not s:
                return 401, b'{"error":{"code":"invalid_token","message":"x"}}', "application/json"
            return 200, b"\x89PNG fake", "image/png"
        return 404, b"{}", "application/json"


def _copy(name: str, tmp_path: Path) -> Path:
    root = tmp_path / ("src-" + name)
    shutil.copytree(EXAMPLES / name, root, ignore=shutil.ignore_patterns("__pycache__", "dist", ".pytest_cache"))
    return root


@pytest.fixture
def shop(cfg):
    st = State(cfg)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    cloud = FakeShop(key)
    st.market.http, st.market.http_raw = cloud, cloud.raw
    st.market._start_poll = lambda: None
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    c.headers.update({"X-Atlas-Token": re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)})
    yield st, c, cloud
    st.market.stop()
    st.shelf.stop()
    st.plugin_rt.close()


def test_needs_connection(shop):
    st, c, cloud = shop
    assert c.get("/api/v1/market/catalog").json()["error"]["code"] == "market_disconnected"
    connect(st, c, cloud)
    assert c.get("/api/v1/market/catalog").json()["items"] == []
    assert c.get("/api/v1/market/manifest").json()["seq"] is None
    assert c.post("/api/v1/market/manifest").json()["error"]["code"] == "not_ready"


def test_download_works(shop):
    st, c, cloud = shop
    connect(st, c, cloud)
    cloud.add_work(11, "indicator", "双均线 金叉", source="A:MA(C,N);", params=[{"name": "N", "min": 1, "max": 50, "default": 5}], pane="main")
    cloud.add_work(12, "screen", "放量选股", source="XG:C>0;", params=[], pane="sub")
    cloud.add_work(13, "strategy", "均线策略", definition=STRATEGY)
    c.post("/api/v1/me/formulas", json={"kind": "indicator", "name": "双均线金叉", "source": "A:C;"})     # 先占掉同名
    items = {x["id"]: x for x in c.get("/api/v1/market/catalog").json()["items"]}
    assert items["u7/work-11"]["copies"] == []
    r = c.post("/api/v1/market/works/11/download").json()
    assert r["type"] == "formula" and r["name"] == "双均线金叉2" and not r["existing"]                  # 空格去掉、重名加 2
    f = c.get(f"/api/v1/me/formulas/{r['id']}").json()
    assert f["source"] == "A:MA(C,N);" and f["pane"] == "main" and f["params"][0]["default"] == 5
    assert f["origin"]["plugin_id"] == "u7/work-11" and f["origin"]["author"] == "老王" and "老王" in f["note"]
    again = c.post("/api/v1/market/works/11/download").json()
    assert again["existing"] and again["id"] == r["id"]                                                   # 同一版本不重复存
    cloud.works[11]["version"] = 2
    assert not c.post("/api/v1/market/works/11/download").json()["existing"]                             # 新版本另存一份
    s = c.post("/api/v1/market/works/13/download").json()
    assert s["type"] == "strategy" and c.get(f"/api/v1/me/strategies/{s['id']}").json()["origin"]["version"] == 1
    assert c.post("/api/v1/market/works/12/download").json()["kind"] == "screen"
    items = {x["id"]: x for x in c.get("/api/v1/market/catalog").json()["items"]}
    assert len(items["u7/work-11"]["copies"]) == 2 and items["u7/work-13"]["copies"][0]["type"] == "strategy"
    assert c.get("/api/v1/market/works/11").json()["copies"]
    img = c.get("/api/v1/market/work-images/5")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content.startswith(b"\x89PNG")
    assert c.post("/api/v1/market/works/99/download").json()["error"]["code"] == "not_found"
    assert cloud.downloads.count("u7/work-11") == 3


def test_install_plugins(shop, tmp_path):
    st, c, cloud = shop
    connect(st, c, cloud)
    cloud.add_plugin(_copy("range-marks", tmp_path))
    cloud.add_plugin(_copy("wecom-bot", tmp_path))
    r = c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()
    assert r["installed"] == "atlas-examples/range-marks" and r["signed"]
    rows = {p["id"]: p for p in c.get("/api/v1/plugins").json()["plugins"]}
    assert rows["atlas-examples/range-marks"]["loaded"] and rows["atlas-examples/range-marks"]["signed"]
    # 要同意联网权限：第一次 409，带上同意的权限再装，不再下载
    e = c.post("/api/v1/market/plugins/atlas-examples/wecom-bot/install").json()["error"]
    assert e["code"] == "grant_required" and e["need"][0]["perms"][0]["key"] == "network:qyapi.weixin.qq.com"
    n = cloud.downloads.count("atlas-examples/wecom-bot")
    r = c.post("/api/v1/market/plugins/atlas-examples/wecom-bot/install", json={"grant": ["network:qyapi.weixin.qq.com"]}).json()
    assert r["installed"] == "atlas-examples/wecom-bot" and cloud.downloads.count("atlas-examples/wecom-bot") == n
    cat = {x["id"]: x for x in c.get("/api/v1/market/catalog").json()["items"]}
    assert cat["atlas-examples/range-marks"]["installed"]["version"] and not cat["atlas-examples/range-marks"]["update"]
    d = c.get("/api/v1/market/plugins/atlas-examples/range-marks").json()
    assert d["installed"]["loaded"] and d["revoked"] is None
    assert c.get("/api/v1/market/plugins/Bad/x").status_code in (400, 404)


def test_install_rejects_bad_packages(shop, tmp_path):
    st, c, cloud = shop
    connect(st, c, cloud)
    root = _copy("range-marks", tmp_path)
    cloud.add_plugin(root, sign=False)
    e = c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()["error"]
    assert e["code"] == "bad_signature"                                       # 市场给的没签名：开发者模式也不装
    cloud.add_plugin(root)
    other = Ed25519PrivateKey.generate()
    cloud.tamper = pk.build(root, other)                                      # 同样内容、别的密钥签：哈希对得上，公钥不认识
    assert c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()["error"]["code"] == "bad_signature"
    (root / "README.md").write_text("改过", encoding="utf-8")
    cloud.tamper = pk.build(root, cloud.key)                                  # 内容和市场说的哈希对不上
    assert c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()["error"]["code"] == "bad_package"
    assert c.get("/api/v1/plugins").json()["plugins"] == []


def test_manifest_revoke_and_update(shop, tmp_path):
    st, c, cloud = shop
    connect(st, c, cloud)
    root = _copy("range-marks", tmp_path)
    cloud.add_plugin(root)
    assert c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").status_code == 200
    cloud.sign_manifest()
    m = c.post("/api/v1/market/manifest").json()
    assert m["seq"] == 1 and m["changed"] and m["revoked"] == [] and m["updates"] == []
    assert not c.post("/api/v1/market/manifest").json()["changed"]
    # 新版本：提示更新（发一条消息，同一版本只发一次）
    mf = (root / "manifest.yaml").read_text(encoding="utf-8")
    old_ver = re.search(r"^version:\s*\"?([\d.]+)", mf, re.M).group(1)
    (root / "manifest.yaml").write_text(mf.replace(old_ver, "9.0.0", 1), encoding="utf-8")
    cloud.add_plugin(root)
    cloud.sign_manifest()
    m = c.post("/api/v1/market/manifest").json()
    assert m["updates"] == [{"id": "atlas-examples/range-marks", "name": m["updates"][0]["name"], "installed": old_ver, "latest": "9.0.0"}]
    cat = {x["id"]: x for x in c.get("/api/v1/market/catalog").json()["items"]}
    assert cat["atlas-examples/range-marks"]["update"]
    cloud.sign_manifest()
    c.post("/api/v1/market/manifest")
    notes = [n for n in c.get("/api/v1/me/notifications").json()["items"] if n["source"] == "market"]
    assert len(notes) == 1 and "9.0.0" in notes[0]["title"]
    assert c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()["upgraded_from"] == old_ver
    # 旧清单回放：不采用
    stale = cloud.sign_manifest(seq=2)
    assert c.post("/api/v1/market/manifest").json()["error"]["code"] == "stale_manifest"
    # 签名不对、公钥不认识：不采用
    cloud.manifest = {**cloud.sign_manifest(seq=10), "doc": stale["doc"]}
    assert c.post("/api/v1/market/manifest").json()["error"]["code"] == "bad_signature"
    cloud.sign_manifest(seq=11, key=Ed25519PrivateKey.generate())
    assert c.post("/api/v1/market/manifest").json()["error"]["code"] == "unknown_key"
    # 吊销：停用、发消息、不能再装
    cloud.revoked = [{"id": "atlas-examples/range-marks", "versions": "*", "reason": "抄袭"}]
    cloud.sign_manifest(seq=12)
    m = c.post("/api/v1/market/manifest").json()
    assert m["revoked"] == [{"id": "atlas-examples/range-marks", "reason": "抄袭", "installed": True, "name": m["revoked"][0]["name"]}]
    assert m["revoked"][0]["name"] != "atlas-examples/range-marks"
    row = next(p for p in c.get("/api/v1/plugins").json()["plugins"] if p["id"] == "atlas-examples/range-marks")
    assert not row["loaded"] and "抄袭" in row["problem"] and row["revoked"] == "抄袭"
    notes = [n for n in c.get("/api/v1/me/notifications").json()["items"] if n["source"] == "market"]
    assert "下架" in notes[0]["title"] and notes[0]["url"] == "/#/market?tab=mine"
    assert c.post("/api/v1/market/plugins/atlas-examples/range-marks/install").json()["error"]["code"] == "revoked"
    assert c.delete("/api/v1/me/plugins/atlas-examples/range-marks").status_code == 200            # 卸载照常


def test_verify_manifest_shapes():
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys = {pk.key_id(pub): base64.b64encode(pub).decode()}

    def signed(doc):
        d = _canonical(doc)
        return {"doc": d, "key": pk.key_id(pub), "sig": base64.b64encode(key.sign((MANIFEST_PREFIX + d).encode())).decode()}

    assert verify_manifest(signed({"format": 1, "seq": 3, "revoked": [], "latest": {}}), keys)["seq"] == 3
    for bad in ({"format": 2, "seq": 1, "revoked": [], "latest": {}}, {"format": 1, "seq": 0, "revoked": [], "latest": {}},
                {"format": 1, "seq": 1, "revoked": [{"x": 1}], "latest": {}}, {"format": 1, "seq": 1, "revoked": [], "latest": {"a/b": 1}}):
        with pytest.raises(Exception) as ei:
            verify_manifest(signed(bad), keys)
        assert ei.value.code == "bad_manifest"
    with pytest.raises(Exception) as ei:
        verify_manifest({"doc": "x"}, keys)
    assert ei.value.code == "bad_manifest"


def test_local_only(shop):
    st, c, cloud = shop
    connect(st, c, cloud)
    st.guard.check = lambda token, ip: "device:1"           # 当成已配对的局域网设备
    st.lan_now = True
    lan = TestClient(create_app(st), base_url="http://192.0.2.10:17800", client=("192.0.2.20", 50002))
    lan.headers.update({"X-Atlas-Token": "paired-device"})
    assert lan.get("/api/v1/market/catalog").status_code == 200              # 手机上能看
    for path in ("/api/v1/market/works/1/download", "/api/v1/market/plugins/a-b/c-d/install", "/api/v1/market/manifest"):
        r = lan.post(path)
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only", path
