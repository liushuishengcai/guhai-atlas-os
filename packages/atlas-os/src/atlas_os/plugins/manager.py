"""插件管理器（O2 第 2 批，方案第 7 节；D18–D20）：安装、升级、回滚、卸载、开发者模式、权限、设置、私有存储。

规则同平台 atlas_platform/plugins/service.py（提交 2d95cad），改成单用户、文件在本机：
- 文件：数据目录 plugins/<发布者>/<插件名>/<版本>/（解包 + .package.json 登记内容哈希和签名），同目录的 CURRENT 写当前版本；
  只留当前版本和上一个版本（回滚用）；
- 清单按本机模式校验（validate(local=True)：认 runtime: local、数据源、推送渠道、联网权限）；
- 签名（D20）：签名不对的包一律不装；没签名的（或公钥不在内置可信列表里的）只能在开发者模式里安装和加载；
- 吊销（O3 第 2 批）：市场签名清单里吊销（平台下架）的插件，从插件包装的不加载、也不能再装（本机文件夹关联的不管）；
  清单由 atlas_os/marketplace.py 验签后存在 settings 表的 market.manifest；
- 依赖：requires.plugins 里的插件要先装上、版本符合；不会自动去下载（在市场页里自己装）。被别的插件依赖的不能卸载，
  升级、回滚后的版本要让依赖它的插件还能用；
- 权限：个人数据、发消息、联网（network:<域名>）安装时逐条同意（接口不带 grant 时返回 409 grant_required，形状同平台）；
  新版本多申请了的要重新同意；
- 开发者模式：可以装没签名的包、可以关联本机文件夹（不复制、改了就生效＝热重载）；关掉以后这些插件不加载（记录保留）；
- 远程插件（O3 第 3 批，D29、D30）：清单 runtime: remote 的是平台插件的「显示包」（只有清单和前端文件，计算在平台上，
  atlas_os/remote.py 转发）。必须是内置公钥验得过的市场签名包，开发者模式也一样；不能关联本机文件夹；
  安装时的授权说明写明计算时把哪些数据发给平台（算完即丢）；
- 加载：装了、启用、（签过名或开着开发者模式）、文件和登记的哈希一致、清单合规、系统符合、依赖都加载了，才算加载；
  不加载的在「我的插件」里写明原因。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from atlas_core.clock import MarketClock
from atlas_core.plugin.manifest import load_manifest, permission_text

from ..db import Database
from ..errors import ApiError
from . import package as pkg_mod
from .catalog import PluginInfo, _pages, local_issues
from .package import MARK, PackageError, files_of, verify_dir

DEV_KEY = "plugins.dev_mode"
MANIFEST_KEY = "market.manifest"  # 最近一次验过签的市场清单（marketplace.py 写）：吊销列表、各插件最新版本
CORE_API = "0.1"                  # 本机插件接口的版本（清单 requires.core 对照它；平台插件写的是 ">=0.1"）
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}/[a-z0-9][a-z0-9-]{1,63}$")
_VER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")


def remote_note(raw: dict) -> str:
    """远程插件安装时的说明：计算在平台上，计算时发给平台什么（同平台 device_market.remote_inputs）。"""
    perms = set(raw.get("permissions") or [])
    what = ["股票代码、周期和参数"]
    if "read:holdings" in perms:
        what.append("持仓（代码、买入日、成本、数量）和总资产、现金")
    if "read:watchlist" in perms:
        what.append("观察池（股票和你写的买卖条件）")
    if "storage" in perms:
        what.append("这个插件存在你电脑上的数据")
    return "远程插件：在股海星图平台上计算。计算时会把" + "、".join(what) + "发给平台，平台算完即丢、不保存；结果和插件数据存在你的电脑上。"


def this_os() -> str:
    return "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"


# ---------------------------------------------------------------- 版本范围
def _ver(s: str) -> tuple[int, int, int]:
    parts = [int(x) for x in str(s).strip().split("-")[0].split("+")[0].split(".")[:3]]
    return tuple(parts + [0] * (3 - len(parts)))        # type: ignore[return-value]


def in_range(version: str, spec: str) -> bool:
    """清单的版本范围：逗号分隔、全部满足；>= <= > < ==，^1.2（≥1.2.0 且 <2.0.0；0.x 时 <0.(x+1)），~1.2（≥1.2.0 且 <1.3.0），
    不写符号＝等于。版本号的预发布后缀（-beta 之类）不参与比较。"""
    try:
        v = _ver(version)
        for part in str(spec).split(","):
            m = re.match(r"^\s*(>=|<=|>|<|==|\^|~)?\s*(\d+(?:\.\d+){0,2})\s*$", part)
            if not m:
                return False
            op, b = m.group(1) or "==", _ver(m.group(2))
            if op == "^":
                hi = (b[0] + 1, 0, 0) if b[0] else (0, b[1] + 1, 0)
                ok = b <= v < hi
            elif op == "~":
                ok = b <= v < (b[0], b[1] + 1, 0)
            else:
                ok = {">=": v >= b, "<=": v <= b, ">": v > b, "<": v < b, "==": v == b}[op]
            if not ok:
                return False
        return True
    except (ValueError, KeyError):
        return False


@dataclass
class Snapshot:
    """某一时刻的插件状态：plugins＝加载了的；entries＝全部安装记录（带没加载的原因）。"""
    plugins: dict[str, PluginInfo]
    entries: list[dict]
    dev_mode: bool
    stamps: dict[str, str] = field(default_factory=dict)     # 开发者模式文件夹插件：文件状态摘要（热重载、前端缓存用）

    def web_version(self, pid: str) -> str:
        info = self.plugins[pid]
        st = self.stamps.get(pid)
        return f"{info.version}-dev.{st}" if st else info.version


def _dir_stamp(root: Path) -> str:
    try:
        items = [(f.relative_to(root).as_posix(), f.stat().st_size, f.stat().st_mtime_ns) for f in files_of(root)]
    except OSError:
        return "gone"
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()[:10]


class PluginManager:
    def __init__(self, db: Database, home: Path, clock: MarketClock | None = None, keys: dict[str, str] | None = None):
        self.db, self.clock = db, clock or MarketClock()
        self.home = Path(home)
        self.root = self.home / "plugins"
        self.keys = keys                       # None＝用内置可信公钥（package.TRUSTED_KEYS）
        self._lock = threading.RLock()
        self._gen = 0
        self._snap: Snapshot | None = None
        self._snap_key: tuple | None = None
        self._checked = 0.0

    def _keys(self) -> dict[str, str]:
        return pkg_mod.TRUSTED_KEYS if self.keys is None else self.keys

    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    # ---------------------------------------------------------------- 开发者模式
    def dev_mode(self) -> bool:
        with self.db.read() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (DEV_KEY,)).fetchone()
        return bool(r and json.loads(r["value"]))

    def set_dev_mode(self, on: bool) -> bool:
        with self.db.write() as c:
            c.execute("""INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                         ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                      (DEV_KEY, json.dumps(bool(on)), self._now()))
        self._bump()
        return bool(on)

    def revoked(self) -> dict[str, str]:
        """市场吊销的插件：{插件 id: 原因}（市场清单 revoked，验过签才存）。"""
        with self.db.read() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (MANIFEST_KEY,)).fetchone()
        try:
            doc = json.loads(r["value"]) if r else {}
            return {str(x["id"]): str(x.get("reason") or "市场已下架") for x in doc.get("revoked") or [] if isinstance(x, dict) and x.get("id")}
        except (ValueError, TypeError, AttributeError):
            return {}

    def changed(self) -> None:
        """外面改了影响加载的东西（市场清单）：下次重新读。"""
        self._bump()

    # ---------------------------------------------------------------- 安装记录
    def _rows(self) -> dict[str, dict]:
        with self.db.read() as c:
            rows = c.execute("SELECT * FROM plugin_installs ORDER BY plugin_id").fetchall()
        out = {}
        for r in rows:
            d = dict(r)
            d["granted"] = json.loads(d["granted"] or "[]")
            d["enabled"] = bool(d["enabled"])
            out[d["plugin_id"]] = d
        return out

    def _bump(self) -> None:
        with self._lock:
            self._gen += 1
            self._snap = None

    def _pkg_dir(self, pid: str, version: str) -> Path:
        pub, name = pid.split("/", 1)
        return self.root / pub / name / version

    @staticmethod
    def _mark(d: Path) -> dict:
        try:
            return json.loads((d / MARK).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # ---------------------------------------------------------------- 加载
    def snapshot(self) -> Snapshot:
        """当前状态。装、卸、开关以后重新读；开发者模式的文件夹插件每秒最多看一次文件变了没有（变了就重新读＝热重载）。"""
        with self._lock:
            snap = self._snap
            if snap is not None and snap.stamps and time.monotonic() - self._checked > 1.0:
                self._checked = time.monotonic()
                rows = {e["id"]: e for e in snap.entries}
                if any(_dir_stamp(Path(rows[pid]["dev_path"])) != st for pid, st in snap.stamps.items()):
                    snap = None
            if snap is None:
                snap = self._load()
                self._snap, self._checked = snap, time.monotonic()
            return snap

    def _load(self) -> Snapshot:
        dev = self.dev_mode()
        rows = self._rows()
        keys = self._keys()
        revoked = self.revoked()
        cand: dict[str, PluginInfo] = {}
        entries: dict[str, dict] = {}
        stamps: dict[str, str] = {}
        here = this_os()
        for pid, r in rows.items():
            signed = bool(r["signer"]) and r["signer"] in keys
            e = {"id": pid, "name": pid, "version": r["version"], "previous": r["previous"], "source": r["source"],
                 "dev_path": r["dev_path"], "signed": signed, "signer": r["signer"] if signed else None,
                 "enabled": r["enabled"], "granted": r["granted"], "installed_at": r["installed_at"],
                 "updated_at": r["updated_at"], "loaded": False, "problem": None}
            entries[pid] = e
            root = Path(r["dev_path"]) if r["source"] == "dev" else self._pkg_dir(pid, r["version"])
            problem = None
            m = None
            if not root.is_dir():
                problem = "插件文件夹不见了" + ("：" + str(root) if r["source"] == "dev" else "，请重新安装")
            else:
                try:
                    m = load_manifest(root, strict=False, local=True)
                    e["name"] = str(m.raw.get("name") or pid)
                except Exception as ex:  # noqa: BLE001  清单写坏了（YAML 语法等）
                    problem = f"读不出清单：{type(ex).__name__}"
            remote = m is not None and m.raw.get("runtime") == "remote"
            if problem is None and remote and r["source"] == "dev":
                problem = "远程插件只能从市场安装，不能关联本地文件夹"
            elif problem is None and remote and not signed:
                problem = "远程插件要用市场签名的包（签名的公钥不在可信列表里）"
            if problem is None and r["source"] == "package" and pid in revoked:
                problem = "市场已下架这个插件（" + revoked[pid] + "），已停用；建议卸载"
                e["revoked"] = revoked[pid]
            elif problem is None and not r["enabled"]:
                problem = "已停用"
            elif problem is None and r["source"] == "dev" and not dev:
                problem = "开发者模式关着：本地文件夹里的插件不加载"
            elif problem is None and r["source"] == "package" and not signed and not dev:
                problem = "没有签名（或签名的公钥不在可信列表里）：只能在开发者模式里加载"
            elif problem is None and r["source"] == "package":
                ok, why = verify_dir(root)
                problem = None if ok else why
            if problem is None and m is not None:
                if not m.ok or local_issues(m.raw):
                    problem = "清单不合规：" + "；".join([str(i) for i in m.issues[:3]] + local_issues(m.raw))
                elif m.id != pid:
                    problem = f"清单里的 id 变成了 {m.id}，和安装时的 {pid} 不一样"
                else:
                    oss = (m.raw.get("requires") or {}).get("os") if isinstance(m.raw.get("requires"), dict) else None
                    if oss and here not in oss:
                        problem = "这个插件不支持本机的系统（只支持 " + "、".join(oss) + "）"
            if problem:
                e["problem"] = problem
                continue
            e["version"] = m.version
            cand[pid] = PluginInfo(m.id, m.raw["name"], m.version, root.resolve(), m.raw, _pages(m.raw))
            if r["source"] == "dev":
                stamps[pid] = _dir_stamp(root)
        # 依赖：都加载了、版本符合，才加载（反复筛到不再变）
        changed = True
        while changed:
            changed = False
            for pid, info in list(cand.items()):
                for dep, rng in info.requires_ranges.items():
                    d = cand.get(dep)
                    if d is None or not in_range(d.version, rng):
                        why = (f"依赖的插件 {dep} 没装或没加载" if d is None
                               else f"依赖的插件 {dep} 版本是 {d.version}，要 {rng}")
                        entries[pid]["problem"] = why
                        del cand[pid]
                        stamps.pop(pid, None)
                        changed = True
                        break
        for pid, info in cand.items():
            e = entries[pid]
            e["loaded"] = True
            e["missing_grants"] = [g for g in info.grants if g not in set(e["granted"])]
        return Snapshot(cand, [entries[k] for k in sorted(entries)], dev, stamps)

    def get(self, pid: str) -> PluginInfo | None:
        return self.snapshot().plugins.get(pid)

    def list(self) -> dict:
        """「我的插件」：全部安装记录（加载了的带清单摘要）。"""
        snap = self.snapshot()
        out = []
        for e in snap.entries:
            info = snap.plugins.get(e["id"])
            item = dict(e)
            if info is not None:
                item.update(info.summary(), web_version=snap.web_version(e["id"]))
                item["required_by"] = sorted(x for x, o in snap.plugins.items() if e["id"] in o.requires_ranges)
            out.append(item)
        return {"plugins": out, "dev_mode": snap.dev_mode, "os": this_os(), "core": CORE_API}

    # ---------------------------------------------------------------- 安装前的检查
    def _check_manifest(self, root: Path, expect_id: str | None = None):
        try:
            m = load_manifest(root, strict=False, local=True)
        except Exception as e:  # noqa: BLE001
            raise ApiError("bad_manifest", f"读不出插件清单 manifest.yaml：{type(e).__name__}", 400) from e
        if not m.ok:
            raise ApiError("bad_manifest", "插件清单不合规：" + "；".join(str(i) for i in m.issues[:5]), 400,
                           issues=[str(i) for i in m.issues])
        extra = local_issues(m.raw)
        if extra:
            raise ApiError("bad_manifest", "插件清单不合规：" + "；".join(extra), 400, issues=extra)
        if expect_id is not None and m.id != expect_id:
            raise ApiError("bad_manifest", "插件包里的清单读出来不一致", 400)
        return m

    def _check_env(self, info: PluginInfo, snap: Snapshot) -> None:
        """系统、核心接口版本、依赖（都要已经加载、版本符合）；升级时依赖它的插件还要能用新版本。"""
        oss = info.os
        if oss and this_os() not in oss:
            raise ApiError("os_unsupported", "这个插件不支持本机的系统（只支持 " + "、".join(oss) + "）", 400)
        req = info.raw.get("requires") if isinstance(info.raw.get("requires"), dict) else {}
        core = req.get("core")
        if core and not in_range(CORE_API, core):
            raise ApiError("core_unsupported", f"这个插件要的插件接口版本是 {core}，本机是 {CORE_API}，请升级股海星图开源版", 400)
        missing = []
        for dep, rng in info.requires_ranges.items():
            d = snap.plugins.get(dep)
            if d is None:
                missing.append({"plugin": dep, "range": rng, "have": None})
            elif not in_range(d.version, rng):
                missing.append({"plugin": dep, "range": rng, "have": d.version})
        if missing:
            raise ApiError("dependency_missing", "要先装它依赖的插件：" + "、".join(
                x["plugin"] + " " + x["range"] + (f"（现在是 {x['have']}）" if x["have"] else "") for x in missing), 409, missing=missing)
        self._check_dependents(info.id, info.version, snap)

    @staticmethod
    def _check_dependents(pid: str, version: str, snap: Snapshot) -> None:
        bad = [o for x, o in snap.plugins.items() if x != pid and pid in o.requires_ranges and not in_range(version, o.requires_ranges[pid])]
        if bad:
            raise ApiError("breaks_dependents", "换成 " + version + " 会让这些插件用不了：" + "、".join(
                f"「{o.name}」（要 {o.requires_ranges[pid]}）" for o in bad), 409, plugins=[o.id for o in bad])

    @staticmethod
    def _need_grants(info: PluginInfo, have: list[str], grant) -> list[str]:
        if grant is not None and not (isinstance(grant, list) and all(isinstance(g, str) for g in grant)):
            raise ApiError("bad_request", "grant 要是权限名列表", 400)
        ok = set(have) | set(grant or [])
        missing = [g for g in info.grants if g not in ok]
        if missing:
            need = {"plugin": info.id, "name": info.name, "perms": [{"key": g, "text": permission_text(g)} for g in missing]}
            if info.raw.get("runtime") == "remote":
                need["note"] = remote_note(info.raw)
            raise ApiError("grant_required", "安装前要同意这个插件申请的权限", 409, need=[need])
        return sorted(set(info.grants) & ok)

    # ---------------------------------------------------------------- 从插件包安装、升级
    def install(self, raw: bytes, grant=None) -> dict:
        try:
            pkg = pkg_mod.open_package(raw)
        except PackageError as e:
            raise ApiError("bad_package", str(e), 400) from e
        status, kid = pkg.check(self._keys())
        if status == "bad":
            raise ApiError("bad_signature", "插件包的签名不对（包可能被改过），不能安装", 400)
        signed = status == "signed"
        if pkg.manifest.get("runtime") == "remote" and not signed:
            raise ApiError("unsigned", "远程插件只能装市场签名的包（开发者模式也一样）", 403, signature=status)
        if not signed and not self.dev_mode():
            raise ApiError("unsigned", ("这个插件包没有签名" if status == "unsigned" else "这个插件包签名的公钥不在可信列表里")
                           + "，只能在开发者模式里安装（在「我的插件」页面下面打开开发者模式）", 403, signature=status)
        if not (isinstance(pkg.manifest.get("id"), str) and _ID.match(pkg.manifest["id"])
                and isinstance(pkg.manifest.get("version"), str) and _VER.match(pkg.manifest["version"])):
            raise ApiError("bad_manifest", "插件清单的 id 或 version 写法不对", 400)
        why = self.revoked().get(pkg.manifest["id"])
        if why is not None:
            raise ApiError("revoked", "市场已下架这个插件（" + why + "），不能安装", 403)
        with self._lock:
            stage = self.root / ".staging" / secrets.token_hex(8)
            try:
                pkg_mod.extract(pkg.content, stage)
                m = self._check_manifest(stage, pkg.id)
                pid, ver = m.id, m.version
                info = PluginInfo(pid, m.raw["name"], ver, stage, m.raw, _pages(m.raw))
                snap = self.snapshot()
                row = self._rows().get(pid)
                if row and row["source"] == "dev":
                    raise ApiError("dev_linked", "这个插件现在关联的是本地文件夹（开发者模式），先在「我的插件」里取消关联再安装", 409)
                if row and row["version"] == ver:
                    if row["sha256"] != pkg.sha256:
                        raise ApiError("version_exists", f"已经装了 {ver}，新包内容不一样：请把新包的版本号改大", 409)
                    granted = self._need_grants(info, row["granted"], grant)
                    if granted != sorted(row["granted"]):
                        self._set_granted(pid, granted)
                    return {"installed": pid, "version": ver, "unchanged": True, "signed": signed}
                self._check_env(info, snap)
                granted = self._need_grants(info, row["granted"] if row else [], grant)
                dest = self._pkg_dir(pid, ver)
                if dest.exists():                               # 以前装过这个版本、后来换掉的残留
                    shutil.rmtree(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage, dest)
                (dest / MARK).write_text(json.dumps({"id": pid, "version": ver, "sha256": pkg.sha256, "signature": status,
                                                     "signer": kid if signed else None, "installed_at": self._now()},
                                                    ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
                ok, why = verify_dir(dest)
                if not ok:
                    shutil.rmtree(dest, ignore_errors=True)
                    raise ApiError("bad_package", why, 400)
                prev = row["version"] if row else None
                self._write_current(pid, ver)
                now = self._now()
                with self.db.write() as c:
                    c.execute("""INSERT INTO plugin_installs (plugin_id, version, previous, source, dev_path, signer, sha256, granted,
                                     enabled, installed_at, updated_at) VALUES (?,?,?,'package',NULL,?,?,?,1,?,?)
                                 ON CONFLICT (plugin_id) DO UPDATE SET version=excluded.version, previous=excluded.previous,
                                     source='package', dev_path=NULL, signer=excluded.signer, sha256=excluded.sha256,
                                     granted=excluded.granted, updated_at=excluded.updated_at""",
                              (pid, ver, prev, kid if signed else None, pkg.sha256, json.dumps(granted), now, now))
                self._prune(pid, {ver, prev})
            finally:
                shutil.rmtree(stage, ignore_errors=True)
            self._bump()
        return {"installed": pid, "version": ver, "upgraded_from": prev, "signed": signed}

    def _write_current(self, pid: str, ver: str) -> None:
        d = self._pkg_dir(pid, ver).parent
        tmp = d / "CURRENT.tmp"
        tmp.write_text(ver, encoding="utf-8", newline="\n")
        os.replace(tmp, d / "CURRENT")

    def _prune(self, pid: str, keep: set) -> None:
        """只留当前版本和上一个版本的文件。"""
        d = self._pkg_dir(pid, "x").parent
        for sub in d.iterdir():
            if sub.is_dir() and sub.name not in keep:
                shutil.rmtree(sub, ignore_errors=True)

    def _set_granted(self, pid: str, granted: list[str]) -> None:
        with self.db.write() as c:
            c.execute("UPDATE plugin_installs SET granted=?, updated_at=? WHERE plugin_id=?", (json.dumps(sorted(granted)), self._now(), pid))
        self._bump()

    def _row(self, pid: str) -> dict:
        row = self._rows().get(pid)
        if row is None:
            raise ApiError("not_installed", "没有安装这个插件", 404)
        return row

    # ---------------------------------------------------------------- 回滚、卸载、停用、补授权
    def rollback(self, pid: str) -> dict:
        with self._lock:
            row = self._row(pid)
            prev = row["previous"]
            if row["source"] != "package" or not prev:
                raise ApiError("no_previous", "没有可以回到的上一个版本", 409)
            d = self._pkg_dir(pid, prev)
            ok, why = verify_dir(d) if d.is_dir() else (False, "上一个版本的文件不见了")
            if not ok:
                raise ApiError("no_previous", why, 409)
            mark = self._mark(d)
            signed = bool(mark.get("signer")) and mark["signer"] in self._keys()
            if not signed and not self.dev_mode():
                raise ApiError("unsigned", "上一个版本没有签名，只能在开发者模式里换回去", 403)
            m = self._check_manifest(d, pid)
            info = PluginInfo(pid, m.raw["name"], m.version, d, m.raw, _pages(m.raw))
            snap = self.snapshot()
            self._check_env(info, snap)
            missing = [g for g in info.grants if g not in set(row["granted"])]
            if missing:
                raise ApiError("grant_required", "上一个版本申请的权限你没有同意过", 409,
                               need=[{"plugin": pid, "name": info.name, "perms": [{"key": g, "text": permission_text(g)} for g in missing]}])
            self._write_current(pid, prev)
            with self.db.write() as c:
                c.execute("UPDATE plugin_installs SET version=?, previous=?, signer=?, sha256=?, updated_at=? WHERE plugin_id=?",
                          (prev, row["version"], mark.get("signer") if signed else None, mark.get("sha256"), self._now(), pid))
            self._bump()
        return {"plugin": pid, "version": prev, "previous": row["version"]}

    def uninstall(self, pid: str, purge: bool = False) -> dict:
        with self._lock:
            row = self._row(pid)
            snap = self.snapshot()
            users = [o for x, o in snap.plugins.items() if x != pid and pid in o.requires_ranges]
            if users:
                raise ApiError("required_by", "「" + "、".join(o.name for o in users) + "」依赖这个插件，请先卸载它们", 409,
                               required_by=[o.id for o in users])
            with self.db.write() as c:
                c.execute("DELETE FROM plugin_installs WHERE plugin_id=?", (pid,))
                if purge:                                        # 连数据一起删：设置、私有存储、任务记录、推送渠道设置、数据目录
                    c.execute("DELETE FROM plugin_options WHERE plugin_id=?", (pid,))
                    c.execute("DELETE FROM plugin_storage WHERE plugin_id=?", (pid,))
                    c.execute("DELETE FROM plugin_runs WHERE plugin_id=?", (pid,))
                    c.execute("DELETE FROM notifier_channels WHERE channel LIKE ?", (pid + "#%",))
                    c.execute("DELETE FROM remote_cache WHERE plugin_id=?", (pid,))          # 远程插件最近一次的结果
            if purge:
                pub, name = pid.split("/", 1)
                for dd in (self.home / "plugin-data" / pub / name, self.home / "sources" / pub / name):   # 数据目录、数据源的本机缓存
                    shutil.rmtree(dd, ignore_errors=True)
                    try:
                        dd.parent.rmdir()
                    except OSError:
                        pass
            if row["source"] == "package":                       # 开发者模式关联的文件夹是用户自己的，不动
                d = self._pkg_dir(pid, "x").parent
                shutil.rmtree(d, ignore_errors=True)
                try:
                    d.parent.rmdir()                             # 这个发布者没有别的插件了：空目录一起删
                except OSError:
                    pass
            self._bump()
        return {"ok": True, "purged": bool(purge)}

    def set_enabled(self, pid: str, on: bool) -> dict:
        self._row(pid)
        with self.db.write() as c:
            c.execute("UPDATE plugin_installs SET enabled=?, updated_at=? WHERE plugin_id=?", (1 if on else 0, self._now(), pid))
        self._bump()
        return {"plugin": pid, "enabled": bool(on)}

    def grant(self, pid: str, perms) -> dict:
        """补同意权限（开发者模式里清单加了权限、或新版本多申请了的）。"""
        row = self._row(pid)
        info = self.get(pid)
        if info is None:
            raise ApiError("not_loaded", "插件没有加载，先看「我的插件」里写的原因", 409)
        if not isinstance(perms, list) or not all(isinstance(g, str) and g in info.grants for g in perms):
            raise ApiError("bad_value", "只能同意这个插件申请了的权限", 400)
        self._set_granted(pid, sorted(set(row["granted"]) | set(perms)))
        return {"plugin": pid, "granted": sorted(set(row["granted"]) | set(perms))}

    # ---------------------------------------------------------------- 开发者模式：关联本机文件夹
    def link_dev(self, path: str, grant=None) -> dict:
        if not self.dev_mode():
            raise ApiError("dev_mode_off", "先打开开发者模式", 403)
        p = Path(str(path or "").strip().strip('"')).expanduser()
        if not p.is_absolute() or not (p / "manifest.yaml").is_file():
            raise ApiError("bad_path", "要填插件文件夹的完整路径（里面有 manifest.yaml）", 400)
        with self._lock:
            m = self._check_manifest(p)
            if m.raw.get("runtime") == "remote":
                raise ApiError("remote_plugin", "远程插件（runtime: remote）在平台上计算，只能从市场安装，不能关联本地文件夹", 400)
            info = PluginInfo(m.id, m.raw["name"], m.version, p.resolve(), m.raw, _pages(m.raw))
            row = self._rows().get(m.id)
            if row and row["source"] == "package":
                raise ApiError("installed_package", "已经从插件包装了这个插件，先卸载它再关联本地文件夹", 409)
            snap = self.snapshot()
            self._check_env(info, snap)
            granted = self._need_grants(info, row["granted"] if row else [], grant)
            now = self._now()
            with self.db.write() as c:
                c.execute("""INSERT INTO plugin_installs (plugin_id, version, previous, source, dev_path, signer, sha256, granted,
                                 enabled, installed_at, updated_at) VALUES (?,?,NULL,'dev',?,NULL,NULL,?,1,?,?)
                             ON CONFLICT (plugin_id) DO UPDATE SET version=excluded.version, dev_path=excluded.dev_path,
                                 granted=excluded.granted, updated_at=excluded.updated_at""",
                          (m.id, m.version, str(p.resolve()), json.dumps(granted), now, now))
            self._bump()
        return {"linked": m.id, "version": m.version, "path": str(p.resolve())}

    # ---------------------------------------------------------------- 设置（清单 settings 加列的 options）
    @staticmethod
    def _valid(spec: dict, value) -> bool:
        if spec.get("type") == "bool":
            return isinstance(value, bool)
        if spec.get("type") == "time":                   # 用户定时任务的运行时间：06:00–22:55，5 分钟一档
            return isinstance(value, str) and bool(re.fullmatch(r"(0[6-9]|1\d|2[0-2]):[0-5][05]", value))
        return isinstance(value, str) and value in (spec.get("choices") or {})

    def _loaded(self, pid: str) -> PluginInfo:
        info = self.get(pid)
        if info is None:
            self._row(pid)
            raise ApiError("not_loaded", "插件没有加载，先看「我的插件」里写的原因", 409)
        return info

    def options(self, pid: str) -> dict:
        specs = {o["key"]: o for o in self._loaded(pid).settings if isinstance(o, dict) and "key" in o}
        with self.db.read() as c:
            r = c.execute("SELECT options FROM plugin_options WHERE plugin_id=?", (pid,)).fetchone()
        saved = json.loads(r["options"]) if r else {}
        return {k: saved[k] if k in saved and self._valid(o, saved[k]) else o.get("default") for k, o in specs.items()}

    def set_option(self, pid: str, key: str, value) -> dict:
        spec = next((o for o in self._loaded(pid).settings if isinstance(o, dict) and o.get("key") == key), None)
        if spec is None or not self._valid(spec, value):
            raise ApiError("bad_value", "没有这个选项或取值")
        with self.db.write() as c:
            r = c.execute("SELECT options FROM plugin_options WHERE plugin_id=?", (pid,)).fetchone()
            cur = json.loads(r["options"]) if r else {}
            cur[key] = value
            c.execute("""INSERT INTO plugin_options (plugin_id, options, updated_at) VALUES (?,?,?)
                         ON CONFLICT (plugin_id) DO UPDATE SET options=excluded.options, updated_at=excluded.updated_at""",
                      (pid, json.dumps(cur, ensure_ascii=False), self._now()))
        return self.options(pid)

    # ---------------------------------------------------------------- 页面、前端文件
    def page(self, pid: str, page: str) -> dict | None:
        snap = self.snapshot()
        p = snap.plugins.get(pid)
        for pg in (p.pages if p else []):
            if pg["id"] == page:
                return {"plugin": p.id, "name": p.name, "version": snap.web_version(pid), "page": pg["id"], "title": pg["title"],
                        "entry": pg["entry"], "mobile": pg["mobile"], "tdx": pg["tdx"]}
        return None

    WEB_SUFFIX = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
                  ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp"}

    def web_file(self, pid: str, rel: str) -> tuple[Path, str, bool] | None:
        """插件前端文件：只给入口所在目录（及子目录）里的前端文件，不能跳出插件目录，不给 Python 源码、清单、金样。
        → (路径, 类型, 是不是开发者模式文件夹) 或 None。"""
        snap = self.snapshot()
        info = snap.plugins.get(pid)
        if info is None:
            return None
        p = (info.root / rel).resolve()
        dirs = {(info.root / Path(e).parent).resolve() for e in info.web_files()}
        ok = p.is_file() and p.suffix in self.WEB_SUFFIX and any(d == p.parent or d in p.parents for d in dirs) and info.root in p.parents
        return (p, self.WEB_SUFFIX[p.suffix], pid in snap.stamps) if ok else None


# ---------------------------------------------------------------- 插件私有存储（权限 storage）
class PluginStorage:
    """一个插件的私有键值存储（单用户）。规则和配额同平台 atlas_platform/plugins/storage.py（提交 2d95cad）：
    值是 JSON；最多 MAX_KEYS 个键、合计 QUOTA_BYTES 字节，单个值最多 MAX_VALUE 字节，超了报错不写。
    存在业务库里、随本机备份；卸载插件时默认保留（重装接着用），卸载时选「连数据一起删」才删。"""
    QUOTA_BYTES = 8 * 1024 * 1024
    MAX_KEYS = 2000
    MAX_VALUE = 1024 * 1024
    KEY = re.compile(r"^[A-Za-z0-9_.:\-]{1,120}$")

    def __init__(self, db: Database, plugin_id: str, clock: MarketClock | None = None):
        self.db, self.pid, self.clock = db, plugin_id, clock or MarketClock()

    def _key(self, key: str) -> str:
        if not isinstance(key, str) or not self.KEY.match(key):
            raise ValueError("键只能用字母、数字和 _ . : -，最长 120")
        return key

    def get(self, key: str, default=None):
        with self.db.read() as c:
            r = c.execute("SELECT value FROM plugin_storage WHERE plugin_id=? AND key=?", (self.pid, self._key(key))).fetchone()
        return json.loads(r["value"]) if r else default

    def keys(self, prefix: str = "") -> list[dict]:
        with self.db.read() as c:
            rows = c.execute("SELECT key, size, updated_at FROM plugin_storage WHERE plugin_id=? AND substr(key, 1, ?)=? ORDER BY key",
                             (self.pid, len(prefix), prefix)).fetchall()
        return [{"key": r["key"], "size": r["size"], "updated_at": r["updated_at"]} for r in rows]

    def usage(self) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT count(*) AS n, coalesce(sum(size), 0) AS b FROM plugin_storage WHERE plugin_id=?", (self.pid,)).fetchone()
        return {"keys": int(r["n"]), "bytes": int(r["b"]), "max_keys": self.MAX_KEYS, "max_bytes": self.QUOTA_BYTES}

    def put(self, key: str, value) -> None:
        key = self._key(key)
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        size = len(raw.encode("utf-8"))
        if size > self.MAX_VALUE:
            raise ValueError(f"单个值最多 {self.MAX_VALUE // 1024} KB")
        with self.db.write() as c:
            cur = c.execute("""SELECT count(*) AS n, coalesce(sum(size), 0) AS b,
                                      coalesce(sum(CASE WHEN key=? THEN size END), 0) AS mine,
                                      count(CASE WHEN key=? THEN 1 END) AS have
                               FROM plugin_storage WHERE plugin_id=?""", (key, key, self.pid)).fetchone()
            if not cur["have"] and int(cur["n"]) >= self.MAX_KEYS:
                raise ValueError(f"最多 {self.MAX_KEYS} 个键")
            if int(cur["b"]) - int(cur["mine"]) + size > self.QUOTA_BYTES:
                raise ValueError(f"最多存 {self.QUOTA_BYTES // 1024 // 1024} MB")
            c.execute("""INSERT INTO plugin_storage (plugin_id, key, value, size, updated_at) VALUES (?,?,?,?,?)
                         ON CONFLICT (plugin_id, key) DO UPDATE SET value=excluded.value, size=excluded.size,
                         updated_at=excluded.updated_at""",
                      (self.pid, key, raw, size, self.clock.now().isoformat(timespec="seconds")))

    def delete(self, key: str) -> bool:
        with self.db.write() as c:
            n = c.execute("DELETE FROM plugin_storage WHERE plugin_id=? AND key=?", (self.pid, self._key(key))).rowcount
        return bool(n)
