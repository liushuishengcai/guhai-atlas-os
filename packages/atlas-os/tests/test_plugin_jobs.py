"""消息中心、插件定时任务、推送渠道（O2 第 3 批前段）。示例插件在 tests/samples/jobber，用临时 Ed25519 密钥签名安装。
定时任务每一轮起一个真的子进程（python -m atlas_os.plugins.jobrun）。"""
import base64
import json
import os
import shutil
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from atlas_core.clock import BEIJING

from atlas_os import config as config_mod
from atlas_os.notify import RISK_LINE, Notices, NotifyError
from atlas_os.plugins import package as pk
from atlas_os.plugins import products as prod


def _creation():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_creation_helpers_jobs", Path(__file__).parent / "test_creation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_c = _creation()
api, built = _c.api, _c.built
SAMPLE = Path(__file__).parent / "samples" / "jobber"
PID = "demo-pub/jobber"


@pytest.fixture
def jb(cfg, tmp_path, days):
    config_mod.save(cfg)                                    # 任务子进程按配置文件找通达信目录
    st = built(cfg)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    st.plugins.keys = {pk.key_id(pub): base64.b64encode(pub).decode()}
    c = api(st)
    # 任务子进程按内置可信公钥重新检查签名，不认测试的临时密钥：打开开发者模式，让它按「没签名」也加载
    assert c.post("/api/v1/plugins/dev", json={"on": True}).json() == {"dev_mode": True}
    root = tmp_path / "jobber-src"
    shutil.copytree(SAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    raw = pk.build(root, key)
    r = c.post("/api/v1/plugins/install", content=raw)
    assert r.status_code == 409 and r.json()["error"]["code"] == "grant_required"
    need = sorted(p["key"] for x in r.json()["error"]["need"] for p in x["perms"])
    r = c.post("/api/v1/plugins/install?grant=" + ",".join(need), content=raw)
    assert r.status_code == 200, r.text
    c.need = need
    yield st, c
    st.jobs.stop()
    st.push.stop()
    st.plugin_rt.close()
    st.compute.close()


def wait_run(c, rid, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        r = c.get(f"/api/v1/plugin-run/{rid}").json()
        if r["state"] in ("done", "failed"):
            return r
        time.sleep(0.3)
    raise AssertionError("任务没跑完")


# ---------------------------------------------------------------- 消息中心
def test_notices(st_only):
    st, c = st_only
    n = st.notices
    a = n.send("demo-pub/x", "卖点提醒", ["第一行", "第二行"], tag="卖点", symbol="sh600000", url="/#/holdings", dedup="k1",
               kind="signal")
    assert a and n.send("demo-pub/x", "又一次", dedup="k1") is None            # 同一去重键只发一次
    b = n.send("local", "本机消息", "一行")
    with pytest.raises(NotifyError):
        n.send("local", "x", url="https://example.com")
    with pytest.raises(NotifyError):
        n.send("local", "x", tag="太长的类别")
    out = c.get("/api/v1/me/notifications").json()
    assert out["unread"] == 2 and [x["id"] for x in out["items"]] == [b, a]
    sig = out["items"][1]
    assert sig["risk"] == RISK_LINE and sig["lines"] == ["第一行", "第二行"] and sig["tag"] == "卖点" and "dedup" not in sig
    assert c.get("/api/v1/me/notifications?limit=1").json()["more"] is True
    assert c.post("/api/v1/me/notifications/read", json={"ids": [a]}).json() == {"marked": 1, "unread": 1}
    assert c.post("/api/v1/me/notifications/read", json={}).json() == {"marked": 1, "unread": 0}
    assert c.get("/api/v1/me/notifications/unread").json() == {"unread": 0}
    assert c.post("/api/v1/me/notifications/read", json={"ids": ["x"]}).status_code == 400


@pytest.fixture
def st_only(cfg):
    from atlas_os.gateway import State
    s = State(cfg)
    yield s, api(s)
    s.plugin_rt.close()
    s.compute.close()


def test_notice_daily_limit(st_only, monkeypatch):
    import atlas_os.notify as nm
    monkeypatch.setattr(nm, "MAX_PER_DAY", 3)
    n = st_only[0].notices
    assert all(n.send("p/q", f"第{i}条") for i in range(3))
    assert n.send("p/q", "第4条") is None and n.send("p/r", "别的来源") is not None


# ---------------------------------------------------------------- 排时间
def test_plan_and_user_job_switch(jb):
    st, c = jb
    names = [j.name for j in st.jobs.plan()]
    assert names == [f"plugin:{PID}#build"]                                  # 用户定时任务默认不自动运行
    assert c.put(f"/api/v1/me/plugins/{PID}/options", json={"key": "auto@watch", "value": True}).status_code == 200
    assert c.put(f"/api/v1/me/plugins/{PID}/options", json={"key": "time@watch", "value": "15:30"}).status_code == 200
    jobs = {j.name: j for j in st.jobs.plan()}
    assert set(jobs) == {f"plugin:{PID}#build", f"plugin:{PID}#watch@15:30"}
    assert jobs[f"plugin:{PID}#build"].after == "daily_data" and jobs[f"plugin:{PID}#watch@15:30"].window_minutes == 5
    ov = c.get(f"/api/v1/me/plugins/{PID}/jobs").json()["jobs"]
    w = next(j for j in ov if j["id"] == "watch")
    assert w["auto"] is True and w["planned"] is True and w["on_demand"] is True and "15:30" in w["schedule"]


def test_scheduled_build_after_daily_data(jb, days):
    st, c = jb
    last = days[-1]
    d = date(last // 10000, last // 100 % 100, last % 100)
    before = datetime(d.year, d.month, d.day, 16, 30, tzinfo=BEIJING)
    assert st.jobs.tick(before) == []                                         # 还没到点
    at = datetime(d.year, d.month, d.day, 16, 45, tzinfo=BEIJING)
    assert st.jobs.tick(at) == [f"plugin:{PID}#build"]                       # K 线库到了这一天：daily_data 记成功，任务跑
    end = time.time() + 90
    while st.jobs.sched.running() and time.time() < end:
        time.sleep(0.3)
    rows = st.jobs.sched.status("plugin:")
    assert [(r["job"], r["run_date"], r["status"]) for r in rows][:1] == [(f"plugin:{PID}#build", d.isoformat(), "done")], rows[0]["message"]
    cur = prod.current(st.cfg.home, PID)
    assert cur is not None and json.loads((cur[0] / "summary.json").read_text())["runs"] == 1
    v = c.get(f"/api/v1/plugin-data/{PID}/product").json()["value"]
    assert v["run_date"] == d.isoformat() and v["symbols"] > 0
    assert st.jobs.tick(at) == []                                             # 这一天已经成功：不再跑
    run = c.get(f"/api/v1/me/plugins/{PID}/jobs").json()["jobs"][0]["runs"][0]
    assert run["trigger"] == "scheduled" and run["ok"] is True and run["result"]["runs"] == 1


def test_manual_run_notify_storage_limits(jb):
    st, c = jb
    assert c.post("/api/v1/me/holdings", json={"symbol": "sh600000", "cost": 10, "shares": 100}).status_code == 201
    assert c.get(f"/api/v1/plugin-runs/{PID}/watch/last").json() == {"run": None}
    r = c.post(f"/api/v1/plugin-runs/{PID}/watch", json={"params": {"note": "a"}})
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["state"] == "queued" and first["count_today"] == 1 and first["per_day"] == 3
    busy = c.post(f"/api/v1/plugin-runs/{PID}/watch", json={"params": {"note": "b"}})
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "busy"
    out = wait_run(c, first["id"])
    assert out["ok"] is True, out
    assert out["result"] == {"users": 1, "sent": 1, "trigger": "manual"}
    m = c.get("/api/v1/me/notifications").json()["items"][0]
    assert m["title"].startswith("浦发银行 收盘") and m["risk"] == RISK_LINE and m["symbol"] == "sh600000" and m["tag"] == "提醒"
    assert c.get(f"/api/v1/plugin-runs/{PID}/watch/last").json()["run"]["id"] == first["id"]
    from atlas_os.plugins import PluginStorage
    assert PluginStorage(st.db, PID).get("runs") == 1
    for note in ("b", "c"):
        rid = c.post(f"/api/v1/plugin-runs/{PID}/watch", json={"params": {"note": note}}).json()["id"]
        o2 = wait_run(c, rid)
        assert o2["ok"] is True, o2["error"]
    r = c.post(f"/api/v1/plugin-runs/{PID}/watch", json={"params": {"note": "d"}})
    assert r.status_code == 429 and r.json()["error"]["code"] == "limit"
    assert c.post(f"/api/v1/plugin-runs/{PID}/build", json={}).status_code == 404          # 不能自己运行的任务
    assert c.post(f"/api/v1/plugin-runs/{PID}/watch", json={"params": {"note": 5}}).status_code in (400, 429)


def test_manual_run_needs_grants(jb):
    st, c = jb
    st.plugins._set_granted(PID, [g for g in c.need if g != "read:holdings"])
    r = c.post(f"/api/v1/plugin-runs/{PID}/watch", json={})
    assert r.status_code == 403 and r.json()["error"]["code"] == "grant_required"


def test_scheduled_user_job_needs_auto(jb, days):
    """定时的一轮：没打开自动运行时 audience 为空（插件拿不到持仓、发不了消息）。"""
    st, c = jb
    c.post("/api/v1/me/holdings", json={"symbol": "sh600000", "cost": 10, "shares": 100})
    rid = st.jobs._new_run(PID, "watch", "scheduled", "2026-11-02", None, {})
    code, _ = st.jobs._exec(rid, PID, 90)
    assert code == 0
    assert c.get(f"/api/v1/plugin-run/{rid}").json()["result"]["users"] == 0
    assert c.get("/api/v1/me/notifications/unread").json() == {"unread": 0}


# ---------------------------------------------------------------- 推送渠道
def test_notifier_channel_and_push(jb):
    st, c = jb
    name = f"atlas-push-{os.getpid()}-{time.time_ns()}.jsonl"
    out = Path(tempfile.gettempdir()) / name
    ch = f"/api/v1/notifiers/{PID}/file"
    lst = c.get("/api/v1/notifiers").json()["channels"]
    assert [(x["channel"], x["ready"], x["enabled"]) for x in lst] == [(PID + "#file", False, False)]
    r = c.put(ch, json={"enabled": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_ready"
    r = c.put(ch, json={"enabled": True, "settings": {"name": name, "token": "s3cret"}})
    assert r.status_code == 200, r.text
    item = r.json()
    tok = next(f for f in item["fields"] if f["key"] == "token")
    assert item["enabled"] and item["ready"] and tok["has_value"] is True and "value" not in tok
    assert b"s3cret" not in (Path(st.cfg.home) / "secrets.bin").read_bytes()
    assert c.put(ch, json={"settings": {"token": ""}}).json()["ready"] is True              # 空串＝密钥不改
    try:
        assert c.post(ch + "/test").json() == {"ok": True}
        assert json.loads(out.read_text(encoding="utf-8").splitlines()[-1])["title"] == "股海星图测试消息"
        # 新消息自动推出去
        nid = st.notices.send(PID, "卖点：浦发银行", ["跌破 10 日线"], kind="signal", tag="卖点")
        assert st.push.tick() == 1
        msg = json.loads(out.read_text(encoding="utf-8").splitlines()[-1])
        assert msg["title"] == "卖点：浦发银行" and RISK_LINE in msg["body"] and msg["source_name"] == "任务示例"
        with st.db.read() as q:
            row = q.execute("SELECT push_state, push_info FROM notifications WHERE id=?", (nid,)).fetchone()
        assert row["push_state"] == "sent" and json.loads(row["push_info"]) == {PID + "#file": "ok"}
        # 只推信号类：普通消息不推
        c.put(ch, json={"scope": "signal"})
        n2 = st.notices.send("local", "普通消息")
        st.push.tick()
        with st.db.read() as q:
            assert q.execute("SELECT push_state FROM notifications WHERE id=?", (n2,)).fetchone()[0] == "none"
        # 密钥不对：记失败，写明原因
        c.put(ch, json={"settings": {"token": "bad"}})
        n3 = st.notices.send(PID, "又一个卖点", kind="signal")
        st.push.tick()
        with st.db.read() as q:
            row = q.execute("SELECT push_state, push_info FROM notifications WHERE id=?", (n3,)).fetchone()
        assert row["push_state"] == "failed" and "密钥不对" in json.loads(row["push_info"])[PID + "#file"]
        assert c.post(ch + "/test").json()["ok"] is False
    finally:
        out.unlink(missing_ok=True)
    # 连数据一起卸载：密钥、渠道设置、数据目录都删掉
    assert st.vault.names("notifier:" + PID)
    assert c.delete(f"/api/v1/me/plugins/{PID}?purge=1").status_code == 200
    assert st.vault.names("notifier:" + PID) == [] and c.get("/api/v1/notifiers").json() == {"channels": []}
    assert not prod.data_dir(st.cfg.home, PID).exists()


def test_notifier_save_is_local_only(jb):
    st, c = jb
    from starlette.testclient import TestClient
    from atlas_os.gateway import create_app
    lan = TestClient(create_app(st), base_url="http://192.0.2.10:17800", client=("192.0.2.20", 50002))
    r = lan.put(f"/api/v1/notifiers/{PID}/file", json={"enabled": False})
    assert r.status_code in (401, 403)
