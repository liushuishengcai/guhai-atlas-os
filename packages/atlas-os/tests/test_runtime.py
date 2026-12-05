"""插件运行时（O2 第 2 批后半）：插件代码在插件子进程里跑——图层（facts）、列、卡片、数据函数、选股器；审计钩子（D19）。
示例插件在 tests/samples/runner，用测试里临时生成的 Ed25519 密钥签名安装（同 test_plugins）。"""
import base64
import re
import shutil
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from atlas_os.plugins import package as pk
from atlas_os.plugins import sandbox


def _creation():
    """借用 test_creation 的建库和客户端（测试目录不是包，按文件加载）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_creation_helpers", Path(__file__).parent / "test_creation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_c = _creation()
api, built = _c.api, _c.built

SAMPLE = Path(__file__).parent / "samples" / "runner"
PID = "demo-pub/runner"
GRANT = "network:example.com,read:holdings"


def source(tmp_path, version="0.1.0") -> Path:
    root = tmp_path / "runner-src"
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(SAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    m = root / "manifest.yaml"
    m.write_text(m.read_text(encoding="utf-8").replace('version: "0.1.0"', f'version: "{version}"'), encoding="utf-8")
    return root


@pytest.fixture
def rt(cfg, tmp_path):
    st = built(cfg)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    c = api(st)
    r = c.post("/api/v1/plugins/install?grant=" + GRANT, content=pk.build(source(tmp_path), key))
    assert r.status_code == 200, r.text
    c.key = key
    yield st, c
    st.plugin_rt.close()
    st.compute.close()


def test_facts(rt):
    st, c = rt
    r = c.get(f"/api/v1/facts/{PID}/1d/sh600000")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["facts"]["symbol"] == "sh600000" and out["facts"]["period"] == "1d" and out["facts"]["n"] > 10
    assert out["billing"]["charged"] == 0 and out["version"].startswith("0.1.0")
    assert c.get(f"/api/v1/facts/{PID}/5m/sh600000").json()["error"]["code"] == "bad_period"
    assert c.get("/api/v1/facts/demo-pub/none/1d/sh600000").status_code == 404
    assert c.get(f"/api/v1/facts/{PID}/1d/sh600000").json()["facts"] == out["facts"]     # 第二次走缓存
    s = c.get("/api/v1/plugins/runtime").json()
    assert s["running"] is True


def test_columns_and_cards(rt):
    st, c = rt
    assert c.post("/api/v1/me/holdings", json={"symbol": "sh600000", "cost": 10, "shares": 100, "buy_date": "2026-11-02"}).status_code == 201
    out = c.get("/api/v1/columns/holdings").json()
    assert [x["key"] for x in out["columns"]] == [PID + "#last"]
    v = out["rows"]["sh600000"][PID + "#last"]
    assert "value" in v, v
    assert v["value"]["cost"] == 10 and v["value"]["price"] > 10 and v["value"]["name"] == "浦发银行"
    st.plugins._set_granted(PID, ["network:example.com"])                # 不同意读持仓：成本、买入日不给
    v = c.get("/api/v1/columns/holdings").json()["rows"]["sh600000"][PID + "#last"]
    assert v["value"]["cost"] is None and v["value"]["pnl"] is None
    assert c.get("/api/v1/columns/watchlist").json() == {"columns": [], "rows": {}}
    cards = c.get("/api/v1/cards/holdings").json()["cards"]
    assert [(x["plugin"], x["id"], x["data"]) for x in cards] == [(PID, "c1", "hello")]


def test_data_functions(rt):
    st, c = rt
    v = c.get(f"/api/v1/plugin-data/{PID}/hello?n=5").json()["value"]
    assert v == {"n": 5, "items": [0, 1, 2, 3, 4], "has_market": False}
    assert c.get(f"/api/v1/plugin-data/{PID}/hello").json()["value"]["n"] == 3
    assert c.get(f"/api/v1/plugin-data/{PID}/hello?n=11").json()["error"]["code"] == "bad_value"
    assert c.get(f"/api/v1/plugin-data/{PID}/nope").status_code == 404
    assert c.get(f"/api/v1/plugin-data/{PID}/mine").json()["value"] == {"count": 1, "user": 1}
    assert c.get(f"/api/v1/plugin-data/{PID}/mine").json()["value"] == {"count": 2, "user": 1}    # 用户数据不缓存
    from atlas_os.plugins import PluginStorage
    assert PluginStorage(st.db, PID).get("count") == 2
    m = c.get(f"/api/v1/plugin-data/{PID}/market").json()
    assert m["value"]["symbols"] > 0 and m["value"]["days"] > 10 and m["value"]["bars"] > 0, m
    assert m["value"]["names"] > 0


def test_plugin_screener(rt):
    st, c = rt
    idx = c.get("/api/v1/screen").json()
    assert [(x["plugin"], x["id"]) for x in idx["screeners"]] == [(PID, "up")]
    r = c.post("/api/v1/screen/runs", json={"plugin": PID, "screener": "up", "params": {"N": 2}})
    assert r.status_code == 200, r.text
    out = r.json()
    syms = [h["symbol"] for h in out["hits"]]
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", out["day"]), out["day"]
    assert "sh600000" in syms and "sz000001" not in syms                   # 浦发每天涨，平安不动
    assert c.post("/api/v1/screen/runs", json={"plugin": PID, "screener": "up", "params": {"N": 99}}).status_code == 400
    assert c.post("/api/v1/screen/runs", json={"plugin": PID, "screener": "x"}).status_code == 404


@pytest.mark.parametrize("what", ["net", "net_ip", "proc", "system", "write", "sqlite", "ctypes"])
def test_sandbox_blocks(rt, what):
    st, c = rt
    r = c.get(f"/api/v1/plugin-data/{PID}/probe?what={what}")
    assert r.status_code == 403 and r.json()["error"]["code"] == "blocked", r.text


def test_sandbox_reads_and_temp(rt, cfg):
    st, c = rt
    assert c.get(f"/api/v1/plugin-data/{PID}/probe?what=write_tmp").json()["value"] == {"ok": "write_tmp"}
    db = Path(cfg.home) / "db" / "local.sqlite3"
    r = c.get(f"/api/v1/plugin-data/{PID}/probe", params={"what": "read", "path": str(db)})
    assert r.status_code == 403 and r.json()["error"]["code"] == "blocked", r.text
    own = st.plugins.get(PID).root / "manifest.yaml"                          # 读自己目录里的文件可以
    assert c.get(f"/api/v1/plugin-data/{PID}/probe", params={"what": "read", "path": str(own)}).json()["value"] == {"ok": "read"}
    assert not (Path.cwd() / "evil.txt").exists()


def test_network_needs_consent(rt):
    st, c = rt
    assert st.plugin_rt.init()["plugins"][PID]["hosts"] == ["example.com"]
    st.plugins._set_granted(PID, ["read:holdings"])
    assert st.plugin_rt.init()["plugins"][PID]["hosts"] == []
    assert sandbox.host_allowed("a.example.com", ["*.example.com"]) and sandbox.host_allowed("example.com", ["*.example.com"])
    assert not sandbox.host_allowed("badexample.com", ["*.example.com"]) and not sandbox.host_allowed("example.org", ["example.com"])


def test_reload_on_change(rt, tmp_path):
    st, c = rt
    assert c.get(f"/api/v1/plugin-data/{PID}/hello?n=2").json()["value"]["n"] == 2
    k1 = st.plugin_rt._key
    root = source(tmp_path, "0.2.0")
    (root / "demo_runner" / "data.py").write_text(
        (root / "demo_runner" / "data.py").read_text(encoding="utf-8").replace('"n": ctx.params["n"]', '"n": ctx.params["n"] * 10'),
        encoding="utf-8")
    r = c.post("/api/v1/plugins/install?grant=" + GRANT, content=pk.build(root, c.key))
    assert r.status_code == 200, r.text
    assert c.get(f"/api/v1/plugin-data/{PID}/hello?n=2").json()["value"]["n"] == 20          # 新进程导入了新代码
    assert st.plugin_rt._key != k1
    assert c.post(f"/api/v1/me/plugins/{PID}/enabled", json={"enabled": False}).status_code == 200
    assert c.get(f"/api/v1/plugin-data/{PID}/hello").status_code == 404
    assert PID not in st.plugin_rt.init()["plugins"]


def twin(tmp_path, pid: str, pkg: str) -> Path:
    """另一个插件：复制示例，换 id；pkg 是它的 Python 包名（和示例同名就冲突）。"""
    pub, name = pid.split("/")
    root = tmp_path / f"twin-{name}"
    shutil.copytree(SAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    if pkg != "demo_runner":
        (root / "demo_runner").rename(root / pkg)
    m = root / "manifest.yaml"
    s = m.read_text(encoding="utf-8").replace("id: demo-pub/runner", f"id: {pid}").replace("demo_runner.", pkg + ".")
    m.write_text(s.replace("name: 运行示例", f"name: 示例{name}"), encoding="utf-8")
    return root


def test_module_conflicts(rt, tmp_path):
    st, c = rt
    for pid, pkg in (("demo-pub/zz-twin", "demo_runner"), ("demo-pub/csvplug", "csv"), ("demo-pub/ok", "ok_runner")):
        r = c.post("/api/v1/plugins/install?grant=" + GRANT, content=pk.build(twin(tmp_path, pid, pkg), c.key))
        assert r.status_code == 200, r.text
    assert c.get(f"/api/v1/plugin-data/{PID}/hello").status_code == 200            # 按 id 排序先到先得：runner 排在 zz-twin 前
    for _ in range(3):                                                             # 不论落到哪个子进程都一样
        r = c.get("/api/v1/plugin-data/demo-pub/zz-twin/hello")
        assert r.status_code == 409 and r.json()["error"]["code"] == "module_conflict", r.text
    r = c.get("/api/v1/plugin-data/demo-pub/csvplug/hello")                       # 和标准库重名
    assert r.status_code == 409 and r.json()["error"]["code"] == "module_conflict", r.text
    assert c.get("/api/v1/plugin-data/demo-pub/ok/hello?n=4").json()["value"]["n"] == 4
