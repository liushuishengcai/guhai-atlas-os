"""条件选股（O2 第 1 批，方案 8.1）：用我的选股公式选股，记选股记录。

对应平台 atlas_platform/screen/service.py（提交 c8adc66），改成单用户 SQLite：
- 选股范围多选去重：全 A、沪深主板、上证、深证、创业板、观察池、自建股票池；选了全 A 就是全 A；
- 计算进程按公式算范围里的股票（全 A 时算全市场），这里再剔除 ST 和退市整理（本系统所有选股都不含 ST）、补名称；
- 每次选股记一条记录（条件、参数、范围、数据日、结果），留最近 MAX_KEEP 条；
- 去掉的：公共股票池、插件选股器计费（插件提供的选股器在第 2 批插件管理器里接进来）。
"""
from __future__ import annotations

import hashlib
import json

from atlas_core.clock import MarketClock

from .db import Database
from .errors import ApiError
from .portfolio import Portfolio

BOARDS = {"all": "全 A", "main": "沪深主板", "sh": "上证", "sz": "深证", "cyb": "创业板"}
POOL_PREFIX = "pool:"
MAX_KEEP = 200


def in_board(symbol: str, board: str) -> bool:
    """沪深主板 sh600/601/603/605 + sz000/001/002/003，上证 sh（含科创板），深证 sz（含创业板），创业板 sz30。"""
    if board == "all":
        return True
    if board == "main":
        return symbol.startswith(("sh600", "sh601", "sh603", "sh605", "sz000", "sz001", "sz002", "sz003"))
    if board == "sh":
        return symbol.startswith("sh")
    if board == "sz":
        return symbol.startswith("sz")
    if board == "cyb":
        return symbol.startswith("sz30")
    return False


def is_st_name(name: str | None) -> bool:
    n = (name or "").upper()
    return "ST" in n or "退" in n


def clean_values(params: list, given) -> dict:
    """公式参数：没给的用默认值，给了的要在上下限之间。"""
    given = given if isinstance(given, dict) else {}
    values = {}
    for p in params or []:
        v = given.get(p["name"], p["default"])
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ApiError("bad_value", f"参数「{p['name']}」要填数字") from None
        if not p["min"] <= v <= p["max"]:
            raise ApiError("bad_value", f"参数「{p['name']}」要在 {p['min']:g}～{p['max']:g} 之间")
        values[p["name"]] = v
    return values


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def clean_screener_params(spec: dict, given) -> dict:
    """插件选股器的参数：按清单的参数表取整数、校验上下限；没给的用默认值（同平台 screen/service.py 的 clean_params）。"""
    given = given if isinstance(given, dict) else {}
    out = {}
    for p in spec.get("params") or []:
        v = given.get(p["name"], p["default"])
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ApiError("bad_value", f"「{p.get('label') or p['name']}」要填数字") from None
        if f != int(f) or not p["min"] <= f <= p["max"]:
            raise ApiError("bad_value", f"「{p.get('label') or p['name']}」要填 {p['min']}～{p['max']} 的整数")
        out[p["name"]] = int(f)
    return out


