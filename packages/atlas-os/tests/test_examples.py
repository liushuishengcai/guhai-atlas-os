"""正式示例插件（examples/plugins，O2 第 3 批 3c）装进本机真跑一遍：图层、选股器、CSV 数据源（真的建库）、企业微信推送渠道
（只看设置，不真的发）；atlas plugin new 生成的页面在通达信模式下的标志。插件用测试里临时生成的 Ed25519 密钥签名安装。"""
import base64
import shutil
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from atlas_os import config as config_mod
from atlas_os.plugins import package as pk


def _creation():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_creation_helpers_ex", Path(__file__).parent / "test_creation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_c = _creation()
api, built = _c.api, _c.built
EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "plugins"
CSV = "plugin:atlas-examples/csv-folder#csv"


def _copy(name: str, tmp_path: Path) -> Path:
    root = tmp_path / ("src-" + name)
    shutil.copytree(EXAMPLES / name, root, ignore=shutil.ignore_patterns("__pycache__", "dist", ".pytest_cache"))
    return root


@pytest.fixture
def ex(cfg, tmp_path):
    config_mod.save(cfg)                                    # 建库子进程按配置文件找数据来源
    st = built(cfg)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    c = api(st)
    # 建库子进程按内置可信公钥重新检查签名，不认测试的临时密钥：打开开发者模式，让它按「没签名」也加载
    assert c.post("/api/v1/plugins/dev", json={"on": True}).json() == {"dev_mode": True}
    for name, grant in (("range-marks", ""), ("new-high", ""), ("csv-folder", ""), ("wecom-bot", "network:qyapi.weixin.qq.com")):
        r = c.post("/api/v1/plugins/install" + ("?grant=" + grant if grant else ""), content=pk.build(_copy(name, tmp_path), key))
        assert r.status_code == 200, (name, r.text)
    c.key = key
    yield st, c
    st.builder.stop()
    st.plugin_rt.close()
    st.compute.close()


def test_installed(ex):
    st, c = ex
    rows = {p["id"]: p for p in c.get("/api/v1/plugins").json()["plugins"]}
    assert {"atlas-examples/range-marks", "atlas-examples/new-high", "atlas-examples/csv-folder", "atlas-examples/wecom-bot"} <= set(rows)
    assert all(rows[p]["loaded"] and rows[p]["license"] == "MIT" for p in rows if p.startswith("atlas-examples/"))
    assert "K 线图的指标面板" in rows["atlas-examples/range-marks"]["places"]
    assert rows["atlas-examples/wecom-bot"]["network"] == ["qyapi.weixin.qq.com"]


def test_layer(ex, days):
    st, c = ex
    r = c.get("/api/v1/facts/atlas-examples/range-marks/1d/sh600000")
    assert r.status_code == 200, r.text
    f = r.json()["facts"]
    assert f["k"] == 5 and f["range"]["n"] == min(60, len(days))
    assert f["range"]["lo"] <= f["range"]["hi"]
    assert c.get("/api/v1/facts/atlas-examples/range-marks/5m/sh600000").json()["error"]["code"] == "bad_period"


def test_screeners(ex):
    st, c = ex
    for scr, params in (("new-high", {"N": 5}), ("volume-surge", {"N": 3, "X10": 11})):
        r = c.post("/api/v1/screen/runs", json={"plugin": "atlas-examples/new-high", "screener": scr, "params": params})
        assert r.status_code == 200, r.text
        assert isinstance(r.json()["hits"], list)
    titles = {s["title"] for s in c.get("/api/v1/screen").json()["screeners"] if s.get("plugin") == "atlas-examples/new-high"}
    assert titles == {"收盘创 N 日新高", "放量"}


def test_csv_datasource_build(ex, tmp_path, days):
    st, c = ex
    d = tmp_path / "csv-data"
    d.mkdir()
    head = "date,open,high,low,close,volume,amount\n"
    rows = lambda base: "".join(f"{x // 10000}-{x // 100 % 100:02d}-{x % 100:02d},{base},{base * 1.01:.2f},{base * 0.99:.2f},{base},100000,{base * 100000}\n"
                                for x in days)                                     # noqa: E731
    (d / "sh000001.csv").write_text(head + rows(3300), encoding="utf-8")
    (d / "sh600519.csv").write_text("﻿" + head + rows(1500), encoding="utf-8")   # Excel 存的带 BOM
    (d / "securities.csv").write_text("symbol,name,kind\nsh600519,贵州茅台,stock\nsh000001,上证指数,index\n", encoding="utf-8")
    url = "/api/v1/datasources/atlas-examples/csv-folder/csv"
    src = next(x for x in c.get("/api/v1/datasources").json()["sources"] if x["name"] == CSV)
    assert src["serves"] == ["daily", "minute", "securities"] and not src["ready"]
    assert c.put(url, json={"settings": {"dir": str(d)}}).json()["ready"]
    t = c.post(url + "/test").json()
    assert t["ok"] and "能给 2 只的日线" in t["detail"], t
    assert c.post("/api/v1/setup/data-source", json={"source": CSV}).status_code == 200
    st.builder.start()
    for _ in range(1200):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    job = st.build_job
    assert job["state"] == "done", job
    st.bars.reload()
    b = c.get("/api/v1/bars/1d/sh600519?limit=3").json()
    assert b["source"] == "datasource" and b["close"] == [1500.0] * 3
    assert st.portfolio.names(["sh600519"]) == {"sh600519": "贵州茅台"}
    assert c.post("/api/v1/setup/data-source", json={"source": "tdx"}).json()["source"] == "tdx"


def test_wecom_channel(ex):
    st, c = ex
    ch = next(x for x in c.get("/api/v1/notifiers").json()["channels"] if x["plugin"] == "atlas-examples/wecom-bot")
    assert ch["title"] == "企业微信群机器人" and not ch["ready"] and not ch["missing_network"]
    assert [f["key"] for f in ch["fields"]] == ["key"] and ch["fields"][0]["type"] == "secret"


def test_tdx_page_flag(ex, tmp_path):
    """atlas plugin new 生成的页面：通达信模式下默认能用（tdx 不写＝true）；写了 tdx: false 的给出 false。"""
    from atlas_sdk.scaffold import create
    st, c = ex
    root = tmp_path / "pg"
    create(root, "me/pg", ["page"], "示例页面")
    r = c.post("/api/v1/plugins/install", content=pk.build(root, c.key))
    assert r.status_code == 200, r.text
    row = next(p for p in c.get("/api/v1/plugins").json()["plugins"] if p["id"] == "me/pg")
    assert row["pages"] == [{"id": "main", "title": "示例页面", "nav": True, "tdx": True}]
    assert c.get("/api/v1/me/plugins/me/pg/pages/main").json()["tdx"] is True
    m = root / "manifest.yaml"
    m.write_text(m.read_text(encoding="utf-8").replace('version: "0.1.0"', 'version: "0.2.0"')
                 .replace("icon: grid}", "icon: grid, tdx: false}"), encoding="utf-8")
    assert c.post("/api/v1/plugins/install", content=pk.build(root, c.key)).status_code == 200
    assert c.get("/api/v1/me/plugins/me/pg/pages/main").json()["tdx"] is False
