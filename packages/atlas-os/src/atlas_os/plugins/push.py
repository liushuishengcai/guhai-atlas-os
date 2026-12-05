"""推送（O2 第 3 批，扩展点 notifier）：把消息中心的新消息送到用户开着的推送渠道（企业微信、飞书、钉钉机器人等插件）。

- 推送渠道来自已加载插件的 provides.notifier：设置项（fields）用户在「本机设置 · 推送渠道」里填；
  type: secret 的（机器人密钥、webhook 里的 key）存本机密钥文件（vault，Windows 用户加密），界面上只显示「已填」，不进日志、不进备份；
- 每个渠道：开关、推哪些（全部 / 只推信号类提醒）；
- 新消息（push_state = pending）交给开着的渠道：在插件子进程里调 entry(ctx, message)（审计钩子照常：只能连插件声明了、
  用户同意了的域名）；发出去一个就记 sent，都没发出去记 failed（带每个渠道的原因），没有开着的渠道记 none；不重试，免得刷屏；
- 超过 MAX_AGE_HOURS 还没推的旧消息（例如程序关着的时候发的）不再推；
- 有新消息立刻醒过来（Notices.on_new），平时每 30 秒看一次。
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta

from atlas_core.clock import MarketClock

from ..db import Database
from ..errors import ApiError
from ..notify import Notices
from ..vault import Vault
from . import fields as fields_mod

log = logging.getLogger("atlas_os.push")
MAX_AGE_HOURS = 6
LOOP_SECONDS = 30


def _secret_name(channel: str, key: str) -> str:
    return f"notifier:{channel}:{key}"


class Pusher:
    def __init__(self, db: Database, notices: Notices, vault: Vault, manager, runtime, clock: MarketClock | None = None):
        self.db, self.notices, self.vault, self.pm, self.rt = db, notices, vault, manager, runtime
        self.clock = clock or MarketClock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        notices.on_new = self.wake

    # ------------------------------------------------------------------ 渠道
    def _specs(self) -> dict:
        """{渠道: (插件信息, 清单里的 notifier)}：已加载的插件提供的推送渠道。"""
        out = {}
        for pid, info in sorted(self.pm.snapshot().plugins.items()):
            for n in info.notifiers:
                if isinstance(n.get("id"), str):
                    out[pid + "#" + n["id"]] = (info, n)
        return out

    def _saved(self) -> dict:
        with self.db.read() as c:
            rows = c.execute("SELECT channel, enabled, scope, settings, updated_at FROM notifier_channels").fetchall()
        return {r["channel"]: {"enabled": bool(r["enabled"]), "scope": r["scope"], "settings": json.loads(r["settings"] or "{}"),
                               "updated_at": r["updated_at"]} for r in rows}

    def channels(self) -> list[dict]:
        saved = self._saved()
        granted = {e["id"]: set(e["granted"]) for e in self.pm.snapshot().entries}
        out = []
        for ch, (info, n) in self._specs().items():
            s = saved.get(ch) or {"enabled": False, "scope": "all", "settings": {}, "updated_at": None}
            fields, ready = fields_mod.describe(n.get("fields"), s["settings"], self.vault,
                                                lambda k, ch=ch: _secret_name(ch, k))
            hosts = [h for h in info.network if "network:" + h not in granted.get(info.id, set())]
            out.append({"channel": ch, "plugin": info.id, "plugin_name": info.name, "id": n["id"], "title": n.get("title"),
                        "fields": fields, "enabled": s["enabled"], "scope": s["scope"], "updated_at": s["updated_at"],
                        "ready": ready,
                        "missing_network": hosts})
        return out

    def save(self, channel: str, body: dict) -> dict:
        """改一个渠道：{enabled, scope, settings: {键: 值}}。密钥项：给空串表示不改，给 null 表示清掉。"""
        spec = self._specs().get(channel)
        if spec is None:
            raise ApiError("not_found", "没有这个推送渠道（插件没装或没加载）", 404)
        info, n = spec
        cur = self._saved().get(channel) or {"enabled": False, "scope": "all", "settings": {}}
        settings = fields_mod.apply(n.get("fields"), body.get("settings") or {}, cur["settings"], self.vault,
                                    lambda k: _secret_name(channel, k))
        enabled = body.get("enabled", cur["enabled"])
        scope = body.get("scope", cur["scope"])
        if not isinstance(enabled, bool) or scope not in ("all", "signal"):
            raise ApiError("bad_value", "enabled 要是 true / false，scope 只能是 all 或 signal")
        with self.db.write() as c:
            c.execute("""INSERT INTO notifier_channels (channel, enabled, scope, settings, updated_at) VALUES (?,?,?,?,?)
                         ON CONFLICT(channel) DO UPDATE SET enabled=excluded.enabled, scope=excluded.scope,
                           settings=excluded.settings, updated_at=excluded.updated_at""",
                      (channel, int(enabled), scope, json.dumps(settings, ensure_ascii=False),
                       self.clock.now().isoformat(timespec="seconds")))
        item = next(x for x in self.channels() if x["channel"] == channel)
        if item["enabled"] and not item["ready"]:
            with self.db.write() as c:
                c.execute("UPDATE notifier_channels SET enabled=0 WHERE channel=?", (channel,))
            raise ApiError("not_ready", "必填的设置项还没填，先填好再打开", 409)
        return item

    def forget(self, pid: str) -> None:
        """插件连数据一起卸载：密钥一起删（库里的渠道设置由插件管理器删）。"""
        self.vault.delete(prefix=f"notifier:{pid}#")

    def _settings(self, channel: str, n: dict) -> dict:
        return fields_mod.resolve(n.get("fields"), (self._saved().get(channel) or {}).get("settings") or {}, self.vault,
                                  lambda k: _secret_name(channel, k))

    # ------------------------------------------------------------------ 发送
    def _message(self, m: dict) -> dict:
        body = list(m.get("lines") or [])
        if m.get("footer"):
            body.append(m["footer"])
        if m.get("risk"):
            body.append(m["risk"])
        src = m.get("source") or ""
        info = self.pm.get(src) if "/" in src else None
        return {"title": m["title"], "body": "\n".join(body), "lines": list(m.get("lines") or []), "url": m.get("url"),
                "tag": m.get("tag"), "symbol": m.get("symbol"), "kind": m.get("kind"), "source": src,
                "source_name": info.name if info else "股海星图", "created_at": m.get("created_at")}

    def send(self, channel: str, message: dict) -> None:
        spec = self._specs().get(channel)
        if spec is None:
            raise ApiError("not_found", "没有这个推送渠道（插件没装或没加载）", 404)
        info, n = spec
        settings = self._settings(channel, n)
        self.rt.run_sync("plugin.notify", {"plugin": info.id, "notifier": n["id"], "settings": settings, "message": message},
                         timeout=float(min(60, max(5, n.get("timeout", 15)))), priority="scheduled")

    def test(self, channel: str) -> dict:
        now = self.clock.now()
        msg = {"title": "股海星图测试消息", "body": f"这是一条测试消息（北京时间 {now:%m-%d %H:%M}），收到说明推送渠道设置好了。",
               "lines": ["收到说明推送渠道设置好了。"], "url": None, "tag": None, "symbol": None, "kind": "info",
               "source": "local", "source_name": "股海星图", "created_at": now.isoformat(timespec="seconds")}
        try:
            self.send(channel, msg)
        except ApiError as e:
            return {"ok": False, "error": {"code": e.code, "message": e.message}}
        return {"ok": True}

    def tick(self) -> int:
        """推一遍待推的消息；返回处理了几条。"""
        with self._lock:
            pending = self.notices.pending(50)
            if not pending:
                return 0
            saved = self._saved()
            specs = self._specs()
            live = [ch for ch, s in saved.items() if s["enabled"] and ch in specs]
            cut = self.clock.now() - timedelta(hours=MAX_AGE_HOURS)
            for m in pending:
                try:
                    old = datetime.fromisoformat(m["created_at"]) < cut
                except (TypeError, ValueError):
                    old = True
                if old:
                    self.notices.set_push(m["id"], "none", {"skipped": f"超过 {MAX_AGE_HOURS} 小时没推出去，不再推"})
                    continue
                chans = [ch for ch in live if saved[ch]["scope"] == "all" or m.get("kind") == "signal"]
                if not chans:
                    self.notices.set_push(m["id"], "none", {})
                    continue
                msg = self._message(m)
                info: dict = {}
                for ch in chans:
                    try:
                        self.send(ch, msg)
                        info[ch] = "ok"
                    except ApiError as e:
                        info[ch] = e.message[:300]
                        log.warning("推送没发出去：%s %s", ch, e.code)
                self.notices.set_push(m["id"], "sent" if "ok" in info.values() else "failed", info)
            return len(pending)

    # ------------------------------------------------------------------ 线程
    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(LOOP_SECONDS)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("推送出错")

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="atlas-push", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
