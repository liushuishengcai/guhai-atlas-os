"""本机备份与导出 / 导入（方案 4.2；O1 第 6 项）。

备份的是用户自己的数据：业务库 local.sqlite3（持仓、台账、观察池、股票池、笔记、图表设置、已配对设备、我的公式、策略、回测和选股记录、
插件安装记录、设置和私有存储、站内消息、推送渠道的设置）和 config.toml。插件文件（数据目录 plugins/）不在备份里：恢复后在
「我的插件」重新装一遍插件包。推送渠道的密钥（secrets.bin，用 Windows 当前用户加密）不备份：换电脑后重新填。
K 线库不备份：它随时能从通达信重建。

- 备份文件：zip，里面 local.sqlite3（SQLite 在线备份接口拿的一致快照，服务照常运行）、config.toml、manifest.json
  （开源版版本、表结构版本、各表行数、北京时间）；
- 自动备份：每天一份，放数据目录的 backups/，保留最近 KEEP 份；升级表结构前也备一份（db.py）；
- 恢复：只恢复业务库（通达信目录、端口这类本机配置不覆盖，换电脑时路径可能不同）。恢复前先把当前数据备一份；
  备份文件要通过检查才用：zip 完整、有 manifest、SQLite 完整性检查通过、表结构版本不比这一版新（新版本的备份
  老版本读不了，如实拒绝）；旧版本的备份恢复后按顺序升级表结构。
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from atlas_core.clock import MarketClock

from . import __version__
from .db import MIGRATIONS, WRITE_LOCK, Database, connect
from .errors import ApiError

KEEP = 14
NAME = re.compile(r"^atlas-os-backup-(\d{8}-\d{6})(-[a-z0-9-]+)?\.zip$")
MAX_IMPORT = 200 << 20
USER_TABLES = ("holdings", "holding_log", "watchlist", "stock_notes", "pools", "pool_members", "timing_notes",
               "portfolio_meta", "settings", "paired_devices", "user_formulas", "user_strategies", "backtest_runs",
               "screen_runs", "plugin_installs", "plugin_options", "plugin_storage", "notifications",
               "notifier_channels")


def _counts(c: sqlite3.Connection) -> dict:
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in USER_TABLES if t in have}


class Backups:
    def __init__(self, db: Database, home: Path, clock: MarketClock):
        self.db, self.home, self.clock = db, Path(home), clock
        self.dir = self.home / "backups"

    # ------------------------------------------------------------------ 做备份
    def _snapshot(self, dst: Path) -> None:
        """SQLite 在线备份：服务照常读写，拿到的是某一刻完整一致的库。"""
        src = connect(self.db.path)
        out = sqlite3.connect(dst)
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()

    def make(self, tag: str = "") -> dict:
        """做一份备份，返回 {name, size, at, ...}。tag：auto / manual / before-restore 等，写进文件名。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        now = self.clock.now()
        base = f"atlas-os-backup-{now:%Y%m%d-%H%M%S}{'-' + tag if tag else ''}"
        name, n = base + ".zip", 1
        while (self.dir / name).exists():            # 同一秒里备了两次：不覆盖，加序号
            n += 1
            name = f"{base}{'-' if tag else '-x'}{n}.zip"
        with tempfile.TemporaryDirectory(dir=self.dir) as td:
            snap = Path(td) / "local.sqlite3"
            self._snapshot(snap)
            c = sqlite3.connect(snap)
            try:
                ver = c.execute("PRAGMA user_version").fetchone()[0]
                counts = _counts(c)
            finally:
                c.close()
            manifest = {"app": "guhai-atlas-os", "version": __version__, "schema": ver,
                        "at": now.isoformat(timespec="seconds"), "tag": tag, "counts": counts}
            tmp = self.dir / (name + ".tmp")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(snap, "local.sqlite3")
                cfg = self.home / "config.toml"
                if cfg.exists():
                    z.write(cfg, "config.toml")
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
            final = self.dir / name
            tmp.replace(final)
        return {"name": name, "size": final.stat().st_size, **manifest}

    def list(self) -> list[dict]:
        if not self.dir.exists():
            return []
        out = []
        for p in sorted(self.dir.glob("atlas-os-backup-*.zip"), reverse=True):
            m = NAME.match(p.name)
            if m:
                out.append({"name": p.name, "size": p.stat().st_size, "at": m.group(1),
                            "tag": (m.group(2) or "").lstrip("-")})
        return out

    def prune(self, keep: int = KEEP) -> int:
        """自动备份只留最近 keep 份；手动备份、恢复前的备份不删。"""
        autos = [b for b in self.list() if b["tag"] == "auto"]
        n = 0
        for b in autos[keep:]:
            (self.dir / b["name"]).unlink(missing_ok=True)
            n += 1
        return n

    def daily(self) -> dict | None:
        """今天（北京时间）还没有自动备份就做一份。"""
        today = f"{self.clock.now():%Y%m%d}"
        if any(b["tag"] == "auto" and b["at"].startswith(today) for b in self.list()):
            return None
        out = self.make("auto")
        self.prune()
        return out

    def path_of(self, name: str) -> Path:
        if not NAME.match(name or ""):
            raise ApiError("bad_name", "备份文件名不对", 400)
        p = self.dir / name
        if not p.exists():
            raise ApiError("not_found", "没有这份备份", 404)
        return p

    # ------------------------------------------------------------------ 恢复
    @staticmethod
    def inspect(data: bytes) -> tuple[dict, bytes]:
        """检查备份文件，返回 (manifest, 库文件内容)。不合格的抛 ApiError，原因写清楚。"""
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            names = set(z.namelist())
            if not {"manifest.json", "local.sqlite3"} <= names:
                raise ApiError("bad_backup", "这不是股海星图开源版的备份文件（缺 manifest.json 或 local.sqlite3）", 400)
            manifest = json.loads(z.read("manifest.json"))
            db = z.read("local.sqlite3")
        except (zipfile.BadZipFile, ValueError, KeyError) as e:
            raise ApiError("bad_backup", f"备份文件坏了或不完整（{type(e).__name__}）", 400) from None
        if manifest.get("app") != "guhai-atlas-os":
            raise ApiError("bad_backup", "这不是股海星图开源版的备份文件", 400)
        if int(manifest.get("schema") or 0) > len(MIGRATIONS):
            raise ApiError("too_new", f"这份备份来自更新的版本（{manifest.get('version')}），请先把股海星图开源版升级到同一版本或更新", 409)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "check.sqlite3"
            f.write_bytes(db)
            c = sqlite3.connect(f)
            try:
                ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                ver = c.execute("PRAGMA user_version").fetchone()[0]
            except sqlite3.DatabaseError as e:
                raise ApiError("bad_backup", f"备份里的数据库打不开（{e}）", 400) from None
            finally:
                c.close()
        if ok != "ok":
            raise ApiError("bad_backup", f"备份里的数据库没通过完整性检查：{ok}", 400)
        if ver != int(manifest.get("schema") or -1):
            raise ApiError("bad_backup", "备份说明和里面的数据库版本对不上", 400)
        return manifest, db

    def restore(self, data: bytes) -> dict:
        """用备份文件替换当前业务库。先备份当前数据；用 SQLite 备份接口整库写入（服务不用停）；再升级表结构。"""
        if len(data) > MAX_IMPORT:
            raise ApiError("too_large", "备份文件太大", 413)
        manifest, db = self.inspect(data)
        before = self.make("before-restore")
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "restore.sqlite3"
            f.write_bytes(db)
            src = sqlite3.connect(f)
            with WRITE_LOCK:
                dst = connect(self.db.path)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
        self.db.migrate()
        with self.db.read() as c:
            counts = _counts(c)
        return {"restored": manifest, "counts": counts, "before": before["name"]}
