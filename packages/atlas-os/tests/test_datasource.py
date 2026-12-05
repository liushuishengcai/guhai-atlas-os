"""插件数据源（O2 第 3 批 3b）。示例插件在 tests/samples/feeder：从设置里填的文件夹读 data.json，用临时 Ed25519 密钥签名安装。
建库起真的子进程（python -m atlas_os build），子进程自己起插件进程池调数据源。"""
import base64
import json
import shutil
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError

from atlas_os import config as config_mod
from atlas_os.plugins import package as pk
from atlas_os.sources.plugin import DailyCache, to_daily, to_quote, to_securities


def _creation():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_creation_helpers_ds", Path(__file__).parent / "test_creation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_c = _creation()
api, built = _c.api, _c.built
SAMPLE = Path(__file__).parent / "samples" / "feeder"
PID = "demo-pub/feeder"
NAME = "plugin:demo-pub/feeder#files"
URL = "/api/v1/datasources/demo-pub/feeder/files"


def bars_of(days, base, step=0.0):
    c = [round(base + i * step, 3) for i in range(len(days))]
    return {"date": list(days), "open": c, "high": [round(x * 1.02, 2) for x in c], "low": [round(x * 0.98, 2) for x in c],
            "close": c, "volume": [100000.0] * len(c), "amount": [x * 100000.0 for x in c]}


def make_data(days):
    daily = {"sh000001": bars_of(days, 3200, 1), "sz399001": bars_of(days, 11000, 2), "sh600000": bars_of(days, 20, 0.1),
             "sz000002": bars_of(days, 8), "sh510300": bars_of(days, 4.2, 0.001)}
    bad = bars_of(days, 1500)
    bad["high"][3] = 1.0                                     # 高价比低价还低：整只不用
    daily["sh600519"] = bad
    last = days[-1]
    d = f"{last // 10000}-{last // 100 % 100:02d}-{last % 100:02d}"
    times = [f"{d} {h:02d}:{m:02d}" for h, m in ((9, 35), (9, 40), (9, 45))]
    return {"daily": daily,
            "minute": {"sh600000": {"time": times, "open": [24.0, 24.1, 24.2], "high": [24.2, 24.3, 24.4],
                                    "low": [23.9, 24.0, 24.1], "close": [24.1, 24.2, 24.3], "volume": [1000.0] * 3,
                                    "amount": [24100.0, 24200.0, 24300.0]}},
            "quotes": {"sh600000": {"price": 24.5, "prev_close": 24.0, "open": 24.1, "high": 24.6, "low": 24.0, "volume": 10000,
                                    "amount": 244000.0, "time": f"{d} 15:00:03", "name": "浦发银行"},
                       "sz000002": {"price": 8, "prev_close": 8, "open": 8, "high": 8, "low": 8, "volume": 100, "amount": 800}},
            "securities": [{"symbol": "sh600000", "name": "浦发银行", "industry": "银行"}, {"symbol": "sz000002", "name": "万科A"},
                           {"symbol": "sh000001", "name": "上证指数"}, {"symbol": "sh510300", "name": "沪深300ETF", "kind": "fund"},
                           {"symbol": "sz399001", "name": "深证成指"}, {"symbol": "sh600519", "name": "贵州茅台"}]}


