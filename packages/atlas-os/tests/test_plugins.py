"""插件管理器（O2 第 2 批）：插件包和签名、安装 / 升级 / 回滚 / 卸载、依赖、权限、开发者模式、设置、私有存储、网关接口。
签名用测试里临时生成的 Ed25519 密钥（内置可信公钥 O3 才有，D20）。"""
import base64
import io
import json
import re
import tarfile
import zipfile

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from starlette.testclient import TestClient

from atlas_os.db import Database
from atlas_os.errors import ApiError
from atlas_os.gateway import State, create_app
from atlas_os.plugins import PluginManager, PluginStorage
from atlas_os.plugins import package as pk
from atlas_os.plugins.manager import in_range

LAN = ("192.0.2.20", 50002)


def manifest(**kw) -> dict:
    m = {"id": "demo-pub/hello", "name": "示例页面", "version": "0.1.0", "publisher": "demo-pub", "risk_level": "tool",
         "runtime": "local", "license": "MIT", "requires": {"core": ">=0.1"},
         "permissions": ["read:bars", "storage", "read:holdings", "network:qyapi.weixin.qq.com"],
         "provides": {"page": [{"id": "main", "entry": "web/page.js", "title": "示例页面", "icon": "grid"}]},
         "navigation": {"group": "research", "order": 10},
         "settings": [{"key": "mode", "label": "算法", "choices": {"a": "甲", "b": "乙"}, "default": "a"}]}
    m.update(kw)
    return {k: v for k, v in m.items() if v is not None}                # 传 None＝不要这一项


def write_plugin(root, m=None, js="export function mount(el){el.textContent='hi'}"):
    m = m or manifest()
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.yaml").write_text(yaml.safe_dump(m, allow_unicode=True), encoding="utf-8")
    (root / "web").mkdir(exist_ok=True)
    (root / "web" / "page.js").write_text(js, encoding="utf-8")
    (root / "web" / "style.css").write_text("b{}", encoding="utf-8")
    (root / "hello.py").write_text("SECRET = 1\n", encoding="utf-8")
    return root


@pytest.fixture
def key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def keys(key):
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {pk.key_id(pub): base64.b64encode(pub).decode()}


@pytest.fixture
def pm(tmp_path, keys):
    db = Database(tmp_path / "home" / "db" / "local.sqlite3")
    return PluginManager(db, tmp_path / "home", keys=keys)


def pkg(tmp_path, key=None, sub="src", **kw):
    root = write_plugin(tmp_path / sub, manifest(**kw))
    return pk.build(root, key)


ALL = ["network:qyapi.weixin.qq.com", "read:holdings"]          # 要同意的权限（按名称排序）


# ---------------------------------------------------------------- 版本范围、包、签名
@pytest.mark.parametrize("v,spec,ok", [
    ("1.2.3", ">=1.0", True), ("0.9.0", ">=1.0", False), ("1.2.3", ">=1.0,<2", True), ("2.0.0", ">=1.0,<2", False),
    ("1.9.9", "^1.2", True), ("2.0.0", "^1.2", False), ("0.2.5", "^0.2", True), ("0.3.0", "^0.2", False),
    ("1.2.9", "~1.2", True), ("1.3.0", "~1.2", False), ("1.0.0", "1.0", True), ("1.0.1", "==1.0", False),
    ("1.0.0-beta", ">=1.0", True), ("x", ">=1", False)])
def test_in_range(v, spec, ok):
    assert in_range(v, spec) is ok


