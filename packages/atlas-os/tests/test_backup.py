"""本机备份、导出、导入恢复（O1 第 6 项）。"""
import io
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta

import pytest
from starlette.testclient import TestClient

from atlas_core.clock import BEIJING, MarketClock

from atlas_os import backup as backup_mod
from atlas_os import db as db_mod
from atlas_os.backup import Backups
from atlas_os.db import Database
from atlas_os.errors import ApiError
from atlas_os.gateway import State, create_app

LOCAL = ("127.0.0.1", 50001)
LAN = ("192.0.2.20", 50002)
SECS = [{"symbol": "sh600519", "code": "600519", "name": "贵州茅台", "kind": "stock"},
        {"symbol": "sz000001", "code": "000001", "name": "平安银行", "kind": "stock"}]


def clock(day=2, hh=20, mm=0, ss=0):
    return MarketClock(fixed=datetime(2026, 12, day, hh, mm, ss, tzinfo=BEIJING))


@pytest.fixture
def st(cfg):
    s = State(cfg, clock=clock())
    s.portfolio.replace_securities(SECS)
    s.portfolio.add_holding({"symbol": "600519", "cost": "1500", "shares": 100})
    return s


def holdings(st):
    return [h["symbol"] for h in st.portfolio.holdings()["holdings"]]


def test_make_list_and_contents(st, cfg):
    b = st.backups
    out = b.make("manual")
    assert out["schema"] == len(db_mod.MIGRATIONS) and out["counts"]["holdings"] == 1
    assert out["at"] == "2026-12-02T20:00:00+08:00"
    z = zipfile.ZipFile(b.dir / out["name"])
    assert {"local.sqlite3", "manifest.json"} <= set(z.namelist())
    m = json.loads(z.read("manifest.json"))
    assert m["app"] == "guhai-atlas-os" and m["tag"] == "manual"
    again = b.make("manual")                                    # 同一秒再备一次：不覆盖
    assert again["name"] != out["name"]
    assert sorted(x["tag"] for x in b.list()) == ["manual", "manual-2"]
    assert b.dir.parent == cfg.home                             # 放在数据目录下，不在项目目录


def test_daily_and_prune(st):
    b = st.backups
    assert b.daily()["tag"] == "auto"
    assert b.daily() is None                                   # 今天已经有了
    b.make("manual")
    for i in range(1, 20):
        b.clock = MarketClock(fixed=datetime(2026, 12, 2, 20, tzinfo=BEIJING) + timedelta(days=i))
        b.daily()
    autos = [x for x in b.list() if x["tag"] == "auto"]
    assert len(autos) == backup_mod.KEEP
    assert autos[0]["at"].startswith("20261221")               # 留的是最近的
    assert any(x["tag"] == "manual" for x in b.list())         # 手动备份不删


def test_restore_roundtrip(st):
    b = st.backups
    saved = b.make("manual")
    st.portfolio.add_holding({"symbol": "000001", "cost": "12", "shares": 100})
    assert holdings(st) == ["sh600519", "sz000001"]
    data = (b.dir / saved["name"]).read_bytes()
    out = b.restore(data)
    assert holdings(st) == ["sh600519"]
    assert out["counts"]["holdings"] == 1 and out["before"].endswith("-before-restore.zip")
    # 恢复前的那份里有恢复前的数据，能再恢复回来
    b.restore(b.path_of(out["before"]).read_bytes())
    assert holdings(st) == ["sh600519", "sz000001"]
    # 台账的只追加触发器还在
    with pytest.raises(sqlite3.DatabaseError):
        with st.db.write() as c:
            c.execute("DELETE FROM holding_log")


def _zip(**files) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_inspect_rejects_bad_files(st):
    b = st.backups
    good = zipfile.ZipFile(b.dir / b.make("manual")["name"])
    dbb, man = good.read("local.sqlite3"), json.loads(good.read("manifest.json"))

    def code(data):
        with pytest.raises(ApiError) as e:
            b.restore(data)
        return e.value.code

    assert code(b"not a zip") == "bad_backup"
    assert code(_zip(**{"manifest.json": json.dumps(man)})) == "bad_backup"
    assert code(_zip(**{"manifest.json": json.dumps({**man, "app": "x"}), "local.sqlite3": dbb})) == "bad_backup"
    assert code(_zip(**{"manifest.json": json.dumps({**man, "schema": 99}), "local.sqlite3": dbb})) == "too_new"
    assert code(_zip(**{"manifest.json": json.dumps({**man, "schema": 1}), "local.sqlite3": dbb})) == "bad_backup"
    assert code(_zip(**{"manifest.json": json.dumps(man), "local.sqlite3": b"x" * 4096})) == "bad_backup"
    with pytest.raises(ApiError):
        b.path_of("../config.toml")
    assert holdings(st) == ["sh600519"]                        # 都没动当前数据
    assert not any(x["tag"] == "before-restore" for x in b.list())