@pytest.fixture
def fd(cfg, tmp_path, days):
    config_mod.save(cfg)                                    # 建库子进程按配置文件找数据来源
    st = built(cfg)                                         # 先用通达信目录建一次（装插件要业务库，和平时一样）
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    c = api(st)
    # 建库子进程按内置可信公钥重新检查签名，不认测试的临时密钥：打开开发者模式，让它按「没签名」也加载
    assert c.post("/api/v1/plugins/dev", json={"on": True}).json() == {"dev_mode": True}
    root = tmp_path / "feeder-src"
    shutil.copytree(SAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    raw = pk.build(root, key)
    r = c.post("/api/v1/plugins/install", content=raw)        # 只要 read:bars：不用另外同意
    assert r.status_code == 200, r.text
    data_dir = tmp_path / "feed-data"
    data_dir.mkdir()
    (data_dir / "data.json").write_text(json.dumps(make_data(days[:-1])), encoding="utf-8")
    yield st, c, data_dir
    st.builder.stop()
    st.plugin_rt.close()
    st.compute.close()


def build(st, **kw):
    st.builder.start(**kw)
    for _ in range(1200):
        if st.build_job.get("state") in ("done", "failed"):
            break
        time.sleep(0.05)
    return st.build_job


def calls(data_dir):
    p = data_dir / "calls.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


# ---------------------------------------------------------------- 核对插件给的数据（不补零、不冒充）
def test_checks():
    good = bars_of([20261102, 20261103], 10)
    a = to_daily("sh600000", good)
    assert a["date"].tolist() == [20261102, 20261103] and a["close"].tolist() == [10.0, 10.0]
    idx = to_daily("sh000001", {**bars_of(["2026-11-02"], 3000)})
    assert idx["volume"][0] == 1000.0                        # 指数的量存「手」（同 vipdoc）
    for bad in ({**good, "date": [20261103, 20261102]}, {**good, "close": [10, None]}, {**good, "open": [10]},
                {**good, "low": [10, 20.5]}, {"error": "限流"}):
        with pytest.raises(DataError):
            to_daily("sh600000", bad)
    now = datetime(2026, 12, 3, 15, 1, tzinfo=BEIJING)
    q = to_quote("sh600000", {"price": 10, "prev_close": 9.8, "open": 9.9, "high": 10.1, "low": 9.8, "volume": 1000,
                              "amount": 10000, "time": "2026-12-03 15:00:02"}, "plugin:x/y#z", now)
    assert q.source_at == datetime(2026, 12, 3, 15, 0, 2, tzinfo=BEIJING) and q.volume == 1000
    lots = to_quote("sh600000", {"price": 10, "prev_close": 9.8, "open": 9.9, "high": 10.1, "low": 9.8, "volume": 10,
                                 "amount": 10000, "time": "2026-12-03T15:00:02+08:00"}, "s", now)
    assert lots.volume == 1000 and "volume_unit_corrected" in lots.flags   # 给成「手」的认得出来
    assert to_quote("sh600000", {"price": 10, "prev_close": 9.8, "open": 9.9, "high": 10.1, "low": 9.8, "volume": 1000,
                                 "amount": 10000}, "s", now).code == "unverified_clock"
    rows = to_securities([{"symbol": "sh600000", "name": "浦发银行"}, {"symbol": "sz000005", "name": "*ST星源"},
                          {"symbol": "bad", "name": "x"}, {"symbol": "sh000001", "name": "上证指数"}])
    assert [(r["symbol"], r["kind"], r["is_st"]) for r in rows] == [("sh600000", "stock", 0), ("sz000005", "stock", 1),
                                                                     ("sh000001", "index", 0)]


def test_cache_merge(tmp_path):
    c = DailyCache(tmp_path)
    assert c.merge("sh600000", to_daily("sh600000", bars_of([20261102, 20261103], 10))) == 2
    fixed = bars_of([20261103, 20261104], 11)                  # 数据源改了 11-03，又多了 11-04
    assert c.merge("sh600000", to_daily("sh600000", fixed)) == 1
    a = c.read("sh600000")
    assert a["date"].tolist() == [20261102, 20261103, 20261104] and a["close"].tolist() == [10, 11, 11]


# ---------------------------------------------------------------- 设置、建库、增量同步、分钟线、基金、证券表
def test_datasource_build(fd, days):
    st, c, data_dir = fd
    r = c.get("/api/v1/datasources").json()
    src = next(x for x in r["sources"] if x["name"] == NAME)
    assert src["serves"] == ["daily", "minute", "quotes", "securities"] and not src["ready"]
    assert r["current"]["source"] == "tdx"
    # 不提供日线的、没装的数据源不能选来建库
    assert c.post("/api/v1/setup/data-source", json={"source": "plugin:demo-pub/none#x"}).status_code == 404
    r = c.post("/api/v1/setup/data-source", json={"source": NAME})
    assert r.status_code == 200 and r.json()["source"] == NAME and r.json()["adjust"] == "none"
    assert config_mod.load().data.source == NAME
    # 还没填令牌：建库失败，原因写清楚
    job = build(st)
    assert job["state"] == "failed" and "Token 不对" in job["error"], job
    # 填设置：令牌进密钥文件，不进业务库
    r = c.put(URL, json={"settings": {"dir": str(data_dir), "token": "letmein"}})
    assert r.status_code == 200 and r.json()["ready"]
    assert b"letmein" not in (st.cfg.db_path).read_bytes() and st.vault.get(f"datasource:{NAME}:token") == "letmein"
    t = c.post(URL + "/test").json()                         # 提供报价的先试报价：data.json 里没有上证指数的报价
    assert not t["ok"] and t["error"]["code"] == "missing", t
    # 建库：同步全部历史 → 按缓存建面板库；坏数据那只不用
    job = build(st)
    assert job["state"] == "done", job
    sync = job["result"]["sync"]
    assert sync["symbols"] == 6 and "sh600519" in sync["errors"] and job["result"]["source"] == NAME
    assert job["result"]["events"]["gbbq"] == 0                  # 没有除权：不复权
    st.bars.reload()
    s = st.bars.status()
    assert s["ready"] and s["last_day"] == days[-2] and s["symbols"] == 2      # sh600000、sz000002（sh600519 坏数据不收）
    b = c.get("/api/v1/bars/1d/sh600000?limit=5").json()
    assert b["source"] == "datasource" and b["close"][-1] == round(20 + (len(days) - 2) * 0.1, 2)
    assert c.get("/api/v1/bars/1d/sh510300?limit=3").json()["close"][-1] == round(4.2 + (len(days) - 2) * 0.001, 3)
    names = st.portfolio.names(["sh600000", "sz000002"])
    assert names == {"sh600000": "浦发银行", "sz000002": "万科A"}
    # 自动更新的判断：最近一个已收盘的交易日（这里是 days[-1] 16:00）比 K 线库新，就该从数据源同步
    late = MarketClock(fixed=datetime(days[-1] // 10000, days[-1] // 100 % 100, days[-1] % 100, 16, 0, tzinfo=BEIJING))
    st.auto_build.clock = st.quotes.clock = late
    assert st.auto_build._why_not() == (days[-1], days[-2])
    # 数据源多了一天：自动更新（--if-newer）只要每只最后一天以后的
    (data_dir / "calls.jsonl").unlink()
    (data_dir / "data.json").write_text(json.dumps(make_data(days)), encoding="utf-8")
    job = build(st, trigger="auto", if_newer=True)
    assert job["state"] == "done" and not job.get("skipped"), job
    reqs = [x for x in calls(data_dir) if x["what"] == "daily"]
    assert reqs and all(x["start"] == days[-2] for x in reqs if "sh600519" not in x["symbols"])
    st.bars.reload()
    assert st.bars.status()["last_day"] == days[-1]
    assert "已经是最新" in st.auto_build._why_not()
    # 再来一次：数据源没有新的一天，不建
    job = build(st, trigger="auto", if_newer=True)
    assert job["state"] == "done" and job["skipped"], job
    # 分钟线：向数据源要，落缓存；60 秒内同一只不重复要
    (data_dir / "calls.jsonl").unlink()
    m = c.get("/api/v1/bars/5m/sh600000?adjust=none").json()
    assert m["source"] == "datasource" and m["close"] == [24.1, 24.2, 24.3]
    assert c.get("/api/v1/bars/30m/sh600000?adjust=none").json()["close"] == [24.3]
    assert [x["what"] for x in calls(data_dir)] == ["minute"]
    # 换回通达信
    assert c.post("/api/v1/setup/data-source", json={"source": "tdx"}).json()["source"] == "tdx"
    assert st.bars.source_dir is None


def test_datasource_quotes(fd, days):
    st, c, data_dir = fd
    c.put(URL, json={"settings": {"dir": str(data_dir), "token": "letmein"}})
    srcs = c.get("/api/v1/quotes/sources").json()["sources"]
    assert any(x["name"] == NAME and x["plugin"] and not x["on"] for x in srcs)
    assert c.post("/api/v1/setup/quotes", json={"sources": ["plugin:bad"]}).status_code == 400
    r = c.post("/api/v1/setup/quotes", json={"sources": [NAME, "tencent"]})
    assert r.status_code == 200 and [x["name"] for x in r.json()["sources"] if x["on"]] == [NAME, "tencent"]
    # 盘中：来源时钟 10:00:00 的报价在 10:00:10 合格；sz000002 没有来源时钟，不用（盘中如实报错，不拿收盘价顶替）
    last = days[-2]
    d = f"{last // 10000}-{last // 100 % 100:02d}-{last % 100:02d}"
    st.quotes.clock = MarketClock(fixed=datetime(last // 10000, last // 100 % 100, last % 100, 10, 0, 10, tzinfo=BEIJING))
    st.cfg.quotes.sources = [NAME]                            # 不连外网：只留插件来源
    st.quotes.configure()
    data = make_data(days[:-1])
    data["quotes"]["sh600000"]["time"] = f"{d} 10:00:00"
    (data_dir / "data.json").write_text(json.dumps(data), encoding="utf-8")
    out = st.quotes.evaluate(["sh600000", "sz000002"])
    q = out["sh600000"]
    assert q["source"] == NAME and q["price"] == 24.5 and q["phase"] == "live", q
    e = out["sz000002"]["error"]
    assert e["code"] == "source_failed" and [a["code"] for a in e["evidence"]["attempts"]] == ["unverified_clock"], e
    from urllib.parse import quote
    h = c.get("/api/v1/quotes/health/" + quote(NAME, safe="")).json()      # 来源名里有 / 和 #
    assert h["ok"] is False and h["error"] == "missing", h                 # data.json 里没有上证指数的报价
    # 卸载（连数据）：密钥、缓存一起删；行情路由里自动拿掉
    assert c.delete(f"/api/v1/me/plugins/{PID}?purge=1").status_code == 200
    assert st.vault.names(f"datasource:{NAME}") == [] and not (st.cfg.home / "sources" / "demo-pub" / "feeder").exists()
    assert NAME not in [x["name"] for x in st.quotes.sources()]
    st.quotes.evaluate(["sh600000"])
    assert st.quotes.router is None or NAME not in st.quotes.router.components


def test_datasource_local_only(fd):
    """改数据源设置、试连、换建库的数据来源只能在电脑上做；局域网设备（已配对）能看列表。"""
    st, c, data_dir = fd
    from starlette.testclient import TestClient
    from atlas_os.gateway import create_app
    st.guard.check = lambda token, ip: "device:1"           # 当成已配对的局域网设备
    lan = TestClient(create_app(st), base_url="http://192.0.2.10:17800", client=("192.0.2.20", 50002))
    lan.headers.update({"X-Atlas-Token": "paired-device"})
    st.lan_now = True
    assert lan.get("/api/v1/datasources").status_code == 200
    for method, path in (("put", URL), ("post", URL + "/test"), ("post", "/api/v1/setup/data-source")):
        r = getattr(lan, method)(path, json={"source": "tdx", "settings": {}})
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only", (path, r.text)
