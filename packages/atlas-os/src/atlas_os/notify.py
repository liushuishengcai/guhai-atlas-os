"""站内消息（顶栏铃铛）：插件的定时任务和本机自己发的消息。

拷自平台 atlas_platform/notify/service.py（提交 2d95cad）的规则，改成 SQLite、单用户：
- 去重：同一来源、同一去重键只发一次（例如同一个卖点只提醒一次）；
- 限频：同一来源每天（北京时间）最多 MAX_PER_DAY 条，超过的不发（记一条警告），防止插件刷屏；
- 风险提示：`risk_level: signal` 的插件发的消息，末尾自动附一行风险提示，插件去不掉；
- 类别 tag（1～4 个字，如「卖点」「买点」）、股票 symbol（消息只涉及一只股票时）同平台；
- 推送：这里只存站内，push_state 留给推送（plugins/push.py）：pending 的交给开着的推送渠道，发完写回结果；
- 保留：已读的 90 天后清掉，未读的 180 天后清掉。
时间一律北京时间（MarketClock）。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta

from atlas_core.clock import MarketClock

from .db import Database

log = logging.getLogger("atlas_os.notify")

SYMBOL = re.compile(r"^(sh|sz|bj)\d{6}$")
MAX_TAG = 4
RISK_LINE = "以上内容由插件按规则自动计算，仅供参考，不构成投资建议；据此操作风险自担。"
MAX_PER_DAY = 200
MAX_LINES = 50
MAX_LINE = 300
LOCAL = "local"


class NotifyError(ValueError):
    pass


def _row(r) -> dict:
    d = dict(r)
    d["lines"] = json.loads(d["lines"] or "[]")
    d.pop("dedup", None)
    d.pop("push_info", None)
    return d


class Notices:
    def __init__(self, db: Database, clock: MarketClock | None = None):
        self.db = db
        self.clock = clock or MarketClock()
        self.on_new = None                 # 有新消息时调（推送线程用来立刻醒过来）

    def send(self, source: str, title: str, lines=(), *, footer: str = "", url: str | None = None, kind: str = "info",
             dedup: str | None = None, tag: str | None = None, symbol: str | None = None,
             risk: str | None = None) -> int | None:
        """发一条；返回消息 id，重复（同一去重键）或超过当天限额返回 None。
        risk：信号类消息末尾的风险提示，默认是插件的（RISK_LINE）；订阅的策略信号用它自己的（signals.py，O4）。"""
        tag = str(tag).strip() if tag is not None else None
        if tag is not None and not (0 < len(tag) <= MAX_TAG):
            raise NotifyError(f"类别 tag 要 1～{MAX_TAG} 个字")
        if symbol is not None and not (isinstance(symbol, str) and SYMBOL.match(symbol)):
            raise NotifyError("股票代码要像 sh600519 这样")
        title = str(title or "").strip()[:80]
        if not title:
            raise NotifyError("消息要有标题")
        if isinstance(lines, str):
            lines = [lines]
        lines = [str(x)[:MAX_LINE] for x in list(lines or ())[:MAX_LINES]]
        if url is not None and not (isinstance(url, str) and url.startswith("/#/") and len(url) <= 200):
            raise NotifyError("链接只能是站内页面（/#/…）")
        if kind not in ("info", "signal", "account"):
            raise NotifyError("kind 只能是 info / signal / account")
        risk = (str(risk)[:200] if risk else RISK_LINE) if kind == "signal" else ""
        now = self.clock.now()
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self.db.write() as c:
            n = c.execute("SELECT count(*) FROM notifications WHERE source=? AND created_at >= ?", (source, day0)).fetchone()[0]
            if n >= MAX_PER_DAY:
                log.warning("消息超过当天限额，不发：来源 %s", source)
                return None
            cur = c.execute("""INSERT OR IGNORE INTO notifications (source, kind, title, lines, footer, risk, url, dedup, tag, symbol,
                                                                   created_at)
                               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            (source, kind, title, json.dumps(lines, ensure_ascii=False), str(footer or "")[:300], risk, url,
                             str(dedup)[:200] if dedup else None, tag, symbol, now.isoformat(timespec="seconds")))
            nid = cur.lastrowid if cur.rowcount else None
        if nid is not None and self.on_new is not None:
            try:
                self.on_new()
            except Exception:  # noqa: BLE001
                pass
        return nid

    def list(self, before: int | None = None, limit: int = 30) -> dict:
        limit = max(1, min(int(limit or 30), 100))
        with self.db.read() as c:
            rows = c.execute("""SELECT id, source, kind, title, lines, footer, risk, url, tag, symbol, created_at, read_at
                                FROM notifications WHERE (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?""",
                             (before, before, limit)).fetchall()
            unread = c.execute("SELECT count(*) FROM notifications WHERE read_at IS NULL").fetchone()[0]
        return {"items": [_row(r) for r in rows], "unread": int(unread), "more": len(rows) == limit}

    def unread(self) -> int:
        with self.db.read() as c:
            return int(c.execute("SELECT count(*) FROM notifications WHERE read_at IS NULL").fetchone()[0])

    def mark_read(self, ids=None) -> int:
        """标已读：ids 为空表示全部。返回标了几条。"""
        at = self.clock.now().isoformat(timespec="seconds")
        with self.db.write() as c:
            if ids:
                ids = [int(x) for x in ids][:500]
                cur = c.execute(f"UPDATE notifications SET read_at=? WHERE read_at IS NULL AND id IN ({','.join('?' * len(ids))})",
                                (at, *ids))
            else:
                cur = c.execute("UPDATE notifications SET read_at=? WHERE read_at IS NULL", (at,))
            return cur.rowcount

    def prune(self) -> int:
        now = self.clock.now()
        with self.db.write() as c:
            cur = c.execute("DELETE FROM notifications WHERE (read_at IS NOT NULL AND read_at < ?) OR created_at < ?",
                            ((now - timedelta(days=90)).isoformat(), (now - timedelta(days=180)).isoformat()))
            return cur.rowcount

    # ------------------------------------------------------------------ 推送用
    def pending(self, limit: int = 20) -> list[dict]:
        with self.db.read() as c:
            rows = c.execute("""SELECT id, source, kind, title, lines, footer, risk, url, tag, symbol, created_at, read_at
                                FROM notifications WHERE push_state='pending' ORDER BY id LIMIT ?""", (limit,)).fetchall()
        return [_row(r) for r in rows]

    def set_push(self, nid: int, state: str, info: dict | None = None) -> None:
        with self.db.write() as c:
            c.execute("UPDATE notifications SET push_state=?, push_info=? WHERE id=?",
                      (state, json.dumps(info or {}, ensure_ascii=False), int(nid)))
