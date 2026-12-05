"""开源版的市场（O3 第 2 批，方案 6、13；D5、D20、D26、D27）：目录、详情、下载作品、装签名插件、签名清单。

- 都要先连接市场（market.py 的设备授权，权限 market）；市场接口 /market/v1，约定见平台需求文档 17.7；
- 目录只有现在能用的（D27）：公开分享的作品（指标、选股公式、策略）和签名的社区插件（runtime: local）；
  O3 第 3 批起还有远程插件（上线的平台插件，delivery: remote，装的是签名的显示包）和收费作品（指标、选股公式，
  在市场里「添加」，计算在平台，见 remote.py），带价格和这个账号的状态（会员免费，D28）；
- 下载作品：拿到定义后用本地创作（creation.py）存成普通的本地副本，名称重了自动加 2、3……，origin 记来源；
  同一作品同一版本已经下过的不再存一份；
- 装插件：先向市场要 5 分钟有效的下载链接，再取 .atlaspkg；插件 id、版本、内容哈希要和链接说的一致，签名要用内置公钥验得过
  （D20，市场和传输都不用信任），然后交给插件管理器安装。要同意权限时把包在内存里留 10 分钟，同意后不用再下载一次；
  依赖的插件（清单 requires.plugins）本机没有或版本不够的，先从市场装上（远程插件常依赖别的远程插件）；
- 签名清单：市场给 {seq, doc, key, sig}，先用内置公钥对 doc 原文验签再解析，同一个市场只认 seq 不比上次小的（防拿旧清单回放），
  验过的存进 settings 表（plugins/manager.py 的 MANIFEST_KEY）。吊销的插件（从插件包装的）停用并发一条本机消息，
  有新版本的发一条更新提示（每个版本只提示一次）。连着市场时，启动 1 分钟后看一次，以后每 6 小时看一次，也可以在市场页手动检查。
"""
from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time

from .errors import ApiError
from .plugins import package as pkg_mod
from .plugins.manager import _ID, MANIFEST_KEY, _ver
from .plugins.package import PackageError

log = logging.getLogger("atlas_os.marketplace")

MANIFEST_PREFIX = "guhai-atlas-manifest:v1:"
FIRST_CHECK = 60                  # 启动后多久第一次看签名清单（秒）
CHECK_EVERY = 6 * 3600            # 以后每隔多久看一次
HOLD_SECONDS = 600                # 等用户同意权限时，下载好的包留多久
WORK_KINDS = {"indicator": "指标", "screen": "选股公式", "strategy": "策略"}
NAME_MAX = 20
SOURCE = "market"                 # 本机消息的来源
_BAD_NAME = re.compile(r"[\s<>\"'`]+")


def verify_manifest(m, keys: dict[str, str]) -> dict:
    """验签名清单 → 解析后的 doc。签名不对、公钥不在可信列表里、格式不对都抛 ApiError（不采用）。"""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not (isinstance(m, dict) and isinstance(m.get("doc"), str) and isinstance(m.get("key"), str) and isinstance(m.get("sig"), str)):
        raise ApiError("bad_manifest", "市场清单的格式不对，没有采用", 502)
    pub = keys.get(m["key"])
    if pub is None:
        raise ApiError("unknown_key", "市场清单签名的公钥不在内置的可信列表里（可能要升级开源版），没有采用", 502)
    try:
        raw = base64.b64decode(pub, validate=True)
        if pkg_mod.key_id(raw) != m["key"]:
            raise ValueError("公钥编号不对")
        Ed25519PublicKey.from_public_bytes(raw).verify(base64.b64decode(m["sig"], validate=True), (MANIFEST_PREFIX + m["doc"]).encode())
    except (InvalidSignature, ValueError):
        raise ApiError("bad_signature", "市场清单的签名不对，没有采用", 502) from None
    try:
        doc = json.loads(m["doc"])
    except ValueError:
        raise ApiError("bad_manifest", "市场清单的内容读不出来，没有采用", 502) from None
    ok = (isinstance(doc, dict) and doc.get("format") == 1 and isinstance(doc.get("seq"), int) and doc["seq"] > 0
          and isinstance(doc.get("revoked"), list) and isinstance(doc.get("latest"), dict)
          and all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in doc["revoked"])
          and all(isinstance(v, dict) and isinstance(v.get("version"), str) for v in doc["latest"].values()))
    if not ok:
        raise ApiError("bad_manifest", "市场清单的内容格式不对，没有采用", 502)
    return doc


