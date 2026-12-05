"""交易管理（单用户版，对应平台 atlas_platform/portfolio/service.py）：股票搜索、持仓、台账、观察池、自建股票池、笔记。

和平台的差别只在「单用户、SQLite」：
- 没有 user_id，也没有账号容量和加油包；为了界面不被拖垮，留一个很宽的本机上限（LIMITS）；
- 返回的字段名、形状和平台一样（前端共用）；
- 持仓每次增、改、删、卖，在同一个事务里追加台账；台账只追加（数据库触发器保证）；
- 股票必须在证券表里查得到才能加；卖出只记账，系统不下单。
"""
from __future__ import annotations

import json
import math
from datetime import date
from decimal import Decimal

from atlas_core.clock import MarketClock

from .db import Database
from .errors import ApiError

HOLDING_FIELDS = ("cost", "shares", "buy_date", "note")
WATCH_FIELDS = ("source", "reason", "target_low", "target_high", "trigger_condition", "no_buy_condition",
                "abandon_condition", "abandon_price", "risk_level", "note")
NUM_FIELDS = {"cost", "shares", "target_low", "target_high", "abandon_price", "total_asset", "cash"}
DEC_COLS = NUM_FIELDS                                       # 库里存十进制字符串的列
LIMITS = {"holdings": 1000, "watchlist": 2000, "pools": 100, "pool_size": 6000}
STOCK_NOTE_MAX = 10000
DIARY_MAX = 5000


def _num(k: str, v, lo: float = 0.0, hi: float = 1e12):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ApiError("bad_value", f"{k} 要是数字")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ApiError("bad_value", f"{k} 要是数字") from None
    if not math.isfinite(f) or not lo <= f <= hi:
        raise ApiError("bad_value", f"{k} 超出范围")
    return Decimal(str(round(f, 4)))


def _positive(label: str, v, hi: float = 1e9) -> Decimal:
    if v is None or v == "" or isinstance(v, bool):
        raise ApiError("bad_value", f"{label}不能为空")
    out = _num(label, v, 0, hi)
    if out <= 0:
        raise ApiError("bad_value", f"{label}要大于 0")
    return out


def _shares(label: str, v) -> Decimal:
    if v is None or v == "" or isinstance(v, bool):
        raise ApiError("bad_value", f"{label}不能为空")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ApiError("bad_value", f"{label}要是数字") from None
    if not math.isfinite(f) or f != int(f) or not 0 < f <= 1e10:
        raise ApiError("bad_value", f"{label}要是大于 0 的整数")
    return Decimal(int(f))


def _text(k: str, v, n: int = 500) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ApiError("bad_value", f"{k} 要是文字")
    if len(v) > n:
        raise ApiError("bad_value", f"{k} 最多 {n} 个字")
    return v.strip()


def _db(v):
    """写库：Decimal → 字符串（不丢精度）。"""
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    if isinstance(v, date):
        return v.isoformat()
    return v


def _out(row) -> dict:
    """读库：十进制字符串 → 数字（JSON 里给 float，和平台一致）；JSON 列解开。"""
    d = dict(row)
    for k, v in d.items():
        if k in DEC_COLS and v is not None:
            d[k] = float(Decimal(v))
        elif k in ("patch", "state") and isinstance(v, str):
            d[k] = json.loads(v)
        elif k == "is_st":
            d[k] = bool(v)
    return d


_NOTE_COLS = """(SELECT count(*) FROM stock_notes x WHERE x.symbol = {a}.symbol AND x.deleted_at IS NULL) AS note_count,
                (SELECT content FROM stock_notes x WHERE x.symbol = {a}.symbol AND x.deleted_at IS NULL ORDER BY id DESC LIMIT 1) AS note_latest,
                (SELECT max(created_at) FROM stock_notes x WHERE x.symbol = {a}.symbol AND x.deleted_at IS NULL) AS note_latest_at"""


def _with_notes(row) -> dict:
    d = _out(row)
    latest = d.pop("note_latest", None)
    at = d.pop("note_latest_at", None)
    d["notes"] = {"count": int(d.pop("note_count", 0) or 0),
                  "latest": {"content": latest, "created_at": at} if latest is not None else None}
    return d