class Screens:
    def __init__(self, db: Database, portfolio: Portfolio, clock: MarketClock):
        self.db, self.pf, self.clock = db, portfolio, clock

    def _stocks(self) -> list[tuple[str, str, bool]]:
        with self.db.read() as c:
            rows = c.execute("SELECT symbol, name, is_st FROM securities WHERE kind='stock' AND status <> 'delisted'").fetchall()
        return [(r["symbol"], r["name"], bool(r["is_st"])) for r in rows]

    # ------------------------------------------------------------------ 范围
    def scope_menu(self) -> list[dict]:
        stocks = [s for s, _, _ in self._stocks()]
        out = [{"id": k, "label": v, "group": "market", "count": sum(1 for s in stocks if in_board(s, k))}
               for k, v in BOARDS.items()]
        out.append({"id": "watch", "label": "观察池", "group": "list", "count": len(self.pf.watchlist()["items"])})
        out += [{"id": f"{POOL_PREFIX}{p['id']}", "label": p["name"], "group": "mine", "count": int(p["size"])}
                for p in self.pf.pools()["pools"]]
        return out

    def resolve_scope(self, ids) -> dict:
        """范围 id → {ids, label, key, symbols（None＝全 A）}；范围里一只都没有就报错。"""
        if isinstance(ids, str):
            ids = ids.split(",")
        ids = list(dict.fromkeys(str(x).strip() for x in ids or [] if str(x or "").strip())) or ["all"]
        if "all" in ids:
            return {"ids": ["all"], "label": BOARDS["all"], "key": "all", "symbols": None}
        boards, wanted, labels = [], set(), []
        pools = {f"{POOL_PREFIX}{p['id']}": p for p in self.pf.pools()["pools"]}
        for x in ids:
            if x in BOARDS:
                boards.append(x)
                labels.append(BOARDS[x])
            elif x == "watch":
                wanted |= {r["symbol"] for r in self.pf.watchlist()["items"]}
                labels.append("观察池")
            elif x in pools:
                wanted |= {r["symbol"] for r in self.pf.pool_members(int(pools[x]["id"]))["members"]}
                labels.append(pools[x]["name"])
            else:
                raise ApiError("scope_invalid", "选股范围不正确（自建股票池可能已删除），请重新选择")
        if boards:
            wanted |= {s for s, _, _ in self._stocks() if any(in_board(s, b) for b in boards)}
        if not wanted:
            raise ApiError("scope_empty", "所选范围里没有股票，请换个范围")
        if not set(ids) - set(BOARDS):
            key = "b:" + ",".join(sorted(boards))
        else:
            key = "h:" + hashlib.sha1(",".join(sorted(wanted)).encode()).hexdigest()[:16]
        return {"ids": ids, "label": "＋".join(labels), "key": key, "symbols": wanted}

    def finish(self, result: dict, scope: dict) -> dict:
        """计算结果 → 按范围筛、剔除 ST 和退市整理、补名称（面板库只有 A 股，指数另存）。"""
        names = {s: (n, st) for s, n, st in self._stocks()}
        wanted = scope["symbols"]
        hits = []
        for h in result.get("hits") or []:
            s = h["symbol"]
            if wanted is not None and s not in wanted:
                continue
            name, st = names.get(s, ("", False))
            if st or is_st_name(name):
                continue
            hit = {"symbol": s, "name": name, "note": h.get("note", ""), "source": h.get("source", "")}
            if h.get("values"):
                hit["values"] = h["values"]
            hits.append(hit)
        total = len(wanted) if wanted is not None else int(result.get("total") or 0)
        day = str(result.get("day") or "")
        if len(day) == 8 and day.isdigit():                 # 插件给 20261202 这种写法：和公式选股一样记成 2026-12-02
            day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        return {"day": day, "total": total, "hits": hits}

    # ------------------------------------------------------------------ 记录
    def save(self, source: str, ref: str, title: str, params: dict, scope: dict, out: dict) -> dict:
        now = self.clock.now().isoformat(timespec="seconds")
        sc = {"ids": scope["ids"], "label": scope["label"]}
        with self.db.write() as c:
            cur = c.execute("""INSERT INTO screen_runs (source, ref, title, params, scope, scope_key, data_day, total, hits, created_at)
                               VALUES (?,?,?,?,?,?,?,?,?,?)""",
                            (source, ref, title, _j(params), _j(sc), scope["key"], out["day"], out["total"], _j(out["hits"]), now))
            rid = cur.lastrowid
            c.execute("DELETE FROM screen_runs WHERE id < (SELECT min(id) FROM (SELECT id FROM screen_runs ORDER BY id DESC LIMIT ?))",
                      (MAX_KEEP,))
        return {"id": rid, "created_at": now, "plugin": source, "screener": ref, "title": title, "params": params,
                "scope": sc, "day": out["day"], "total": out["total"], "hits": out["hits"]}

    def runs(self, limit: int = 30) -> list[dict]:
        with self.db.read() as c:
            rows = c.execute("""SELECT id, source, ref, title, params, scope, data_day, total, json_array_length(hits) AS n, created_at
                                FROM screen_runs ORDER BY id DESC LIMIT ?""", (max(1, min(int(limit), 100)),)).fetchall()
        return [{"id": r["id"], "plugin": r["source"], "screener": r["ref"], "title": r["title"], "params": json.loads(r["params"]),
                 "scope": json.loads(r["scope"]), "day": r["data_day"], "total": r["total"], "count": r["n"],
                 "created_at": r["created_at"]} for r in rows]

    def run(self, run_id) -> dict:
        try:
            rid = int(run_id)
        except (TypeError, ValueError):
            raise ApiError("bad_value", "编号要是整数") from None
        with self.db.read() as c:
            r = c.execute("SELECT * FROM screen_runs WHERE id=?", (rid,)).fetchone()
        if not r:
            raise ApiError("not_found", "没有这条选股记录", 404)
        return {"id": r["id"], "plugin": r["source"], "screener": r["ref"], "title": r["title"], "params": json.loads(r["params"]),
                "scope": json.loads(r["scope"]), "day": r["data_day"], "total": r["total"], "hits": json.loads(r["hits"]),
                "created_at": r["created_at"]}