def test_package_and_signature(tmp_path, key, keys):
    raw = pkg(tmp_path, key)
    assert raw == pkg(tmp_path, key, sub="src2")           # 同样的内容 → 同样的包（签名也确定）
    p = pk.open_package(raw)
    assert p.id == "demo-pub/hello" and p.version == "0.1.0" and "web/page.js" in p.files
    assert p.check(keys) == ("signed", next(iter(keys)))
    assert p.check({})[0] == "unknown_key"                  # 公钥不在可信列表里
    assert pk.open_package(pkg(tmp_path, None, sub="s3")).check(keys) == ("unsigned", None)
    # 换了版本号、改了内容：签名都不成立
    sig = p.signature
    assert pk.check_signature(sig, p.id, "0.1.1", p.sha256, keys)[0] == "bad"
    assert pk.check_signature(sig, p.id, p.version, "0" * 64, keys)[0] == "bad"
    assert pk.check_signature({"format": 1, "key": sig["key"], "sig": "!!"}, p.id, p.version, p.sha256, keys)[0] == "bad"
    # 包本身不合规
    with pytest.raises(pk.PackageError):
        pk.open_package(b"not a zip")
    bad_tar = io.BytesIO()
    with tarfile.open(fileobj=bad_tar, mode="w") as t:
        info = tarfile.TarInfo("../evil.py")
        info.size = 1
        t.addfile(info, io.BytesIO(b"x"))
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("content.tar", bad_tar.getvalue())
    with pytest.raises(pk.PackageError, match="不合规"):
        pk.open_package(z.getvalue())


# ---------------------------------------------------------------- 安装、升级、回滚、卸载
def test_install_flow(pm, tmp_path, key):
    raw = pkg(tmp_path, key)
    with pytest.raises(ApiError) as e:
        pm.install(raw)
    assert e.value.code == "grant_required" and e.value.status == 409
    need = e.value.extra["need"][0]
    assert need["plugin"] == "demo-pub/hello" and [p["key"] for p in need["perms"]] == ALL
    assert need["perms"][0]["text"] == "连接网络：qyapi.weixin.qq.com"
    out = pm.install(raw, ALL)
    assert out == {"installed": "demo-pub/hello", "version": "0.1.0", "upgraded_from": None, "signed": True}
    d = pm.root / "demo-pub" / "hello"
    assert (d / "CURRENT").read_text() == "0.1.0" and (d / "0.1.0" / "web" / "page.js").is_file()
    assert not list((pm.root / ".staging").iterdir())
    lst = pm.list()
    p = lst["plugins"][0]
    assert p["loaded"] and p["signed"] and p["missing_grants"] == [] and p["license"] == "MIT"
    assert p["pages"] == [{"id": "main", "title": "示例页面", "nav": True, "tdx": True}] and lst["dev_mode"] is False
    assert pm.install(raw, ALL)["unchanged"]                         # 同一个包再装一次：不动
    # 同一版本号、内容不同：要改版本号
    with pytest.raises(ApiError, match="版本号改大"):
        pm.install(pk.build(write_plugin(tmp_path / "v1b", js="x"), key), ALL)
    # 升级：新版本多申请了权限要重新同意
    up = pkg(tmp_path, key, sub="v2", version="0.2.0",
             permissions=manifest()["permissions"] + ["read:watchlist"])
    with pytest.raises(ApiError) as e:
        pm.install(up)
    assert [p["key"] for p in e.value.extra["need"][0]["perms"]] == ["read:watchlist"]
    assert pm.install(up, ["read:watchlist"])["upgraded_from"] == "0.1.0"
    assert pm.get("demo-pub/hello").version == "0.2.0" and (d / "CURRENT").read_text() == "0.2.0"
    # 再升一版：只留当前和上一个版本
    pm.install(pkg(tmp_path, key, sub="v3", version="0.3.0", permissions=manifest()["permissions"] + ["read:watchlist"]))
    assert sorted(x.name for x in d.iterdir() if x.is_dir()) == ["0.2.0", "0.3.0"]
    # 回滚
    assert pm.rollback("demo-pub/hello") == {"plugin": "demo-pub/hello", "version": "0.2.0", "previous": "0.3.0"}
    assert pm.get("demo-pub/hello").version == "0.2.0"
    assert pm.rollback("demo-pub/hello")["version"] == "0.3.0"          # 回滚可以再换回来
    # 文件被改过：不加载，说明原因
    (d / "0.3.0" / "hello.py").write_text("SECRET = 2\n", encoding="utf-8")
    pm._bump()
    e2 = pm.list()["plugins"][0]
    assert not e2["loaded"] and "可能被改过" in e2["problem"] and pm.get("demo-pub/hello") is None
    # 卸载：文件删掉；数据默认保留
    PluginStorage(pm.db, "demo-pub/hello").put("k", {"a": 1})
    assert pm.uninstall("demo-pub/hello") == {"ok": True, "purged": False}
    assert not d.exists() and not d.parent.exists() and pm.list()["plugins"] == []
    assert PluginStorage(pm.db, "demo-pub/hello").get("k") == {"a": 1}
    with pytest.raises(ApiError, match="没有安装"):
        pm.uninstall("demo-pub/hello")


