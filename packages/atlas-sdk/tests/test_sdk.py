"""atlas-sdk（O2 第 3 批 3c）：静态检查、命令行 new / check / test / pack、模板、测试工具；正式示例插件各自的测试。"""
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from atlas_sdk import cli, review
from atlas_sdk.scaffold import KINDS, create, package_name
from atlas_sdk.testing import MemoryStorage, Plugin, SampleMarket, sample_bars

EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "plugins"
MANIFEST = """id: me/tst
name: 测试
version: "0.1.0"
publisher: me
description: 测试插件。
risk_level: tool
runtime: local
permissions: [{perms}]
provides:
  data:
    - {{id: info, entry: "me_t.data:run"}}
"""


def plugin(tmp_path, code: str, perms: str = "", extra: dict | None = None) -> Path:
    root = tmp_path / "p"
    (root / "me_t").mkdir(parents=True)
    (root / "manifest.yaml").write_text(MANIFEST.format(perms=perms), encoding="utf-8")
    (root / "me_t" / "__init__.py").write_text("", encoding="utf-8")
    (root / "me_t" / "data.py").write_text(code, encoding="utf-8")
    for rel, text in (extra or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


# ---------------------------------------------------------------- 静态检查
def test_review_python(tmp_path):
    ok = review.check(plugin(tmp_path, "def run(ctx):\n    return {}\n"))
    assert ok["ok"] and ok["scanned"] == 2 and not ok["errors"]
    rep = review.check(plugin(tmp_path / "a", "import socket\nimport subprocess\nimport os\n\ndef run(ctx):\n    os.system('x')\n    eval('1')\n"))
    errs = " ".join(rep["errors"])
    assert not rep["ok"] and "联网模块 socket" in errs and "起进程" in errs and "os.system" in errs
    assert any("执行字符串代码" in w for w in rep["warnings"])
    # 声明了联网域名的本机插件：联网模块是提醒，不是错误
    rep = review.check(plugin(tmp_path / "b", "import urllib.request\n\ndef run(ctx):\n    return {}\n", perms='"network:example.com"'))
    assert rep["ok"] and any("联网模块 urllib.request" in w for w in rep["warnings"])
    rep = review.check(plugin(tmp_path / "c", "import ctypes\n\ndef run(ctx):\n    return {}\n"))
    assert not rep["ok"] and rep["natives"] and any("本机库" in e for e in rep["errors"])


def test_review_web_and_words(tmp_path):
    root = plugin(tmp_path, "def run(ctx):\n    return {}\n", extra={
        "web/page.js": "// fetch( 写在注释里不算\nexport function mount(el, ctx) { fetch('/x'); document.body.appendChild(el); el.style.color = '#ff0000' }\n",
        "web/layer.js": "export function draw(f, ctx) { window.alert(1); return {} }\n"})
    m = root / "manifest.yaml"
    m.write_text(m.read_text(encoding="utf-8").replace("description: 测试插件。", "description: 稳赚不赔的测试插件。")
                 + "  layer: {entry: web/layer.js}\n  engine: {entry: \"me_t.data:run\", periods: [\"1d\"]}\n", encoding="utf-8")
    rep = review.check(root)
    errs = rep["errors"]
    assert any("web/page.js:2 联网（fetch）" in e for e in errs) and not any("web/page.js:1" in e for e in errs)
    assert any("web/page.js:2" in e and "自己的容器" in e for e in errs)
    assert any(e.startswith("web/layer.js:1") and "K 线图层" in e for e in errs)
    assert any("禁用词「稳赚」" in e for e in errs)
    assert any("写死了颜色" in w for w in rep["warnings"])


def test_review_manifest(tmp_path):
    root = plugin(tmp_path, "def run(ctx):\n    return {}\n")
    m = root / "manifest.yaml"
    m.write_text(m.read_text(encoding="utf-8").replace('version: "0.1.0"', "version: 1"), encoding="utf-8")
    rep = review.check(root)
    assert not rep["ok"] and any(e.startswith("清单：version") for e in rep["errors"])
    assert review.check(tmp_path / "none")["errors"] == ["清单：没有 manifest.yaml（插件目录的根上要有清单）"]
    root2 = plugin(tmp_path / "v", "def run(ctx):\n    return {}\n")
    assert any("要高于" in e for e in review.check(root2, prev_version="0.1.0")["errors"])


# ---------------------------------------------------------------- 模板、命令行
def test_scaffold_all_kinds(tmp_path, capsys):
    assert package_name("me/my-plugin") == "me_my_plugin"
    with pytest.raises(ValueError):
        create(tmp_path / "x", "Bad Id", ["layer"])
    with pytest.raises(ValueError):
        create(tmp_path / "x", "me/x", ["nope"])
    root = tmp_path / "all"
    assert cli.main(["plugin", "new", str(root), "--id", "me/all-kinds", "--kind", ",".join(KINDS), "--title", "全部"]) == 0
    assert cli.main(["plugin", "new", str(root), "--id", "me/all-kinds"]) == 2          # 不覆盖已有的目录
    assert cli.main(["plugin", "check", str(root)]) == 0
    assert cli.main(["plugin", "test", str(root)]) == 0
    out = capsys.readouterr().out
    assert "检查通过" in out and "6 passed" in out
    assert cli.main(["plugin", "pack", str(root)]) == 0
    pkg = root / "dist" / "all-kinds-0.1.0.atlaspkg"
    assert cli.main(["plugin", "pack", str(root)]) == 0                              # 再打一次：旧包不打进新包
    with zipfile.ZipFile(pkg) as z:
        names = tarfile.open(fileobj=io.BytesIO(z.read("content.tar"))).getnames()
    assert "manifest.yaml" in names and "web/page.js" in names and not any(n.startswith("dist/") for n in names)


def test_cli_fails(tmp_path):
    root = plugin(tmp_path, "import socket\n\ndef run(ctx):\n    return {}\n")
    assert cli.main(["plugin", "check", str(root)]) == 1
    assert cli.main(["plugin", "test", str(root)]) == 1
    assert cli.main(["plugin", "pack", str(root)]) == 1 and not (root / "dist").exists()
    assert cli.main([]) == 2


# ---------------------------------------------------------------- 测试工具
def test_testing_helpers(tmp_path):
    b = sample_bars(30, seed=5)
    assert len(b) == 30 and (b.close == sample_bars(30, seed=5).close).all()      # 同样的参数同样的 K 线
    m = SampleMarket({"sh600001": b, "sh000001": sample_bars(30, "sh000001", base=3000)}, names={"sh600001": "测试"})
    assert m.symbols() == ["sh600001"] and len(m.trading_days()) == 30
    assert m.raw_daily("sh600001", m.trading_days()[-2])["c"].size == 2 and m.raw_daily("sz000009") is None
    with pytest.raises(ValueError, match="本机没有"):
        m.valuation("600001")
    s = MemoryStorage()
    s.put("a", {"x": 1})
    assert s.get("a") == {"x": 1} and s.keys()[0]["key"] == "a" and s.delete("a") and s.get("a") is None
    root = plugin(tmp_path, "def run(ctx):\n    return {'n': ctx.params, 'none': ctx.market}\n")
    assert Plugin(root).data("info") == {"n": {}, "none": None}
    bad = plugin(tmp_path / "bad", "x = 1\n")
    (bad / "manifest.yaml").write_text("id: bad\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="清单不合规"):
        Plugin(bad)


def test_datasource_checked(tmp_path):
    """Plugin.datasource 按框架的核对规则查返回值：不合格的报出来（不补零、不冒充）。"""
    root = plugin(tmp_path, "")
    (root / "manifest.yaml").write_text(MANIFEST.format(perms="").replace(
        '  data:\n    - {id: info, entry: "me_t.data:run"}\n',
        '  datasource:\n    - {id: src, title: 测试, entry: "me_t.data:run", serves: [daily, quotes]}\n'), encoding="utf-8")
    (root / "me_t" / "data.py").write_text(
        "def run(ctx):\n"
        "    w = ctx.params['what']\n"
        "    if w == 'universe':\n        return ['sh600001']\n"
        "    if w == 'daily':\n        return {'sh600001': {'date': [20250102], 'open': [10], 'high': [9], 'low': [9.5], 'close': [10], 'volume': [1], 'amount': [10]}}\n"
        "    return {'sh600001': {'price': 10, 'prev_close': 10, 'open': 10, 'high': 10, 'low': 10, 'volume': 100, 'amount': 1000}}\n",
        encoding="utf-8")
    p = Plugin(root)
    with pytest.raises(AssertionError, match="sh000001"):
        p.datasource("src", "universe")
    with pytest.raises(AssertionError, match="开高低收不合理"):
        p.datasource("src", "daily", {"symbols": ["sh600001"], "start": 0})
    with pytest.raises(AssertionError, match="来源时钟"):
        p.datasource("src", "quotes", {"symbols": ["sh600001"]})
    assert p.datasource("src", "quotes", {"symbols": ["sh600001"]}, check=False)["sh600001"]["price"] == 10


# ---------------------------------------------------------------- 正式示例插件
@pytest.mark.parametrize("name", ["range-marks", "new-high", "csv-folder", "wecom-bot"])
def test_examples(name):
    root = EXAMPLES / name
    rep = review.check(root)
    assert rep["ok"], rep["errors"]
    assert (root / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    raw = json.loads(json.dumps(review.manifest_issues(root)[0]))
    assert raw["license"] == "MIT" and raw["publisher"] == "atlas-examples" and raw["runtime"] == "local"
    code, out = cli.run_pytest(root)
    assert code == 0, out


def test_job_helper(tmp_path):
    """定时任务：用 atlas-os 的测试插件 jobber（全市场产出、给持仓发提醒、私有存储）。"""
    from atlas_sdk.testing import JobServices
    p = Plugin(Path(__file__).resolve().parents[2] / "atlas-os" / "tests" / "samples" / "jobber")
    m = SampleMarket({"sh600000": sample_bars(10, "sh600000")})
    assert p.job("build", work_dir=tmp_path / "w", out_dir=tmp_path / "o", market=m) == {"runs": 1, "symbols": 1}
    assert json.loads((tmp_path / "o" / "summary.json").read_text())["symbols"] == 1
    svc = JobServices(audience=[{"user_id": 1, "holdings": [{"symbol": "sh600000", "name": "浦发银行", "cost": 10}]}],
                      bars={"sh600000": sample_bars(10, "sh600000")})
    out = p.job("watch", work_dir=tmp_path / "w", out_dir=tmp_path / "o2", services=svc, manual=True)
    assert out == {"users": 1, "sent": 1, "trigger": "manual"}
    p.job("watch", work_dir=tmp_path / "w", out_dir=tmp_path / "o3", services=svc, manual=True)
    assert len(svc.sent) == 1 and svc.sent[0]["symbol"] == "sh600000"          # 同一个去重键只发一次
    assert svc.stores[1].get("runs") == 2


def test_publish(tmp_path, monkeypatch, capsys):
    """atlas plugin publish（O4 第 3 批）：目录先检查再打包，经本机运行的开源版上传；错误照实说。"""
    import base64
    got = []

    def fake_api(port):
        assert port == 17899

        def call(method, path, body=None, timeout=0):
            got.append((method, path, body))
            return {"error": {"code": "insufficient_scope", "message": "要重新连接"}} if len(got) > 1 else {"id": 1}
        return call
    monkeypatch.setattr(cli, "_local_api", fake_api)
    root = tmp_path / "pub"
    assert cli.main(["plugin", "new", str(root), "--id", "me/pub-demo", "--kind", "layer"]) == 0
    assert cli.main(["plugin", "publish", str(root), "--port", "17899"]) == 0
    method, path, body = got[0]
    assert (method, path, body["filename"]) == ("POST", "/api/v1/publish/plugin-packages", "pub-demo-0.1.0.atlaspkg")
    assert base64.b64decode(body["data"])[:2] == b"PK"
    pkg = tmp_path / "x.atlaspkg"
    pkg.write_bytes(b"PK\x03\x04x")
    assert cli.main(["plugin", "publish", str(pkg), "--port", "17899"]) == 1 and "要重新连接" in capsys.readouterr().out
    assert cli.main(["plugin", "publish", str(tmp_path / "nope"), "--port", "17899"]) == 2