def _pid(pid: str) -> str:
    if not (isinstance(pid, str) and _ID.match(pid)):
        raise ApiError("bad_value", "插件 id 写法不对", 400)
    return pid


def _newer(a: str, b: str) -> bool:
    try:
        return _ver(a) > _ver(b)
    except (ValueError, TypeError, AttributeError):
        return False


class Marketplace:
    def __init__(self, market, db, plugins, formulas, strategies, notices, clock):
        self.market, self.db, self.plugins = market, db, plugins
        self.formulas, self.strategies, self.notices, self.clock = formulas, strategies, notices, clock
        self._lock = threading.Lock()
        self._hold: dict[str, dict] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    # ------------------------------------------------------------------ 本机已有的
    def _copies(self) -> dict[str, list[dict]]:
        """从市场下载过的本地副本：{作品 id（u<作者>/work-<id>）: [{type, id, kind, name, version}]}。"""
        out: dict[str, list[dict]] = {}
        with self.db.read() as c:
            rows = [("formula", r) for r in c.execute("SELECT id, kind, name, origin FROM user_formulas WHERE origin IS NOT NULL")]
            rows += [("strategy", r) for r in c.execute("SELECT id, 'strategy' AS kind, name, origin FROM user_strategies WHERE origin IS NOT NULL")]
        for t, r in rows:
            try:
                o = json.loads(r["origin"])
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("plugin_id"):
                out.setdefault(str(o["plugin_id"]), []).append({"type": t, "id": r["id"], "kind": r["kind"], "name": r["name"],
                                                                 "version": o.get("version")})
        return out

    def _installed(self) -> dict[str, dict]:
        snap = self.plugins.snapshot()
        return {e["id"]: e for e in snap.entries}

    def _mark_plugin(self, x: dict, inst: dict, revoked: dict) -> dict:
        e = inst.get(x.get("id"))
        x["installed"] = ({"version": e["version"], "source": e["source"], "loaded": e["loaded"], "problem": e["problem"]}
                          if e else None)
        x["revoked"] = revoked.get(x.get("id"))
        x["update"] = bool(e and e["source"] == "package" and _newer(str(x.get("version") or ""), str(e["version"])))
        return x

    # ------------------------------------------------------------------ 目录、详情
    def catalog(self) -> dict:
        out = self.market.request("GET", "/market/v1/catalog")
        items = [x for x in out.get("items") or [] if isinstance(x, dict)]
        copies, inst, revoked = self._copies(), self._installed(), self.plugins.revoked()
        for x in items:
            if x.get("type") == "plugin":
                self._mark_plugin(x, inst, revoked)
            else:
                x["copies"] = copies.get(str(x.get("id")), [])
        return {"items": items, "manifest": self.manifest_state()}

    def work(self, wid) -> dict:
        out = self.market.request("GET", f"/market/v1/works/{int(wid)}")
        out["copies"] = self._copies().get(str(out.get("plugin_id")), [])
        return out

    def work_image(self, iid) -> tuple[bytes, str]:
        raw, ctype = self.market.fetch(f"/market/v1/work-images/{int(iid)}", limit=8 << 20)
        if not ctype.startswith("image/"):
            raise ApiError("bad_response", "市场给的不是图片", 502)
        return raw, ctype.split(";")[0]

    def plugin(self, pid: str) -> dict:
        out = self.market.request("GET", "/market/v1/plugins/" + _pid(pid))
        return self._mark_plugin(out, self._installed(), self.plugins.revoked())

    # ------------------------------------------------------------------ 下载作品
    def download_work(self, wid) -> dict:
        d = self.market.request("POST", f"/market/v1/works/{int(wid)}/download", {})
        kind, wpid = d.get("kind"), str(d.get("plugin_id") or "")
        if kind not in WORK_KINDS or not wpid:
            raise ApiError("bad_response", "市场给的作品格式不对", 502)
        ver = d.get("version")
        for x in self._copies().get(wpid, []):
            if x["version"] == ver:
                return {**x, "existing": True}
        origin = {"work_id": d.get("work_id"), "plugin_id": wpid, "version": ver, "author": d.get("author"),
                  "name": d.get("name"), "downloaded_at": self._now()}
        title = str(d.get("name") or "")
        note = f"从市场下载：{d.get('author') or '作者'}的「{title}」（第 {ver} 版）"[:500]
        base = _BAD_NAME.sub("", title)[:NAME_MAX] or "市场作品"
        for i in range(1, 50):
            name = base if i == 1 else base[:NAME_MAX - len(str(i))] + str(i)
            try:
                if kind == "strategy":
                    r = self.strategies.create({"name": name, "note": note, "definition": d.get("definition")}, origin)
                    t = "strategy"
                else:
                    r = self.formulas.create({"kind": kind, "name": name, "pane": d.get("pane") or "sub", "source": d.get("source"),
                                              "params": d.get("params") or [], "note": note}, origin)
                    t = "formula"
            except ApiError as e:
                if e.code == "exists":
                    continue
                raise
            return {"type": t, "id": r["id"], "kind": kind, "name": r["name"], "version": ver, "existing": False}
        raise ApiError("exists", "同名的太多了，先改掉几个名字再下载", 409)

    # ------------------------------------------------------------------ 装插件
    def _install_deps(self, manifest: dict, grant, depth: int) -> None:
        """依赖的插件本机没加载或版本不符合的，先从市场装（同一个 grant；要同意权限时照样返回 409 让用户同意）。"""
        from .plugins.manager import in_range
        req = manifest.get("requires") if isinstance(manifest.get("requires"), dict) else {}
        deps = req.get("plugins") if isinstance(req.get("plugins"), dict) else {}
        for dep, rng in deps.items():
            have = self.plugins.get(dep)
            if have is not None and in_range(have.version, str(rng)):
                continue
            if depth >= 5:
                raise ApiError("dependency_missing", f"依赖的插件 {dep} 层级太深，请在市场里先装它", 409)
            self.install_plugin(dep, grant, depth + 1)

    def install_plugin(self, pid: str, grant=None, depth: int = 0) -> dict:
        pid = _pid(pid)
        why = self.plugins.revoked().get(pid)
        if why is not None:
            raise ApiError("revoked", "市场已下架这个插件（" + why + "），不能安装", 403)
        now = time.monotonic()
        with self._lock:
            self._hold = {k: v for k, v in self._hold.items() if now - v["at"] < HOLD_SECONDS}
            held = self._hold.get(pid)
        if held is not None:
            raw = held["raw"]
        else:
            link = self.market.request("POST", f"/market/v1/plugins/{pid}/download", {})
            raw, _ = self.market.fetch(str(link.get("url") or ""), auth=False, limit=pkg_mod.MAX_PACKAGE)
            try:
                pkg = pkg_mod.open_package(raw)
            except PackageError as e:
                raise ApiError("bad_package", "下载的插件包读不出来：" + str(e), 502) from None
            if pkg.id != pid or pkg.version != link.get("version") or pkg.sha256 != link.get("sha256"):
                raise ApiError("bad_package", "下载的插件包和市场说的对不上（插件 id、版本或内容哈希），没有安装", 502)
            status, _ = pkg.check(self.plugins._keys())
            if status != "signed":
                raise ApiError("bad_signature", "下载的插件包没有可信的签名（" + {"bad": "签名不对，包可能被改过",
                               "unknown_key": "签名的公钥不在内置的可信列表里，可能要升级开源版",
                               "unsigned": "没有签名"}.get(status, status) + "），没有安装", 502)
        self._install_deps(pkg_mod.open_package(raw).manifest, grant, depth)
        try:
            res = self.plugins.install(raw, grant)
        except ApiError as e:
            if e.code == "grant_required":
                with self._lock:
                    self._hold[pid] = {"raw": raw, "at": time.monotonic()}
            raise
        with self._lock:
            self._hold.pop(pid, None)
        return {**res, "plugin": pid}

    # ------------------------------------------------------------------ 签名清单
    def _saved(self) -> dict | None:
        with self.db.read() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (MANIFEST_KEY,)).fetchone()
        try:
            v = json.loads(r["value"]) if r else None
        except ValueError:
            return None
        return v if isinstance(v, dict) else None

    def _save(self, v: dict) -> None:
        with self.db.write() as c:
            c.execute("""INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                         ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                      (MANIFEST_KEY, json.dumps(v, ensure_ascii=False), self._now()))
        self.plugins.changed()

    def updates(self, doc: dict | None = None) -> list[dict]:
        """从插件包装的插件里，市场有新版本的：[{id, name, installed, latest}]。"""
        doc = doc if doc is not None else (self._saved() or {})
        out = []
        for pid, e in self._installed().items():
            lv = (doc.get("latest") or {}).get(pid)
            if e["source"] == "package" and isinstance(lv, dict) and _newer(str(lv.get("version")), str(e["version"])):
                out.append({"id": pid, "name": e["name"], "installed": e["version"], "latest": lv["version"]})
        return out

    def manifest_state(self) -> dict:
        v = self._saved()
        if not v:
            return {"seq": None, "checked_at": None, "revoked": [], "updates": []}
        inst = self._installed()
        revoked = [{"id": x["id"], "reason": x.get("reason"), "installed": x["id"] in inst,
                    "name": inst[x["id"]]["name"] if x["id"] in inst else x["id"]} for x in v.get("revoked") or []]
        return {"seq": v.get("seq"), "issued": v.get("issued"), "checked_at": v.get("checked_at"), "revoked": revoked,
                "updates": self.updates(v)}

    def check_manifest(self) -> dict:
        """向市场要签名清单、验签、存下来，吊销的停用并发消息，有新版本的提示。→ manifest_state() + changed。"""
        m = self.market.request("GET", "/market/v1/manifest")
        doc = verify_manifest(m, self.plugins._keys())
        url = self.market.cfg.market.url
        old = self._saved()
        same_market = bool(old) and old.get("url") == url
        if same_market and doc["seq"] < int(old.get("seq") or 0):
            raise ApiError("stale_manifest", "市场给的清单比上次的还旧，没有采用", 502)
        changed = not same_market or doc["seq"] != old.get("seq")
        old_revoked = {x.get("id") for x in (old or {}).get("revoked") or []} if same_market else set()
        self._save({**doc, "url": url, "checked_at": self._now()})
        inst = self._installed()
        for x in doc["revoked"]:
            e = inst.get(x["id"])
            if x["id"] in old_revoked or not e or e["source"] != "package":
                continue
            self._notify(f"插件「{e['name']}」已被市场下架，已停用",
                         ["原因：" + str(x.get("reason") or "市场已下架"), "建议到「插件中心 → 我的」里卸载它。"],
                         "/#/market?tab=mine", f"revoked:{x['id']}")
        for u in self.updates(doc):
            self._notify(f"插件「{u['name']}」有新版本 {u['latest']}", [f"现在装的是 {u['installed']}，到「市场」里更新。"],
                         "/#/market", f"update:{u['id']}@{u['latest']}")
        return {**self.manifest_state(), "changed": changed}

    def _notify(self, title: str, lines: list[str], url: str, dedup: str) -> None:
        try:
            self.notices.send(SOURCE, title, lines, url=url, dedup=dedup, tag="市场")
        except Exception:  # noqa: BLE001  发消息失败不影响清单生效
            log.exception("市场消息没发出去")

    # ------------------------------------------------------------------ 后台定时检查
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="market-manifest", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        wait = FIRST_CHECK
        while not self._stop.wait(wait):
            wait = CHECK_EVERY
            if not self.market.connected():
                continue
            try:
                self.check_manifest()
            except ApiError as e:
                log.info("市场清单这次没看成：%s %s", e.code, e.message)
            except Exception:  # noqa: BLE001
                log.exception("看市场清单出错")

    def stop(self) -> None:
        self._stop.set()