def test_old_backup_upgrades_on_restore(st, tmp_path):
    """第 2 版（还没有基金）的备份能恢复，恢复后升级到当前版本。"""
    old = tmp_path / "old.sqlite3"
    c = db_mod.connect(old)
    for i in range(2):
        for stmt in db_mod._split(db_mod.MIGRATIONS[i]):
            c.execute(stmt)
    c.execute("PRAGMA user_version = 2")
    c.execute("INSERT INTO securities (symbol, code, name, kind, updated_at) VALUES ('sz000001', '000001', '平安银行', 'stock', 'x')")
    c.execute("INSERT INTO holdings (symbol, cost, shares, created_at, updated_at) VALUES ('sz000001', '12', '100', 'x', 'x')")
    c.close()
    man = {"app": "guhai-atlas-os", "version": "0.0.1", "schema": 2, "at": "x", "tag": "manual", "counts": {}}
    out = st.backups.restore(_zip(**{"manifest.json": json.dumps(man), "local.sqlite3": old.read_bytes()}))
    assert out["restored"]["schema"] == 2 and holdings(st) == ["sz000001"]
    assert st.db.version() == len(db_mod.MIGRATIONS)


def test_backup_before_schema_upgrade(tmp_path):
    path = tmp_path / "db" / "local.sqlite3"
    path.parent.mkdir()
    c = db_mod.connect(path)
    for stmt in db_mod._split(db_mod.MIGRATIONS[0]):
        c.execute(stmt)
    c.execute("PRAGMA user_version = 1")
    c.close()
    d = Database(path)
    names = [x["name"] for x in Backups(d, tmp_path, MarketClock()).list()]
    assert len(names) == 1 and names[0].endswith("-before-upgrade-v1.zip")
    Database(path)                                             # 已是最新：不再备份
    assert len(Backups(d, tmp_path, MarketClock()).list()) == 1


def test_backup_api(st):
    loc = TestClient(create_app(st), base_url="http://127.0.0.1:17800", client=LOCAL)
    import re
    tok = re.search(r'name="atlas-local-token" content="([^"]+)"', loc.get("/").text).group(1)
    H = {"X-Atlas-Token": tok}
    made = loc.post("/api/v1/backup", headers=H).json()
    lst = loc.get("/api/v1/backup", headers=H).json()
    assert lst["items"][0]["name"] == made["name"] and lst["keep"] == backup_mod.KEEP
    r = loc.get(f"/api/v1/backup/file/{made['name']}", headers=H)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    data = r.content
    st.portfolio.add_holding({"symbol": "000001", "cost": "12", "shares": 100})
    # 上传导入（换电脑）
    r = loc.post("/api/v1/backup/import", headers={**H, "Content-Type": "application/zip"}, content=data)
    assert r.status_code == 200 and r.json()["counts"]["holdings"] == 1
    assert holdings(st) == ["sh600519"]
    # 从这台电脑上的某份备份恢复
    before = r.json()["before"]
    assert loc.post("/api/v1/backup/restore", headers=H, json={"name": before}).status_code == 200
    assert holdings(st) == ["sh600519", "sz000001"]
    assert loc.post("/api/v1/backup/restore", headers=H, json={"name": "x.zip"}).json()["error"]["code"] == "bad_name"
    assert loc.post("/api/v1/backup/import", headers=H, content=b"").json()["error"]["code"] == "empty"
    assert loc.post("/api/v1/backup/import", headers=H, content=b"junk").json()["error"]["code"] == "bad_backup"
    # 局域网设备（即使配对了）做不了
    st.cfg.server.lan = True
    lan = TestClient(create_app(st), base_url="http://192.0.2.5:17800", client=LAN)
    p = lan.post("/api/v1/pair/request", json={"name": "手机"}).json()
    pend = loc.get("/api/v1/pair/pending", headers=H).json()["items"]
    loc.post("/api/v1/pair/decide", headers=H, json={"id": pend[0]["id"], "approve": True})
    D = {"X-Atlas-Token": lan.get(f"/api/v1/pair/status/{p['request']}").json()["token"]}
    assert lan.get("/api/v1/backup", headers=D).status_code == 403
    assert lan.get(f"/api/v1/backup/file/{made['name']}", headers=D).status_code == 403
    assert lan.post("/api/v1/backup/import", headers=D, content=data).status_code == 403


def test_auto_backup_in_scheduler(st):
    st.auto_build.backup()
    assert st.auto_build.last_backup["name"].endswith("-auto.zip")
    st.auto_build.backup()                                     # 今天已经有了，不再备
    assert len([x for x in st.backups.list() if x["tag"] == "auto"]) == 1
