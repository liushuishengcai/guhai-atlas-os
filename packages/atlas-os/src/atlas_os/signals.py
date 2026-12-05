"""订阅股海星图市场上的策略、接收调仓信号（O4 第 2 批；方案 6.3；平台 /signals/v1，设备权限 market，付积分订阅还要 buy）。

- 订阅、账本、战绩的规则和网页版完全相同（每个上架策略一本统一的模拟账，交易日 14:30 按定格价先卖后买，14:40 前推进）；
  订阅（盘中推送）按天付积分，会员也要付，积分全给作者；花积分前本机先弹确认框、带幂等键（方案 5.3 第 5 条）；
- 拉信号（2026-12-05 定：按时段轮询，不用 SSE 长连接）：交易日 14:29–14:55 每 20 秒、16:45–17:15 每分钟（盘中没算成、收盘后补算的），
  其余时间每 10 分钟；周末每 30 分钟。带上每个策略看到的最后一天（表 `signal_seen`，按这次连接的设备号分开记：换账号、重新连接各记各的），
  平台只给比它新的——断线、关机后再拉就补上；
- 今天的调仓（有成交）变成本机消息（来源 market，类别「调仓」，按推送渠道推），文字和平台站内消息一样，末尾附策略信号的风险提示；
  以前的日子只记下看到哪天、不发消息（关机错过的在「我的订阅」里看）；
- 平台照旧按用户在平台上设的推送渠道推（群机器人、浏览器推送）：两边配了同一个机器人会收到两遍，在「我的订阅」里说明。
"""
from __future__ import annotations

import logging
import threading

from atlas_core.clock import MarketClock

from .db import Database
from .errors import ApiError

log = logging.getLogger("atlas_os.signals")

SOURCE = "market"
RISK = "以上是策略按规则在虚拟资金上模拟的调仓，仅供参考，不构成投资建议；不连券商、不代客下单，据此操作风险自担。"
WINDOWS = ((("14:29", "14:55"), 20), (("16:45", "17:15"), 60))
IDLE, WEEKEND = 600, 1800
FIRST = 30


class Signals:
    def __init__(self, market, db: Database, notices, clock: MarketClock | None = None, on_notice=None):
        self.market, self.db, self.notices = market, db, notices
        self.clock = clock or MarketClock()
        self.on_notice = on_notice
        self.last: dict = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 订阅、账本（转发）
    def subs(self) -> dict:
        out = self.market.request("GET", "/signals/v1/subs")
        seen = self._seen(self.market.device_id())
        for it in out.get("items") or []:
            it["seen_day"] = seen.get(int(it["work_id"]))
        out["last_poll"] = self.last
        return out

    def sub_state(self, wid) -> dict:
        return self.market.request("GET", f"/signals/v1/works/{int(wid)}/sub")

    def set_sub(self, wid, body: dict) -> dict:
        b = {k: body[k] for k in ("on", "days", "auto_renew", "idem") if k in body}
        return self.market.request("POST", f"/signals/v1/works/{int(wid)}/sub", b)

    def book(self, wid) -> dict:
        return self.market.request("GET", f"/signals/v1/works/{int(wid)}/book")

    def record(self, wid, seg: str | None = None) -> dict:
        q = "?seg=backtest" if seg == "backtest" else ""
        return self.market.request("GET", f"/signals/v1/works/{int(wid)}/record{q}", timeout=60.0)

    # ------------------------------------------------------------------ 拉信号
    def _seen(self, owner: str) -> dict[int, int]:
        with self.db.read() as c:
            return {r["work_id"]: r["day"] for r in c.execute("SELECT work_id, day FROM signal_seen WHERE owner=?", (owner,)).fetchall()}

    def poll(self) -> dict:
        """拉一次：新的调仓变成本机消息。→ {items, sent}"""
        with self._lock:
            owner = self.market.device_id()
            seen = self._seen(owner)
            since = ",".join(f"{w}:{d}" for w, d in sorted(seen.items()))
            out = self.market.request("GET", "/signals/v1/feed" + (f"?since={since}" if since else ""))
            today = int(self.clock.now().strftime("%Y%m%d"))
            sent = 0
            now = self.clock.now().isoformat(timespec="seconds")
            for it in out.get("items") or []:
                wid, day = int(it["work_id"]), int(it["day"])
                if day <= seen.get(wid, 0):
                    continue
                if day == today and it.get("trades"):
                    try:
                        if self.notices.send(SOURCE, str(it.get("title") or "策略调仓"), it.get("lines") or [],
                                             url=f"/#/strategies?tab=subs&work={wid}", kind="signal", dedup=f"sig:{owner}:{wid}:{day}",
                                             tag="调仓", risk=RISK):
                            sent += 1
                    except Exception:  # noqa: BLE001  一条消息发不出不影响记下看到哪天
                        log.exception("策略调仓消息没发出去")
                with self.db.write() as c:
                    c.execute("""INSERT INTO signal_seen (owner, work_id, day, seen_at) VALUES (?,?,?,?)
                                 ON CONFLICT (owner, work_id) DO UPDATE SET day=excluded.day, seen_at=excluded.seen_at""", (owner, wid, day, now))
            self.last = {"at": now, "items": len(out.get("items") or []), "sent": sent}
        if sent and self.on_notice:
            try:
                self.on_notice()
            except Exception:  # noqa: BLE001
                pass
        return {"items": out.get("items") or [], "sent": sent}

    def wait_seconds(self) -> int:
        now = self.clock.now()
        if now.weekday() >= 5:
            return WEEKEND
        hm = now.strftime("%H:%M")
        for (a, b), every in WINDOWS:
            if a <= hm < b:
                return every
        return IDLE

    # ------------------------------------------------------------------ 后台
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="market-signals", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        wait = FIRST
        while not self._stop.wait(wait):
            wait = self.wait_seconds()
            if not self.market.connected():
                continue
            try:
                self.poll()
            except ApiError as e:
                self.last = {"at": self.clock.now().isoformat(timespec="seconds"), "error": e.message}
                log.info("策略信号这次没拉到：%s %s", e.code, e.message)
            except Exception:  # noqa: BLE001
                log.exception("拉策略信号出错")

    def stop(self) -> None:
        self._stop.set()