class Portfolio:
    def __init__(self, db: Database, clock: MarketClock | None = None):
        self.db = db
        self.clock = clock or MarketClock()

    def now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    # ------------------------------------------------------------------ 证券
    def search(self, q: str, limit=20) -> list[dict]:
        q = "".join((q or "").split()).lower()
        if not q:
            return []
        limit = max(1, min(int(limit), 50))
        with self.db.read() as c:
            rows = c.execute("""
                SELECT symbol, code, name, kind, industry, is_st, status FROM securities
                WHERE symbol = :q OR code LIKE :p OR lower(name) LIKE :n
                ORDER BY (code = :q OR symbol = :q) DESC, (status = 'active') DESC, (kind = 'stock') DESC, code
                LIMIT :l""", {"q": q, "p": q + "%", "n": "%" + q + "%", "l": limit}).fetchall()
        return [_out(r) for r in rows]

    def resolve(self, c, symbol: str) -> dict:
        s = (symbol or "").strip().lower() if isinstance(symbol, str) else ""
        row = c.execute("SELECT symbol, name, kind, industry, status FROM securities WHERE symbol=?", (s,)).fetchone()
        if not row and len(s) == 6 and s.isdigit():          # 只给了 6 位代码：唯一匹配才认
            rows = c.execute("SELECT symbol, name, kind, industry, status FROM securities WHERE code=? AND kind='stock'",
                             (s,)).fetchall()
            row = rows[0] if len(rows) == 1 else None
        if not row:
            raise ApiError("unknown_symbol", f"没有这只证券：{symbol}", 404)
        return dict(row)

    def names(self, symbols) -> dict[str, str]:
        """{symbol: 名称}；查不到的不出现。"""
        syms = [s for s in symbols if isinstance(s, str)][:500]
        if not syms:
            return {}
        with self.db.read() as c:
            rows = c.execute(f"SELECT symbol, name FROM securities WHERE symbol IN ({','.join('?' * len(syms))})",
                             syms).fetchall()
        return {r[0]: r[1] for r in rows}

    def security(self, symbol: str) -> dict | None:
        """一只证券的名称、类别、行业、状态（通达信启动接口用）；没有返回 None。"""
        with self.db.read() as c:
            r = c.execute("SELECT name, kind, industry, status FROM securities WHERE symbol=?", (symbol,)).fetchone()
        return dict(r) if r else None

    def securities_count(self) -> int:
        with self.db.read() as c:
            return c.execute("SELECT count(*) FROM securities").fetchone()[0]

    def replace_securities(self, rows: list[dict]) -> int:
        """整表替换证券表（每日建库时从通达信本地文件读出的清单）。空清单不替换（防止读坏了把表清空）。"""
        if not rows:
            raise ApiError("empty", "证券清单是空的，没有替换", 409)
        now = self.now()
        with self.db.write() as c:
            c.execute("DELETE FROM securities")
            c.executemany("""INSERT INTO securities (symbol, code, name, kind, industry, is_st, status, list_date, updated_at)
                             VALUES (:symbol, :code, :name, :kind, :industry, :is_st, :status, :list_date, :now)""",
                          [{"industry": "", "is_st": 0, "status": "active", "list_date": None, **r, "now": now} for r in rows])
        return len(rows)

    # ------------------------------------------------------------------ 持仓
    def holdings(self) -> dict:
        with self.db.read() as c:
            rows = c.execute(f"""SELECT h.symbol, s.name, s.industry, s.kind, s.status, h.cost, h.shares, h.buy_date, h.note,
                                        h.pos, h.created_at, h.updated_at, {_NOTE_COLS.format(a='h')}
                                 FROM holdings h LEFT JOIN securities s ON s.symbol = h.symbol
                                 ORDER BY h.pos, h.created_at, h.id""").fetchall()
            meta = c.execute("SELECT total_asset, cash, updated_at FROM portfolio_meta WHERE id=1").fetchone()
        return {"holdings": [_with_notes(r) for r in rows], "meta": _out(meta) if meta else None,
                "capacity": LIMITS["holdings"]}

    def _log(self, c, symbol: str, action: str, patch: dict, state: dict | None, note: str = ""):
        c.execute("INSERT INTO holding_log (symbol, action, patch, state, note, at) VALUES (?,?,?,?,?,?)",
                  (symbol, action, json.dumps(patch, ensure_ascii=False),
                   json.dumps(state, ensure_ascii=False) if state is not None else None, note, self.now()))

    def _holding_values(self, body: dict, partial: bool) -> dict:
        vals = {}
        for k in HOLDING_FIELDS:
            if k not in body:
                continue
            v = body[k]
            if k == "cost":
                v = _positive("成本价", v)
            elif k == "shares":
                v = _shares("股数", v)
            elif k == "buy_date":
                try:
                    v = date.fromisoformat(v) if v else None
                except (TypeError, ValueError):
                    raise ApiError("bad_value", "买入日期格式要是 YYYY-MM-DD") from None
            else:
                v = _text(k, v)
            vals[k] = v
        if not partial and not {"cost", "shares"} <= set(vals):
            raise ApiError("bad_value", "成本价和股数都要填")
        return vals

    def _holding(self, c, symbol: str):
        r = c.execute("SELECT symbol, cost, shares, buy_date, note FROM holdings WHERE symbol=?", (symbol,)).fetchone()
        return _out(r) if r else None

    def add_holding(self, body: dict) -> dict:
        vals = self._holding_values(body or {}, partial=False)
        with self.db.write() as c:
            sec = self.resolve(c, (body or {}).get("symbol", ""))
            if c.execute("SELECT 1 FROM holdings WHERE symbol=?", (sec["symbol"],)).fetchone():
                raise ApiError("exists", f"{sec['name']} 已经在持仓里了，请直接修改", 409)
            n = c.execute("SELECT count(*) FROM holdings").fetchone()[0]
            if n >= LIMITS["holdings"]:
                raise ApiError("capacity", f"持仓最多 {LIMITS['holdings']} 只", 409, capacity=LIMITS["holdings"])
            now = self.now()
            c.execute("""INSERT INTO holdings (symbol, cost, shares, buy_date, note, pos, created_at, updated_at)
                         VALUES (?,?,?,?,?, (SELECT coalesce(max(pos), 0) + 1 FROM holdings), ?, ?)""",
                      (sec["symbol"], _db(vals["cost"]), _db(vals["shares"]), _db(vals.get("buy_date")),
                       vals.get("note", ""), now, now))
            state = self._holding(c, sec["symbol"])
            self._log(c, sec["symbol"], "add", state, state)
        return {**state, "name": sec["name"]}

    def update_holding(self, symbol: str, body: dict) -> dict:
        vals = self._holding_values(body or {}, partial=True)
        if not vals:
            raise ApiError("bad_value", "没有要改的内容")
        with self.db.write() as c:
            old = self._holding(c, symbol)
            if not old:
                raise ApiError("not_found", "持仓里没有这只股票", 404)
            sets = ", ".join(f"{k}=?" for k in vals)
            c.execute(f"UPDATE holdings SET {sets}, updated_at=? WHERE symbol=?",
                      (*(_db(v) for v in vals.values()), self.now(), symbol))
            row = self._holding(c, symbol)
            patch = {k: {"from": old[k], "to": row[k]} for k in vals if old[k] != row[k]}
            if patch:
                self._log(c, symbol, "edit", patch, row)
        return row

    def remove_holding(self, symbol: str, note: str = "") -> None:
        with self.db.write() as c:
            old = self._holding(c, symbol)
            if not old:
                raise ApiError("not_found", "持仓里没有这只股票", 404)
            c.execute("DELETE FROM holdings WHERE symbol=?", (symbol,))
            self._log(c, symbol, "remove", old, None, _text("note", note))

    def sell_holding(self, symbol: str, body: dict) -> dict:
        """卖出（只记账）：部分卖出减股数，全部卖出移出持仓；台账追加一条 sell。
        利润率 = (卖出价 − 成本) / 成本；盈亏金额 = (卖出价 − 成本) × 卖出股数（不含手续费、税）。"""
        body = body or {}
        price = _positive("卖出价格", body.get("price"))
        note = _text("备注", body.get("note"), 80)
        today = self.clock.today()
        try:
            day = date.fromisoformat(body["date"]) if body.get("date") else today
        except (TypeError, ValueError):
            raise ApiError("bad_value", "卖出日期格式要是 YYYY-MM-DD") from None
        if not date(2000, 1, 1) <= day <= today:
            raise ApiError("bad_value", "卖出日期不能晚于今天")
        with self.db.write() as c:
            old = c.execute("SELECT cost, shares FROM holdings WHERE symbol=?", (symbol,)).fetchone()
            if not old:
                raise ApiError("not_found", "持仓里没有这只股票", 404)
            held, cost = Decimal(old["shares"]), Decimal(old["cost"])
            qty = held if body.get("shares") in (None, "") else _shares("卖出股数", body.get("shares"))
            if qty > held:
                raise ApiError("bad_value", f"卖出股数不能超过持有的 {held.normalize():f} 股")
            pnl = (price - cost) * qty
            pct = (price - cost) / cost if cost > 0 else None
            left = held - qty
            if left > 0:
                c.execute("UPDATE holdings SET shares=?, updated_at=? WHERE symbol=?", (_db(left), self.now(), symbol))
                state = self._holding(c, symbol)
            else:
                c.execute("DELETE FROM holdings WHERE symbol=?", (symbol,))
                state = None
            patch = {"price": float(price), "shares": float(qty), "date": day.isoformat(), "cost": float(cost),
                     "held": float(held), "left": float(left),
                     "profit_pct": round(float(pct), 6) if pct is not None else None,
                     "pnl": round(float(pnl), 2), "all": left <= 0}
            self._log(c, symbol, "sell", patch, state, note)
        return {**patch, "symbol": symbol, "removed": state is None, "holding": state}

    def _reorder(self, table: str, symbols) -> list[str]:
        if not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols) or len(symbols) > 6000:
            raise ApiError("bad_value", "symbols 要是代码列表")
        want = [s.strip().lower() for s in symbols]
        if len(set(want)) != len(want):
            raise ApiError("bad_value", "顺序里有重复的股票")
        with self.db.write() as c:
            have = {r[0] for r in c.execute(f"SELECT symbol FROM {table}")}
            if set(want) != have:
                raise ApiError("changed", "列表已经变了，请刷新后再排", 409)
            c.executemany(f"UPDATE {table} SET pos=? WHERE symbol=?", [(i + 1, s) for i, s in enumerate(want)])
        return want

    def reorder_holdings(self, symbols) -> list[str]:
        return self._reorder("holdings", symbols)

    def reorder_watch(self, symbols) -> list[str]:
        return self._reorder("watchlist", symbols)

    def set_meta(self, body: dict) -> dict:
        body = body or {}
        ta = _num("total_asset", body.get("total_asset"), 0, 1e12)
        cash = _num("cash", body.get("cash"), 0, 1e12)
        with self.db.write() as c:
            c.execute("""INSERT INTO portfolio_meta (id, total_asset, cash, updated_at) VALUES (1, ?, ?, ?)
                         ON CONFLICT (id) DO UPDATE SET total_asset=excluded.total_asset, cash=excluded.cash,
                           updated_at=excluded.updated_at""", (_db(ta), _db(cash), self.now()))
            row = c.execute("SELECT total_asset, cash, updated_at FROM portfolio_meta WHERE id=1").fetchone()
        return _out(row)

    # ------------------------------------------------------------------ 台账
    def add_note(self, symbol: str, note: str) -> None:
        note = _text("note", note, 2000)
        if not note:
            raise ApiError("bad_value", "记录内容不能为空")
        with self.db.write() as c:
            sec = self.resolve(c, symbol)
            self._log(c, sec["symbol"], "note", {}, None, note)

    def log(self, symbol: str | None = None, limit=200) -> list[dict]:
        limit = max(1, min(int(limit), 1000))
        sql = """SELECT l.id, l.symbol, s.name, l.action, l.patch, l.state, l.note, l.at FROM holding_log l
                 LEFT JOIN securities s ON s.symbol=l.symbol {w} ORDER BY l.id DESC LIMIT ?"""
        with self.db.read() as c:
            if symbol:
                rows = c.execute(sql.format(w="WHERE l.symbol=?"), (symbol, limit)).fetchall()
            else:
                rows = c.execute(sql.format(w=""), (limit,)).fetchall()
        return [_out(r) for r in rows]

    # ------------------------------------------------------------------ 个股复盘笔记
    def stock_notes(self, symbol: str, limit=100) -> list[dict]:
        s = (symbol or "").strip().lower()
        if not s:
            raise ApiError("bad_value", "要给 symbol")
        limit = max(1, min(int(limit), 100))
        with self.db.read() as c:
            rows = c.execute("""SELECT id, symbol, content, created_at FROM stock_notes
                                WHERE symbol=? AND deleted_at IS NULL ORDER BY id DESC LIMIT ?""", (s, limit)).fetchall()
        return [dict(r) for r in rows]

    def add_stock_note(self, symbol: str, content) -> dict:
        text = _text("笔记", content, 1000)
        if not text:
            raise ApiError("bad_value", "笔记不能为空")
        with self.db.write() as c:
            sec = self.resolve(c, symbol)
            n = c.execute("SELECT count(*) FROM stock_notes WHERE deleted_at IS NULL").fetchone()[0]
            if n >= STOCK_NOTE_MAX:
                raise ApiError("capacity", f"复盘笔记最多留 {STOCK_NOTE_MAX} 条，先删掉一些", 409)
            cur = c.execute("INSERT INTO stock_notes (symbol, content, created_at) VALUES (?,?,?)",
                            (sec["symbol"], text, self.now()))
            r = c.execute("SELECT id, symbol, content, created_at FROM stock_notes WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(r)

    def delete_stock_note(self, nid) -> None:
        with self.db.write() as c:
            n = c.execute("UPDATE stock_notes SET deleted_at=? WHERE id=? AND deleted_at IS NULL",
                          (self.now(), int(nid))).rowcount
        if not n:
            raise ApiError("not_found", "笔记不存在或已经删除", 404)

    # ------------------------------------------------------------------ 择时日记
    def diary(self, limit=30) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        with self.db.read() as c:
            rows = c.execute("""SELECT id, day, body, created_at FROM timing_notes WHERE deleted_at IS NULL
                                ORDER BY day DESC, id DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def add_diary(self, day, body) -> dict:
        try:
            d = date.fromisoformat(str(day or "")[:10])
        except ValueError:
            raise ApiError("bad_value", "日期要像 2026-11-26 这样") from None
        if not date(2000, 1, 1) <= d <= date.fromordinal(self.clock.today().toordinal() + 1):
            raise ApiError("bad_value", "日期超出范围")
        text = _text("笔记", body, 200)
        if not text:
            raise ApiError("bad_value", "笔记不能为空")
        with self.db.write() as c:
            n = c.execute("SELECT count(*) FROM timing_notes WHERE deleted_at IS NULL").fetchone()[0]
            if n >= DIARY_MAX:
                raise ApiError("capacity", f"择时笔记最多留 {DIARY_MAX} 条，先删掉一些", 409)
            cur = c.execute("INSERT INTO timing_notes (day, body, created_at) VALUES (?,?,?)",
                            (d.isoformat(), text, self.now()))
            r = c.execute("SELECT id, day, body, created_at FROM timing_notes WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(r)

    def delete_diary(self, nid) -> None:
        with self.db.write() as c:
            n = c.execute("UPDATE timing_notes SET deleted_at=? WHERE id=? AND deleted_at IS NULL",
                          (self.now(), int(nid))).rowcount
        if not n:
            raise ApiError("not_found", "笔记不存在或已经删除", 404)

    # ------------------------------------------------------------------ 观察池
    def _watch_values(self, body: dict) -> dict:
        vals = {}
        for k in WATCH_FIELDS:
            if k not in body:
                continue
            v = body[k]
            if k in NUM_FIELDS:
                v = _num(k, v, 0, 1e9)
            elif k == "risk_level":
                if v in (None, ""):
                    v = None
                elif isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 5:
                    raise ApiError("bad_value", "风险等级是 1–5")
            else:
                v = _text(k, v, 100 if k == "source" else 500)
            vals[k] = v
        if "source" in vals and not vals["source"]:
            vals["source"] = "手动"
        return vals

    def watchlist(self) -> dict:
        with self.db.read() as c:
            rows = c.execute(f"""SELECT w.*, s.name, s.industry, s.kind, s.status, {_NOTE_COLS.format(a='w')} FROM watchlist w
                                 LEFT JOIN securities s ON s.symbol = w.symbol
                                 ORDER BY w.pos, w.created_at, w.id""").fetchall()
        return {"items": [_with_notes(r) for r in rows], "capacity": LIMITS["watchlist"]}

    def add_watch(self, body: dict) -> dict:
        vals = self._watch_values(body or {})
        with self.db.write() as c:
            sec = self.resolve(c, (body or {}).get("symbol", ""))
            if c.execute("SELECT 1 FROM watchlist WHERE symbol=?", (sec["symbol"],)).fetchone():
                raise ApiError("exists", f"{sec['name']} 已经在观察池里了", 409)
            n = c.execute("SELECT count(*) FROM watchlist").fetchone()[0]
            if n >= LIMITS["watchlist"]:
                raise ApiError("capacity", f"观察池最多 {LIMITS['watchlist']} 只", 409, capacity=LIMITS["watchlist"])
            now = self.now()
            cols = ["symbol", *vals, "created_at", "updated_at"]
            c.execute(f"INSERT INTO watchlist ({', '.join(cols)}, pos) VALUES ({', '.join('?' * len(cols))}, "
                      "(SELECT coalesce(max(pos), 0) + 1 FROM watchlist))",
                      (sec["symbol"], *(_db(v) for v in vals.values()), now, now))
            row = c.execute("SELECT * FROM watchlist WHERE symbol=?", (sec["symbol"],)).fetchone()
        return {**_out(row), "name": sec["name"]}

    def update_watch(self, symbol: str, body: dict) -> dict:
        vals = self._watch_values(body or {})
        if not vals:
            raise ApiError("bad_value", "没有要改的内容")
        with self.db.write() as c:
            sets = ", ".join(f"{k}=?" for k in vals)
            n = c.execute(f"UPDATE watchlist SET {sets}, updated_at=? WHERE symbol=?",
                          (*(_db(v) for v in vals.values()), self.now(), symbol)).rowcount
            if not n:
                raise ApiError("not_found", "观察池里没有这只股票", 404)
            row = c.execute("SELECT * FROM watchlist WHERE symbol=?", (symbol,)).fetchone()
        return _out(row)

    def remove_watch(self, symbol: str) -> None:
        with self.db.write() as c:
            if not c.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,)).rowcount:
                raise ApiError("not_found", "观察池里没有这只股票", 404)

    # ------------------------------------------------------------------ 自建股票池
    def pools(self) -> dict:
        with self.db.read() as c:
            rows = c.execute("""SELECT p.id, p.name, p.created_at, count(m.symbol) AS size FROM pools p
                                LEFT JOIN pool_members m ON m.pool_id = p.id
                                GROUP BY p.id ORDER BY p.created_at, p.id""").fetchall()
        return {"pools": [dict(r) for r in rows], "capacity": LIMITS["pools"], "pool_size": LIMITS["pool_size"]}

    def _own_pool(self, c, pool_id) -> dict:
        try:
            pid = int(pool_id)
        except (TypeError, ValueError):
            raise ApiError("bad_value", "池子编号要是数字") from None
        p = c.execute("SELECT id, name FROM pools WHERE id=?", (pid,)).fetchone()
        if not p:
            raise ApiError("not_found", "没有这个股票池", 404)
        return dict(p)

    def create_pool(self, name) -> dict:
        name = _text("name", name, 30)
        if not name:
            raise ApiError("bad_value", "池子要有名字")
        with self.db.write() as c:
            n = c.execute("SELECT count(*) FROM pools").fetchone()[0]
            if n >= LIMITS["pools"]:
                raise ApiError("capacity", f"自建股票池最多 {LIMITS['pools']} 个", 409, capacity=LIMITS["pools"])
            if c.execute("SELECT 1 FROM pools WHERE name=?", (name,)).fetchone():
                raise ApiError("exists", "已经有同名的股票池", 409)
            cur = c.execute("INSERT INTO pools (name, created_at) VALUES (?, ?)", (name, self.now()))
            row = c.execute("SELECT id, name, created_at FROM pools WHERE id=?", (cur.lastrowid,)).fetchone()
        return {**dict(row), "size": 0}

    def rename_pool(self, pool_id, name) -> None:
        name = _text("name", name, 30)
        if not name:
            raise ApiError("bad_value", "池子要有名字")
        with self.db.write() as c:
            p = self._own_pool(c, pool_id)
            if c.execute("SELECT 1 FROM pools WHERE name=? AND id<>?", (name, p["id"])).fetchone():
                raise ApiError("exists", "已经有同名的股票池", 409)
            c.execute("UPDATE pools SET name=? WHERE id=?", (name, p["id"]))

    def delete_pool(self, pool_id) -> None:
        with self.db.write() as c:
            p = self._own_pool(c, pool_id)
            c.execute("DELETE FROM pools WHERE id=?", (p["id"],))

    def pool_members(self, pool_id) -> dict:
        with self.db.read() as c:
            p = self._own_pool(c, pool_id)
            rows = c.execute("""SELECT m.symbol, s.name, s.industry, s.status, m.added_at FROM pool_members m
                                LEFT JOIN securities s ON s.symbol = m.symbol WHERE m.pool_id=?
                                ORDER BY m.added_at, m.symbol""", (p["id"],)).fetchall()
        return {"pool": p, "members": [dict(r) for r in rows], "pool_size": LIMITS["pool_size"]}

    def add_members(self, pool_id, symbols) -> dict:
        """批量加入（去重）；查不到的代码列出来，不加；超出上限整批不加。"""
        if not isinstance(symbols, list) or not symbols or len(symbols) > LIMITS["pool_size"]:
            raise ApiError("bad_value", f"symbols 要是 1–{LIMITS['pool_size']} 个代码")
        with self.db.write() as c:
            p = self._own_pool(c, pool_id)
            want = list(dict.fromkeys(str(s).strip().lower() for s in symbols if str(s).strip()))
            known = set()
            for s in want:
                r = c.execute("SELECT symbol FROM securities WHERE symbol=?", (s,)).fetchone()
                if r:
                    known.add(s)
                elif len(s) == 6 and s.isdigit():            # 只给了 6 位代码的，唯一匹配才认
                    rows = c.execute("SELECT symbol FROM securities WHERE code=? AND kind='stock'", (s,)).fetchall()
                    if len(rows) == 1:
                        known.add(rows[0][0])
                        want[want.index(s)] = rows[0][0]
            unknown = [s for s in want if s not in known]
            ok = [s for s in dict.fromkeys(want) if s in known]
            have = {r[0] for r in c.execute("SELECT symbol FROM pool_members WHERE pool_id=?", (p["id"],))}
            new = [s for s in ok if s not in have]
            if len(have) + len(new) > LIMITS["pool_size"]:
                raise ApiError("capacity", f"每个股票池最多 {LIMITS['pool_size']} 只（现有 {len(have)}，要加 {len(new)}）",
                               409, capacity=LIMITS["pool_size"])
            now = self.now()
            c.executemany("INSERT INTO pool_members (pool_id, symbol, added_at) VALUES (?,?,?)",
                          [(p["id"], s, now) for s in new])
        return {"added": len(new), "already": len(ok) - len(new), "unknown": unknown}

    def remove_member(self, pool_id, symbol: str) -> None:
        with self.db.write() as c:
            p = self._own_pool(c, pool_id)
            if not c.execute("DELETE FROM pool_members WHERE pool_id=? AND symbol=?", (p["id"], symbol)).rowcount:
                raise ApiError("not_found", "池子里没有这只股票", 404)