def test_unsigned_needs_dev_mode(pm, tmp_path, key):
    raw = pkg(tmp_path, None)
    with pytest.raises(ApiError) as e:
        pm.install(raw, ALL)
    assert e.value.code == "unsigned" and e.value.status == 403
    other = Ed25519PrivateKey.generate()                       # 别人的密钥（不在可信列表）＝没签名
    with pytest.raises(ApiError, match="公钥不在可信列表"):
        pm.install(pkg(tmp_path, other, sub="o"), ALL)
    pm.set_dev_mode(True)
    out = pm.install(raw, ALL)
    assert out["signed"] is False and pm.get("demo-pub/hello") is not None
    # 关掉开发者模式：没签名的不加载（记录还在）
    pm.set_dev_mode(False)
    e2 = pm.list()["plugins"][0]
    assert not e2["loaded"] and "开发者模式" in e2["problem"]
    # 签名对不上的包一律不装（开发者模式也不行）
    pm.set_dev_mode(True)
    raw = pkg(tmp_path, key, sub="b")
    z = zipfile.ZipFile(io.BytesIO(raw))
    sig = json.loads(z.read("signature.json"))
    sig["sig"] = base64.b64encode(b"\0" * 64).decode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content.tar", z.read("content.tar"))
        zf.writestr("signature.json", json.dumps(sig))
    with pytest.raises(ApiError) as e:
        pm.install(buf.getvalue(), ALL)
    assert e.value.code == "bad_signature"


def test_bad_manifest_and_os(pm, tmp_path, key, monkeypatch):
    with pytest.raises(ApiError) as e:
        pm.install(pkg(tmp_path, key, permissions=["network:http://x"]), ALL)
    assert e.value.code == "bad_manifest" and e.value.extra["issues"]
    from atlas_os.plugins import manager
    monkeypatch.setattr(manager, "this_os", lambda: "linux")
    with pytest.raises(ApiError, match="不支持本机的系统"):
        pm.install(pkg(tmp_path, key, sub="w", requires={"os": ["windows"]}), ALL)
    with pytest.raises(ApiError, match="插件接口版本"):
        pm.install(pkg(tmp_path, key, sub="c", requires={"core": ">=9"}), ALL)


def test_dependencies(pm, tmp_path, key):
    base = dict(permissions=["read:bars"], settings=[])
    lib = pkg(tmp_path, key, sub="lib", id="demo-pub/lib", name="底层", **base)
    app = pkg(tmp_path, key, sub="app", id="demo-pub/app", name="上层", requires={"core": ">=0.1", "plugins": {"demo-pub/lib": "^0.1"}}, **base)
    with pytest.raises(ApiError) as e:
        pm.install(app)
    assert e.value.code == "dependency_missing" and e.value.extra["missing"][0]["plugin"] == "demo-pub/lib"
    pm.install(lib)
    pm.install(app)
    with pytest.raises(ApiError) as e:
        pm.uninstall("demo-pub/lib")
    assert e.value.code == "required_by" and e.value.extra["required_by"] == ["demo-pub/app"]
    # 升级 lib 到 0.2：上层只认 ^0.1
    with pytest.raises(ApiError) as e:
        pm.install(pkg(tmp_path, key, sub="lib2", id="demo-pub/lib", name="底层", version="0.2.0", **base))
    assert e.value.code == "breaks_dependents"
    # 停用 lib：上层跟着不加载
    pm.set_enabled("demo-pub/lib", False)
    rows = {p["id"]: p for p in pm.list()["plugins"]}
    assert rows["demo-pub/lib"]["problem"] == "已停用" and "没装或没加载" in rows["demo-pub/app"]["problem"]
    pm.set_enabled("demo-pub/lib", True)
    assert pm.list()["plugins"][1]["required_by"] == ["demo-pub/app"]
    pm.uninstall("demo-pub/app")
    pm.uninstall("demo-pub/lib")


