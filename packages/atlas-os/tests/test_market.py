"""连接股海星图市场（O3 第 1 批，atlas_os/market.py）：设备授权、令牌保存和续期、被吊销、连不上、解绑、只限本机。
市场用一个假的（FakeCloud），接口约定和平台 /device/v1 一样（平台那边的实现和测试在平台仓库）。"""
from __future__ import annotations

import json
import re
import secrets

import pytest
from starlette.testclient import TestClient

from atlas_os import config as config_mod
from atlas_os.gateway import State, create_app
from atlas_os.market import VAULT_KEY

URL = "https://market.example.test"


class FakeCloud:
    """按平台 /device/v1 的约定回话：配对码、等待、拒绝、换令牌、刷新令牌轮换、吊销、账号概况。down=True 时连不上。"""

    def __init__(self):
        self.codes, self.sessions, self.access = {}, {}, {}
        self.down = False
        self.calls = []

    def approve(self, user_code, ok=True):
        c = next(v for v in self.codes.values() if v["user_code"] == user_code)
        c["status"] = "approved" if ok else "denied"

    def revoke_all(self):
        self.sessions.clear()
        self.access.clear()

    def __call__(self, method, url, body, headers, timeout):
        assert url.startswith(URL + "/device/v1/")
        path = url[len(URL):]
        self.calls.append((method, path, (body or {}).get("grant_type")))
        if self.down:
            raise OSError("network down")
        err = lambda code, status=400, **kw: (status, {"error": {"code": code, "message": code, **kw}})   # noqa: E731
        if path == "/device/v1/code":
            dc, uc = secrets.token_hex(8), "BCDF-GHJK"
            self.codes[dc] = {"user_code": uc, "status": "pending", "name": body["name"], "scopes": body["scopes"]}
            return 200, {"device_code": dc, "user_code": uc, "expires_in": 600, "interval": 5,
                         "verification_path": "/#/device?code=" + uc}
        if path == "/device/v1/token":
            if body["grant_type"] == "device_code":
                c = self.codes.get(body["device_code"])
                if not c:
                    return err("expired_token")
                if c["status"] == "pending":
                    return err("authorization_pending")
                del self.codes[body["device_code"]]
                if c["status"] == "denied":
                    return err("access_denied")
                return 200, self._issue({"device_id": "dev1", "scope": ["market", "remote"]})
            s = self.sessions.pop(body.get("refresh_token"), None)
            if not s:
                return err("invalid_grant")
            return 200, self._issue(s)
        tok = (headers.get("Authorization") or "")[7:]
        s = self.access.get(tok)
        if not s or s not in self.sessions.values():
            return err("invalid_token", 401)
        if path == "/device/v1/me":
            return 200, {"user": {"display_name": "老张", "level": "member"}, "device": {"id": s["device_id"]},
                         "points": {"total": 120, "plugin_spendable": 100}}
        if path == "/device/v1/revoke":
            self.revoke_all()
            return 200, {"ok": True}
        return err("not_found", 404)

    def _issue(self, s):
        ref, acc = "r-" + secrets.token_hex(6), "a-" + secrets.token_hex(6)
        self.sessions[ref] = s
        self.access[acc] = s
        return {"token_type": "Bearer", "access_token": acc, "refresh_token": ref, "expires_in": 3600,
                "device_id": s["device_id"], "scope": s["scope"]}


@pytest.fixture
def mk(cfg):
    st = State(cfg)
    cloud = FakeCloud()
    st.market.http = cloud
    st.market._start_poll = lambda: None                    # 测试里手动 poll_once，不起后台线程
    c = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=("127.0.0.1", 50001))
    c.headers.update({"X-Atlas-Token": re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)})
    yield st, c, cloud
    st.market.stop()


def connect(st, c, cloud):
    assert c.put("/api/v1/market/settings", json={"url": URL + "/"}).status_code == 200
    p = c.post("/api/v1/market/connect").json()
    cloud.approve(p["user_code"])
    assert st.market.poll_once() == "connected"
    return p


def test_pair_and_account(mk):
    st, c, cloud = mk
    s = c.get("/api/v1/market/account").json()
    assert s["state"] == "unset" and s["device_name"]
    assert c.post("/api/v1/market/connect").json()["error"]["code"] == "market_unset"
    assert c.put("/api/v1/market/settings", json={"url": "ftp://x"}).status_code == 400
    s = c.put("/api/v1/market/settings", json={"url": URL + "/", "device_name": "书房电脑"}).json()
    assert s["state"] == "disconnected" and s["url"] == URL and s["device_name"] == "书房电脑"
    assert config_mod.load().market.url == URL                       # 写进 config.toml
    p = c.post("/api/v1/market/connect").json()
    assert p["state"] == "pending" and p["user_code"] == "BCDF-GHJK" and p["verification"] == URL + "/#/device?code=BCDF-GHJK"
    assert 590 <= p["expires_in"] <= 600
    assert next(iter(cloud.codes.values()))["name"] == "书房电脑"
    assert st.market.poll_once() == "pending"
    cloud.approve("BCDF-GHJK")
    assert st.market.poll_once() == "connected"
    s = c.get("/api/v1/market/account").json()
    assert s["state"] == "connected" and s["device_id"] == "dev1" and s["scope"] == ["market", "remote"]
    assert s["account"]["user"]["display_name"] == "老张" and s["account"]["points"]["total"] == 120
    # 令牌只在 secrets.bin（加密），不在业务库和配置里
    t = json.loads(st.vault.get(VAULT_KEY))
    assert t["refresh"].startswith("r-") and t["url"] == URL
    assert t["refresh"].encode() not in (st.cfg.home / "secrets.bin").read_bytes()
    assert t["refresh"] not in (st.cfg.home / "config.toml").read_text(encoding="utf-8")
    with st.db.read() as q:
        for (name,) in q.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            assert t["refresh"] not in json.dumps([list(r) for r in q.execute(f'SELECT * FROM "{name}"')], default=str)
    # 连着的时候不能改地址，也不能再连一次
    assert c.put("/api/v1/market/settings", json={"url": "https://other.example.test"}).json()["error"]["code"] == "connected"
    assert c.post("/api/v1/market/connect").json()["error"]["code"] == "connected"


