"""远程插件与收费作品（O3 第 3 批，方案 6.2、13；D28–D30）：本机网关把计算请求附设备令牌转发到市场的 /remote/v1。

- 远程插件：上线的平台插件（D30）。本机只装市场签名的「显示包」（清单 runtime: remote + 前端文件，plugins/manager.py 管），
  图层、列、数据函数、选股器、按用户的任务都在平台上算；接口约定见平台 gateway/remote_routes.py 的文件头；
- 计费在平台（会员免费，D28）：要确认扣费、要购买的返回 402（code=confirm / need_purchase），原样交给前端（前端弹确认框，
  带 confirm=1 再来）；
- 发给平台的只有算这一次要的：股票代码、周期、参数；持仓类插件另发用户同意了的个人字段（权限 read:holdings / read:watchlist，
  安装时逐条同意），插件存储（storage）带快照、改了的随结果交回写进本机——平台算完即丢，不落库；
- 离线：连不上市场时，图层、列、数据函数用最近一次的结果（remote_cache 表，带 stale 和当时的时间），没有就如实报错；
- 收费作品（指标、选股公式）：公式不出平台，K 线也用平台的（不发本机 K 线）；在市场里「添加」的记在账号上，
  本机 remote_works 表留一份（K 线页的指标列表、条件选股的条件列表用）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.parse
from datetime import timedelta

from .errors import ApiError

log = logging.getLogger("atlas_os.remote")

REMOTE = "remote"
OFFLINE = ("market_unreachable", "market_timeout", "market_disconnected", "market_unset", "revoked")   # 这些错误时用最近一次的结果
COMPUTE_TIMEOUT = 150.0          # 图层、列、数据函数、作品指标等平台算完（平台那边最长约 125 秒：清单超时上限 120 秒 + 排队）
CACHE_KEEP_DAYS = 30
CACHE_MAX_ROWS = 20000
ROUND_POLL = 2.0                  # 任务一轮：多久问一次结果（秒）
ROUND_EXTRA = 300                 # 比清单的超时多等这么久（排队）
WORK_KINDS = ("indicator", "screen")
WATCH_FIELDS = ("symbol", "name", "source", "reason", "target_low", "target_high", "trigger_condition", "no_buy_condition",
                "abandon_condition", "abandon_price", "risk_level", "note")


def is_remote(info) -> bool:
    return info is not None and info.raw.get("runtime") == REMOTE


def _h(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def user_data(c, perms: set) -> dict:
    """本机这一个用户的个人数据，按插件权限给（插件任务的 audience 用：本机任务子进程和远程一轮同一份）。
    → {holdings?, watchlist?, account?}；只给 A 股持仓（指数、基金不给）。"""
    u: dict = {}
    if "read:holdings" in perms:
        rows = c.execute("""SELECT h.symbol, s.name, coalesce(s.kind, 'stock') AS kind, h.cost, h.shares, h.buy_date
                            FROM holdings h LEFT JOIN securities s ON s.symbol = h.symbol
                            ORDER BY h.pos, h.created_at, h.id""").fetchall()
        u["holdings"] = [{k: (float(r[k]) if k in ("cost", "shares") and r[k] is not None else r[k]) for k in r.keys()}
                         for r in rows if r["kind"] == "stock"]
    if "read:watchlist" in perms:
        rows = c.execute("""SELECT w.*, s.name FROM watchlist w LEFT JOIN securities s ON s.symbol = w.symbol
                            ORDER BY w.pos, w.created_at, w.id""").fetchall()
        u["watchlist"] = [{k: r[k] for k in WATCH_FIELDS} for r in rows]
    if {"read:holdings", "read:watchlist"} & perms:
        m = c.execute("SELECT total_asset, cash FROM portfolio_meta WHERE id=1").fetchone()
        u["account"] = {"total_asset": float(m["total_asset"]) if m and m["total_asset"] is not None else None,
                        "cash": float(m["cash"]) if m and m["cash"] is not None else None}
    return u


def align_work(out: dict, ts: list) -> dict:
    """收费指标作品的结果（按平台那段 K 线，out["t"] 是每根的时间）→ 按时间对齐到本机这段 K 线（ts）：
    输出序列按本机根数，对不上的根是空值；画图元素的下标换成本机的，对不上的丢掉。两边最后一根不一样时带 mismatch。"""
    pt = out.pop("t", None)
    if not out.get("ok") or not isinstance(pt, list) or not ts:
        return out
    where = {int(t): i for i, t in enumerate(ts)}
    idx = [where.get(int(t)) for t in pt]
    n = len(ts)

    def series(vals):
        res = [None] * n
        for j, v in enumerate(vals or []):
            if j < len(idx) and idx[j] is not None:
                res[idx[j]] = v
        return res
    out["outputs"] = [{**o, "values": series(o.get("values"))} for o in out.get("outputs") or []]
    out["drawings"] = [{**d, "items": [{**it, "i": idx[it["i"]]} for it in d.get("items") or []
                                       if isinstance(it.get("i"), int) and 0 <= it["i"] < len(idx) and idx[it["i"]] is not None]}
                       for d in out.get("drawings") or []]
    if pt and int(pt[-1]) != int(ts[-1]):
        out["mismatch"] = {"remote": int(pt[-1]), "local": int(ts[-1])}
    return out


class Remote:
    def __init__(self, market, db, plugins, notices, clock, on_notice=None):
        """on_notice()：远程一轮带回了消息（推送线程看有没有新消息）。"""
        self.market, self.db, self.pm, self.notices, self.clock = market, db, plugins, notices, clock
        self.on_notice = on_notice
        self._pruned = 0.0

    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    # ------------------------------------------------------------------ 调市场
    def call(self, method: str, path: str, body=None, timeout: float = 60.0) -> dict:
        try:
            return self.market.request(method, path, body, timeout=timeout)
        except ApiError as e:
            if e.code in ("market_disconnected", "market_unset"):
                raise ApiError("remote_offline", "远程插件在股海星图平台上计算，要先连接市场（本机设置 → 连接市场）", 409) from None
            raise

    # ------------------------------------------------------------------ 最近一次的结果（离线时用）
    def _cache_get(self, key: str) -> dict | None:
        with self.db.read() as c:
            r = c.execute("SELECT value, saved_at FROM remote_cache WHERE key=?", (key,)).fetchone()
        return {"value": json.loads(r["value"]), "saved_at": r["saved_at"]} if r else None

    def _cache_put(self, key: str, pid: str, value: dict) -> None:
        with self.db.write() as c:
            c.execute("""INSERT INTO remote_cache (key, plugin_id, value, saved_at) VALUES (?,?,?,?)
                         ON CONFLICT (key) DO UPDATE SET value=excluded.value, saved_at=excluded.saved_at""",
                      (key, pid, json.dumps(value, ensure_ascii=False, default=str), self._now()))
        if time.monotonic() - self._pruned > 3600:
            self._pruned = time.monotonic()
            self.prune()

    def prune(self) -> None:
        cut_iso = (self.clock.now() - timedelta(days=CACHE_KEEP_DAYS)).isoformat(timespec="seconds")
        with self.db.write() as c:
            c.execute("DELETE FROM remote_cache WHERE saved_at < ?", (cut_iso,))
            c.execute("""DELETE FROM remote_cache WHERE key IN (SELECT key FROM remote_cache ORDER BY saved_at DESC LIMIT -1 OFFSET ?)""",
                      (CACHE_MAX_ROWS,))

    def forget(self, pid: str) -> None:
        with self.db.write() as c:
            c.execute("DELETE FROM remote_cache WHERE plugin_id=?", (pid,))

    def _cached(self, key: str, pid: str, fn, keep=None) -> dict:
        """调平台；成功的存一份（keep(结果) 为假的不存，例如每只都是「要先购买」的列）。
        连不上（或没连接市场、平台没回复）时用最近一次的，带 stale（当时的时间）和原因。"""
        try:
            out = fn()
        except ApiError as e:
            if e.code in OFFLINE or e.code == "remote_offline":
                hit = self._cache_get(key)
                if hit is not None:
                    return {**hit["value"], "cached": True, "stale": hit["saved_at"], "stale_reason": e.message}
            raise
        if keep is None or keep(out):
            self._cache_put(key, pid, out)
        return out

    # ------------------------------------------------------------------ 图层
    def facts(self, pid: str, period: str, symbol: str, adjust: str, confirm: bool, idem: str) -> dict:
        q = urllib.parse.urlencode({"adjust": adjust, **({"confirm": "1"} if confirm else {}), **({"idem": idem} if idem else {})})
        out = self._cached(f"facts:{pid}:{period}:{symbol}:{adjust}", pid,
                           lambda: self.call("GET", f"/remote/v1/facts/{pid}/{period}/{symbol}?{q}", timeout=COMPUTE_TIMEOUT))
        return {**out, "remote": True}

    # ------------------------------------------------------------------ 列
    def columns(self, pid: str, cid: str, rows: list[dict], options: dict, confirm: bool) -> dict:
        """rows：[{symbol, params}]（params 只有列声明的个人字段，没同意读持仓的是 None）。
        → {column, rows: {代码: {value} | {error}}, need}。连不上又没有上次结果时每只都是错误。"""
        body = {"rows": rows, "options": options, "confirm": bool(confirm)}
        key = f"col:{pid}#{cid}:{_h([rows, options])}"
        try:
            return self._cached(key, pid, lambda: self.call("POST", f"/remote/v1/columns/{pid}/{cid}", body, timeout=COMPUTE_TIMEOUT),
                                keep=lambda o: any("value" in (v or {}) for v in (o.get("rows") or {}).values()))
        except ApiError as e:
            err = {"error": {"code": e.code, "message": e.message}}
            return {"column": None, "rows": {r["symbol"]: err for r in rows}, "need": None, "error": err["error"]}

    # ------------------------------------------------------------------ 数据函数
    def storage_snapshot(self, pid: str) -> dict:
        with self.db.read() as c:
            rows = c.execute("SELECT key, value FROM plugin_storage WHERE plugin_id=?", (pid,)).fetchall()
        return {r["key"]: json.loads(r["value"]) for r in rows}

    def apply_storage(self, pid: str, changes) -> int:
        """平台交回的存储改动（键 → 新值，删掉的是 None）写进本机的插件存储；不合规的跳过（记日志）。"""
        from .plugins.manager import PluginStorage
        if not isinstance(changes, dict) or not changes:
            return 0
        st = PluginStorage(self.db, pid, self.clock)
        n = 0
        for k, v in changes.items():
            try:
                if v is None:
                    st.delete(k)
                else:
                    st.put(k, v)
                n += 1
            except ValueError as e:
                log.warning("远程插件 %s 的存储改动没写进去（%s）：%s", pid, k, e)
        return n

    def data(self, info, spec: dict, params: dict, confirm: bool, idem: str) -> dict:
        pid = info.id
        body: dict = {"params": params, "confirm": bool(confirm), "idem": idem}
        user = bool(spec.get("user"))
        if user and "storage" in set(info.raw.get("permissions") or []):
            body["storage"] = self.storage_snapshot(pid)
        path = f"/remote/v1/data/{pid}/{spec['id']}"
        if user:                                          # 按用户的：存储会变，不用上次的结果冒充
            out = self.call("POST", path, body, timeout=COMPUTE_TIMEOUT)
        else:
            out = self._cached(f"data:{pid}:{spec['id']}:{_h(params)}", pid,
                               lambda: self.call("POST", path, body, timeout=COMPUTE_TIMEOUT))
        changes = out.pop("storage", None)
        if user and not out.get("stale"):
            self.apply_storage(pid, changes)
        return {**out, "remote": True}

    # ------------------------------------------------------------------ 选股器
    @staticmethod
    def scope_body(scope: dict) -> dict:
        """本机的选股范围 → 平台的：都是板块就按板块，有观察池、自建池就发名单（最多 5000 只，多了按全 A 算、回来再按本机范围筛）。"""
        from .screen import BOARDS
        ids = scope.get("ids") or ["all"]
        if all(x in BOARDS for x in ids):
            return {"boards": list(ids)}
        syms = sorted(scope.get("symbols") or ())
        return {"symbols": syms} if 0 < len(syms) <= 5000 else {"boards": ["all"]}

    def screen(self, pid: str, sid: str, params: dict, scope: dict, confirm: bool, idem: str) -> dict:
        return self.call("POST", f"/remote/v1/screen/{pid}/{sid}",
                         {"params": params, "scope": self.scope_body(scope), "confirm": bool(confirm), "idem": idem}, timeout=300)

    # ------------------------------------------------------------------ 按用户的任务：一轮
    def round(self, info, jid: str, trigger: str, rnd: str | None, params: dict, timeout: int) -> dict:
        """在平台上跑一轮（个人数据按权限带上），等结果；消息变成本机消息（按推送渠道推），存储改动写回本机。
        → {ok, error, result, notices: 条数, storage: 条数}。平台出错抛 ApiError。"""
        perms = set(info.raw.get("permissions") or [])
        with self.db.read() as c:
            body: dict = {"trigger": trigger, "params": params, "options": self.pm.options(info.id), **user_data(c, perms)}
        if rnd:
            body["round"] = rnd
        if "storage" in perms:
            body["storage"] = self.storage_snapshot(info.id)
        st = self.call("POST", f"/remote/v1/rounds/{info.id}/{jid}", body)
        rid = str(st.get("id") or "")
        deadline = time.monotonic() + max(60, int(timeout)) + ROUND_EXTRA
        out = st
        while out.get("state") not in ("done", "failed"):
            if time.monotonic() > deadline:
                raise ApiError("timeout", "平台上这一轮超时没有结果", 504)
            time.sleep(ROUND_POLL)
            try:
                out = self.call("GET", f"/remote/v1/rounds/{rid}", timeout=20)
            except ApiError as e:
                if e.code not in ("market_unreachable",):        # 网络抖一下接着等；别的（找不到、授权失效）就是失败
                    raise
        n = 0
        for x in out.get("notices") or []:
            if not isinstance(x, dict) or not x.get("title"):
                continue
            try:
                self.notices.send(info.id, str(x["title"]), list(x.get("lines") or []), footer=str(x.get("footer") or ""),
                                  url=x.get("url"), kind="signal" if x.get("kind") == "signal" else "info",
                                  dedup=x.get("dedup"), tag=x.get("tag"), symbol=x.get("symbol"))
                n += 1
            except Exception:  # noqa: BLE001  一条消息写不进去不影响别的
                log.exception("远程插件 %s 的消息没写进去", info.id)
        changed = self.apply_storage(info.id, out.get("storage")) if "storage" in perms else 0
        try:
            self.call("DELETE", f"/remote/v1/rounds/{rid}", timeout=10)          # 取到了：请平台马上删结果
        except ApiError:
            pass
        if n and self.on_notice is not None:
            try:
                self.on_notice()
            except Exception:  # noqa: BLE001
                pass
        return {"ok": bool(out.get("ok")) and out.get("state") == "done", "error": out.get("error"), "result": out.get("result"),
                "notices": n, "storage": changed}

    # ------------------------------------------------------------------ 价格、购买
    def billing(self, pid: str) -> dict:
        return self.call("GET", f"/market/v1/plugins/{pid}/billing")

    def buy(self, pid: str, days, idem: str) -> dict:
        return self.call("POST", f"/market/v1/plugins/{pid}/buy", {"days": days, "idem": idem})

    def prefs(self, pid: str, auto, daily_cap) -> dict:
        return self.call("POST", f"/market/v1/plugins/{pid}/billing-prefs", {"auto": auto, "daily_cap": daily_cap})

    # ------------------------------------------------------------------ 收费作品
    def add_work(self, wid: int, on: bool) -> dict:
        """在市场里添加 / 移除收费作品（记在账号上），本机 remote_works 跟着改。"""
        if not on:
            out = self.call("DELETE", f"/market/v1/works/{int(wid)}/add")
            with self.db.write() as c:
                c.execute("DELETE FROM remote_works WHERE work_id=?", (int(wid),))
            return {**out, "added": False}
        d = self.call("GET", f"/market/v1/works/{int(wid)}")
        if d.get("delivery") != "remote" or d.get("kind") not in WORK_KINDS:
            raise ApiError("bad_value", "这个作品不是收费的指标或选股公式（免费分享的直接下载）", 400)
        out = self.call("POST", f"/market/v1/works/{int(wid)}/add", {})
        self._keep_work(d)
        return {**out, "added": True}

    def _keep_work(self, d: dict) -> None:
        mine = (d.get("billing") or {}).get("mode") == "author"
        with self.db.write() as c:
            c.execute("""INSERT INTO remote_works (work_id, plugin_id, kind, name, pane, params, author, version, mine, added_at)
                         VALUES (?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT (work_id) DO UPDATE SET plugin_id=excluded.plugin_id, kind=excluded.kind, name=excluded.name,
                             pane=excluded.pane, params=excluded.params, author=excluded.author, version=excluded.version""",
                      (int(d["work_id"]), str(d.get("plugin_id") or ""), d["kind"], str(d.get("name") or ""), d.get("pane"),
                       json.dumps(d.get("params") or [], ensure_ascii=False), d.get("author"), d.get("version"), 1 if mine else 0,
                       self._now()))

    def sync_works(self, items: list[dict]) -> None:
        """市场目录里的收费作品（带 added）→ 本机 remote_works：账号上移除了的删掉，添加了本机没有的补上。"""
        added = {int(x["work_id"]) for x in items if x.get("type") == "work" and x.get("delivery") == "remote" and x.get("added")}
        known = {int(x["work_id"]) for x in items if x.get("type") == "work" and x.get("delivery") == "remote"}
        with self.db.read() as c:
            have = {int(r["work_id"]) for r in c.execute("SELECT work_id FROM remote_works")}
        gone = (have & known) - added
        if gone:
            with self.db.write() as c:
                c.executemany("DELETE FROM remote_works WHERE work_id=?", [(w,) for w in gone])
        for w in sorted(added - have):
            try:
                self._keep_work(self.call("GET", f"/market/v1/works/{w}"))
            except ApiError as e:
                log.info("收费作品 %s 没补上：%s", w, e.message)

    def works(self, kind: str | None = None) -> list[dict]:
        with self.db.read() as c:
            rows = c.execute("SELECT * FROM remote_works WHERE (? IS NULL OR kind=?) ORDER BY added_at, work_id", (kind, kind)).fetchall()
        return [{"work_id": r["work_id"], "plugin_id": r["plugin_id"], "kind": r["kind"], "name": r["name"], "pane": r["pane"],
                 "params": json.loads(r["params"] or "[]"), "author": r["author"], "version": r["version"], "mine": bool(r["mine"]),
                 "price_text": "自己的作品" if r["mine"] else "按作品定价计费（会员免费）"} for r in rows]

    def work(self, wid: int) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM remote_works WHERE work_id=?", (int(wid),)).fetchone()
        if r is None:
            raise ApiError("not_found", "没有添加这个作品（在市场里添加）", 404)
        return dict(r)

    def work_run(self, wid: int, symbol: str, period: str, values: dict, confirm: bool, idem: str) -> dict:
        self.work(wid)
        return self.call("POST", f"/remote/v1/works/{int(wid)}/run",
                         {"symbol": symbol, "period": period, "values": values, "confirm": bool(confirm), "idem": idem},
                         timeout=COMPUTE_TIMEOUT)

    def work_screen(self, wid: int, params: dict, scope: dict, confirm: bool, idem: str) -> dict:
        self.work(wid)
        return self.call("POST", f"/remote/v1/works/{int(wid)}/screen",
                         {"params": params, "scope": self.scope_body(scope), "confirm": bool(confirm), "idem": idem}, timeout=300)