def test_dev_link_hot_reload(pm, tmp_path):
    root = write_plugin(tmp_path / "work")
    with pytest.raises(ApiError, match="开发者模式"):
        pm.link_dev(str(root), ALL)
    pm.set_dev_mode(True)
    with pytest.raises(ApiError, match="完整路径"):
        pm.link_dev("work")
    out = pm.link_dev(str(root), ALL)
    assert out["linked"] == "demo-pub/hello"
    snap = pm.snapshot()
    v1 = snap.web_version("demo-pub/hello")
    assert v1.startswith("0.1.0-dev.")
    # 改了文件：热重载（web_version 跟着变，前端重新取）
    (root / "manifest.yaml").write_text(yaml.safe_dump(manifest(name="改过的名字"), allow_unicode=True), encoding="utf-8")
    pm._checked = 0
    assert pm.get("demo-pub/hello").name == "改过的名字" and pm.snapshot().web_version("demo-pub/hello") != v1
    # 清单里加了要同意的权限：照样加载，列出没同意的；补同意
    (root / "manifest.yaml").write_text(yaml.safe_dump(manifest(permissions=manifest()["permissions"] + ["notify"]), allow_unicode=True),
                                        encoding="utf-8")
    pm._checked = 0
    assert pm.list()["plugins"][0]["missing_grants"] == ["notify"]
    pm.grant("demo-pub/hello", ["notify"])
    assert pm.list()["plugins"][0]["missing_grants"] == []
    with pytest.raises(ApiError):
        pm.grant("demo-pub/hello", ["read:pools"])               # 没申请的不能同意
    # 关联的文件夹里有包装的同名插件：要先卸载
    with pytest.raises(ApiError, match="取消关联"):
        pm.install(pk.build(root), ALL)
    # 卸载（取消关联）不删用户的文件夹
    pm.uninstall("demo-pub/hello")
    assert (root / "manifest.yaml").is_file()


def test_options_and_storage(pm, tmp_path, key):
    pm.install(pkg(tmp_path, key), ALL)
    pid = "demo-pub/hello"
    assert pm.options(pid) == {"mode": "a"}
    assert pm.set_option(pid, "mode", "b") == {"mode": "b"}
    with pytest.raises(ApiError):
        pm.set_option(pid, "mode", "z")
    s = PluginStorage(pm.db, pid)
    s.put("a.1", [1, 2])
    s.put("a.2", "中文")
    s.put("b", None)
    assert s.get("a.2") == "中文" and s.get("x", 7) == 7
    assert [k["key"] for k in s.keys("a.")] == ["a.1", "a.2"]
    assert s.usage()["keys"] == 3
    with pytest.raises(ValueError):
        s.put("bad key", 1)
    with pytest.raises(ValueError, match="单个值"):
        s.put("big", "x" * (s.MAX_VALUE + 1))
    s.QUOTA_BYTES = 30
    with pytest.raises(ValueError, match="最多存"):
        s.put("c", "y" * 40)
    assert s.delete("a.1") and not s.delete("a.1")
    assert PluginStorage(pm.db, "other/x").keys() == []                # 插件之间隔离
    pm.uninstall(pid, purge=True)
    assert s.keys() == [] and pm._rows() == {}


# ---------------------------------------------------------------- 网关
def client(state, peer=("127.0.0.1", 50001), host="127.0.0.1"):
    return TestClient(create_app(state), base_url=f"http://{host}:17800", client=peer)