def test_refresh_rotation(mk):
    st, c, cloud = mk
    connect(st, c, cloud)
    t1 = json.loads(st.vault.get(VAULT_KEY))
    t1["access_exp"] = 0                                       # 访问令牌到期
    st.vault.put(VAULT_KEY, json.dumps(t1))
    assert st.market.account(force=True)["user"]["display_name"] == "老张"
    t2 = json.loads(st.vault.get(VAULT_KEY))
    assert t2["refresh"] != t1["refresh"] and t2["access"] != t1["access"] and t2["connected_at"] == t1["connected_at"]
    assert ("POST", "/device/v1/token", "refresh_token") in cloud.calls
    # 市场那边访问令牌失效（没到本地记的时间）：换一次新的再试
    cloud.access.clear()
    assert st.market.account(force=True)["points"]["plugin_spendable"] == 100


def test_revoked_and_unreachable(mk):
    st, c, cloud = mk
    connect(st, c, cloud)
    # 连不上市场：如实报，令牌留着，还是「已连接」
    cloud.down = True
    st.market._me = None
    s = c.get("/api/v1/market/account").json()
    assert s["state"] == "connected" and s["account_error"]["code"] == "market_unreachable"
    assert st.vault.get(VAULT_KEY)
    cloud.down = False
    # 平台上吊销了：本地令牌删掉，提示重新连接
    cloud.revoke_all()
    st.market._me = None
    s = c.get("/api/v1/market/account").json()
    assert s["state"] == "disconnected" and "重新连接" in s["error"]["message"]
    assert st.vault.get(VAULT_KEY) is None


def test_deny_expire_and_cancel(mk):
    st, c, cloud = mk
    c.put("/api/v1/market/settings", json={"url": URL})
    p = c.post("/api/v1/market/connect").json()
    cloud.approve(p["user_code"], ok=False)
    assert st.market.poll_once() == "failed"
    s = c.get("/api/v1/market/account").json()
    assert s["state"] == "disconnected" and s["error"]["code"] == "access_denied"
    # 等待中连不上：接着等，界面上写原因
    c.post("/api/v1/market/connect")
    cloud.down = True
    assert st.market.poll_once() == "pending"
    assert "连不上市场" in c.get("/api/v1/market/account").json()["last_error"]
    cloud.down = False
    # 过期
    st.market._pending["expires_at"] = 0
    assert st.market.poll_once() == "failed"
    assert c.get("/api/v1/market/account").json()["error"]["code"] == "expired_token"
    # 不等了
    c.post("/api/v1/market/connect")
    assert c.delete("/api/v1/market/connect?pending=1").json()["state"] == "disconnected"
    # 连不上时点「连接」：如实报错
    cloud.down = True
    r = c.post("/api/v1/market/connect")
    assert r.status_code == 502 and r.json()["error"]["code"] == "market_unreachable"


def test_disconnect(mk):
    st, c, cloud = mk
    connect(st, c, cloud)
    assert c.delete("/api/v1/market/connect").json() == {"ok": True, "cloud_revoked": True}
    assert cloud.sessions == {} and st.vault.get(VAULT_KEY) is None
    assert c.get("/api/v1/market/account").json()["state"] == "disconnected"
    # 市场连不上也删本地，告诉用户平台那边没吊销成
    connect(st, c, cloud)
    cloud.down = True
    assert c.delete("/api/v1/market/connect").json() == {"ok": True, "cloud_revoked": False}
    assert st.vault.get(VAULT_KEY) is None
    assert c.delete("/api/v1/market/connect").json() == {"ok": True, "cloud_revoked": None}


def test_local_only(mk):
    st, c, cloud = mk
    st.guard.check = lambda token, ip: "device:1"           # 当成已配对的局域网设备
    st.lan_now = True
    lan = TestClient(create_app(st), base_url="http://192.0.2.10:17800", client=("192.0.2.20", 50002))
    lan.headers.update({"X-Atlas-Token": "paired-device"})
    assert lan.get("/api/v1/market/account").status_code == 200
    for method, path in (("put", "/api/v1/market/settings"), ("post", "/api/v1/market/connect"), ("delete", "/api/v1/market/connect")):
        kw = {"json": {"url": URL}} if method == "put" else {}
        r = getattr(lan, method)(path, **kw)
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only", (method, path)