def test_gateway_plugins(cfg, tmp_path, key, keys, monkeypatch):
    monkeypatch.setattr(pk, "TRUSTED_KEYS", keys)
    st = State(cfg)
    c = client(st)
    tok = re.search(r'name="atlas-local-token" content="([^"]+)"', c.get("/").text).group(1)
    c.headers.update({"X-Atlas-Token": tok})
    assert c.get("/api/v1/plugins").json()["plugins"] == []
    raw = pkg(tmp_path, key)
    r = c.post("/api/v1/plugins/install", content=raw)
    assert r.status_code == 409 and r.json()["error"]["code"] == "grant_required"
    r = c.post("/api/v1/plugins/install?grant=" + ",".join(ALL), content=raw)
    assert r.status_code == 200 and r.json()["installed"] == "demo-pub/hello"
    p = c.get("/api/v1/plugins").json()["plugins"][0]
    assert p["installed"] and p["loaded"] and p["name"] == "示例页面"
    nav = c.get("/api/v1/nav").json()
    research = next(g for g in nav["groups"] if g["key"] == "research")
    assert research["title"] == "研究中心" and research["items"][0]["key"] == "p/demo-pub/hello/main"
    assert [g["key"] for g in nav["groups"]][:2] == ["create", "research"] and nav["dev_mode"] is False
    pg = c.get("/api/v1/me/plugins/demo-pub/hello/pages/main").json()
    assert pg["entry"] == "web/page.js" and pg["version"] == "0.1.0"
    assert c.get("/api/v1/me/plugins/demo-pub/hello/pages/nope").status_code == 404
    # 前端文件：只给入口目录里的前端文件；不要令牌
    bare = client(st)
    assert bare.get("/plugins/demo-pub/hello/web/page.js").text.startswith("export function mount")
    assert bare.get("/plugins/demo-pub/hello/web/style.css").headers["content-type"].startswith("text/css")
    for bad in ("manifest.yaml", "hello.py", ".package.json", "web/../hello.py", "web/nope.js"):
        assert bare.get("/plugins/demo-pub/hello/" + bad).status_code == 404, bad
    assert bare.get("/plugins/demo-pub/nope/web/page.js").status_code == 404
    # 设置
    o = c.get("/api/v1/me/plugins/demo-pub/hello/options").json()
    assert o["options"] == {"mode": "a"} and o["settings"][0]["key"] == "mode"
    assert c.put("/api/v1/me/plugins/demo-pub/hello/options", json={"key": "mode", "value": "b"}).json()["options"] == {"mode": "b"}
    # 局域网设备：能看、能用，不能装、卸、开开发者模式
    lan = client(st, LAN, "192.0.2.5")
    did = st.guard.new_ticket()["ticket"]
    ltok = lan.post("/api/v1/pair/ticket", json={"ticket": did}).json()["token"]
    L = {"X-Atlas-Token": ltok}
    assert lan.get("/api/v1/plugins", headers=L).status_code == 200
    for method, url in [("POST", "/api/v1/plugins/install"), ("DELETE", "/api/v1/me/plugins/demo-pub/hello"),
                        ("POST", "/api/v1/plugins/dev"), ("POST", "/api/v1/plugins/dev/link"),
                        ("POST", "/api/v1/me/plugins/demo-pub/hello/rollback")]:
        assert lan.request(method, url, headers=L, json={}).status_code == 403, url
    # 开发者模式
    assert c.post("/api/v1/plugins/dev", json={"on": True}).json() == {"dev_mode": True}
    assert c.get("/api/v1/nav").json()["dev_mode"] is True
    r = c.post("/api/v1/plugins/dev/link", json={"path": str(tmp_path / "nowhere")})
    assert r.status_code == 400
    # 停用、卸载
    assert c.post("/api/v1/me/plugins/demo-pub/hello/enabled", json={"enabled": False}).json()["enabled"] is False
    assert not any(g["key"] == "research" for g in c.get("/api/v1/nav").json()["groups"])
    assert c.delete("/api/v1/me/plugins/demo-pub/hello?purge=1").json() == {"ok": True, "purged": True}
    assert c.get("/api/v1/plugins").json()["plugins"] == []
    st.compute.close()
