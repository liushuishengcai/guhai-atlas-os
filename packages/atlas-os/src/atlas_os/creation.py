"""本地创作（O2 第 1 批，方案 8.1）：我的公式、我的策略、回测记录。

对应平台 atlas_platform/creation/formulas.py、strategies.py、backtests.py（提交 c8adc66），改成单用户 SQLite：
- 规则照旧：保存前用公式引擎 / atlas_core.strategy.clean 完整校验，过不了不让存（报错带行列号）；
  改了留历史版本（公式 30 个、策略 50 个），可以回到旧版本；名称同类不重复；
- 去掉的：账号、额度（平台每天 5 次回测、每分钟公式次数）、上架和作品、标准回测（市场上的收益只来自云端标准回测，
  方案 8.2；本地回测只给自己看）；
- 回测同一时间只跑 1 个（计算池的全市场任务限流）；服务重启时还在跑的记为失败。
- 从市场下载的作品（O3 第 2 批，marketplace.py）存成普通的本地副本，origin 记来源（作品 id、版本、作者），可以随便改。
"""
from __future__ import annotations

import json
import re

from atlas_core.clock import MarketClock
from atlas_core.formula import FormulaError, compile_formula
from atlas_core.strategy import StrategyError, clean

from .db import Database
from .errors import ApiError

KINDS = {"indicator": "指标", "screen": "选股公式"}
PANES = ("main", "sub")
MAX_PER_KIND = 200
FORMULA_HISTORY = 30
MAX_STRATEGIES = 200
STRATEGY_HISTORY = 50
BACKTEST_KEEP = 30                    # 每个策略留最近这么多条回测记录
NAME_RE = re.compile(r"^[^\s<>\"'`]{1,20}$")
NOTE_MAX = 500


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _p(v, default=None):
    return default if v is None else json.loads(v)


# ====================================================================== 公式
def check_formula(source: str, params) -> dict:
    """静态检查：{ok, outputs:[名称…], params:[…]} 或 {ok: False, error:{message,line,col}}。"""
    try:
        prog = compile_formula(str(source or ""), params if isinstance(params, list) else None)
    except FormulaError as e:
        return {"ok": False, "error": e.to_dict()}
    outs = [st.name for st in prog.stmts if st.kind in ("output", "expr")]
    return {"ok": True, "outputs": outs, "params": [{k: p[k] for k in ("name", "min", "max", "default")} for p in prog.params]}


def _formula_row(r, full: bool = True) -> dict:
    out = {"id": r["id"], "kind": r["kind"], "name": r["name"], "pane": r["pane"], "params": _p(r["params"], []),
           "note": r["note"], "version": r["version"], "updated_at": r["updated_at"], "created_at": r["created_at"],
           "origin": _p(r["origin"])}
    if full:
        out["source"] = r["source"]
    return out


class Formulas:
    def __init__(self, db: Database, clock: MarketClock):
        self.db, self.clock = db, clock

    def now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    def _clean(self, body: dict, partial: bool = False, old=None) -> dict:
        vals = {}
        if "kind" in body and not partial:
            if body["kind"] not in KINDS:
                raise ApiError("bad_value", "类型只能是 indicator（指标）或 screen（选股公式）")
            vals["kind"] = body["kind"]
        elif not partial:
            raise ApiError("bad_value", "类型只能是 indicator（指标）或 screen（选股公式）")
        if "name" in body or not partial:
            name = str(body.get("name") or "").strip()
            if not NAME_RE.match(name):
                raise ApiError("bad_value", "名称 1～20 个字，不能有空格和引号")
            vals["name"] = name
        if "pane" in body or not partial:
            pane = body.get("pane") or "sub"
            if pane not in PANES:
                raise ApiError("bad_value", "画在哪里只能是 main（主图叠加）或 sub（副图）")
            vals["pane"] = pane
        if "note" in body:
            note = str(body.get("note") or "")
            if len(note) > NOTE_MAX:
                raise ApiError("bad_value", f"说明最多 {NOTE_MAX} 字")
            vals["note"] = note
        if "source" in body or "params" in body or not partial:
            src = body.get("source", old["source"] if old else "")
            params = body.get("params", _p(old["params"], []) if old else [])
            if not isinstance(params, list):
                raise ApiError("bad_value", "参数要是列表")
            res = check_formula(src, params)
            if not res["ok"]:
                e = res["error"]
                raise ApiError("formula_error", ("第 %d 行第 %d 列：" % (e["line"], e["col"]) if e.get("line") else "") + e["message"],
                               400, formula_error=e)
            vals["source"], vals["params"] = str(src), res["params"]
        return vals

    def list(self, kind: str | None = None) -> dict:
        with self.db.read() as c:
            rows = c.execute("SELECT * FROM user_formulas WHERE (? IS NULL OR kind=?) ORDER BY kind, updated_at DESC, id DESC",
                             (kind, kind)).fetchall()
        return {"items": [_formula_row(r) for r in rows], "limit": MAX_PER_KIND}

    def get(self, fid) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM user_formulas WHERE id=?", (_int(fid),)).fetchone()
        if not r:
            raise ApiError("not_found", "没有这个公式", 404)
        return _formula_row(r)

    def create(self, body: dict, origin: dict | None = None) -> dict:
        vals = self._clean(body or {})
        now = self.now()
        with self.db.write() as c:
            n = c.execute("SELECT count(*) FROM user_formulas WHERE kind=?", (vals["kind"],)).fetchone()[0]
            if n >= MAX_PER_KIND:
                raise ApiError("capacity", f"{KINDS[vals['kind']]}最多 {MAX_PER_KIND} 个", 409)
            if c.execute("SELECT 1 FROM user_formulas WHERE kind=? AND name=?", (vals["kind"], vals["name"])).fetchone():
                raise ApiError("exists", f"已经有叫「{vals['name']}」的{KINDS[vals['kind']]}了", 409)
            cur = c.execute("""INSERT INTO user_formulas (kind, name, pane, source, params, note, created_at, updated_at, origin)
                               VALUES (?,?,?,?,?,?,?,?,?)""",
                            (vals["kind"], vals["name"], vals["pane"], vals["source"], _j(vals["params"]),
                             vals.get("note", ""), now, now, _j(origin) if origin else None))
            r = c.execute("SELECT * FROM user_formulas WHERE id=?", (cur.lastrowid,)).fetchone()
            self._snapshot(c, r)
        return _formula_row(r)

    def update(self, fid, body: dict) -> dict:
        with self.db.write() as c:
            old = c.execute("SELECT * FROM user_formulas WHERE id=?", (_int(fid),)).fetchone()
            if not old:
                raise ApiError("not_found", "没有这个公式", 404)
            vals = self._clean(body or {}, partial=True, old=old)
            if not vals:
                raise ApiError("bad_value", "没有要改的内容")
            if "name" in vals and vals["name"] != old["name"] and c.execute(
                    "SELECT 1 FROM user_formulas WHERE kind=? AND name=?", (old["kind"], vals["name"])).fetchone():
                raise ApiError("exists", f"已经有叫「{vals['name']}」的{KINDS[old['kind']]}了", 409)
            cur = {**dict(old), "params": _p(old["params"], [])}
            changed = any(vals.get(k, cur[k]) != cur[k] for k in ("source", "params", "pane", "name"))
            sets = {k: (_j(v) if k == "params" else v) for k, v in vals.items()}
            cols = ", ".join(f"{k}=?" for k in sets)
            c.execute(f"UPDATE user_formulas SET {cols}, updated_at=?{', version=version+1' if changed else ''} WHERE id=?",
                      (*sets.values(), self.now(), old["id"]))
            r = c.execute("SELECT * FROM user_formulas WHERE id=?", (old["id"],)).fetchone()
            if changed:
                self._snapshot(c, r)
        return _formula_row(r)

    def delete(self, fid) -> dict:
        with self.db.write() as c:
            n = c.execute("DELETE FROM user_formulas WHERE id=?", (_int(fid),)).rowcount
        if not n:
            raise ApiError("not_found", "没有这个公式", 404)
        return {"ok": True}

    def versions(self, fid) -> dict:
        self.get(fid)
        with self.db.read() as c:
            rows = c.execute("""SELECT version, name, pane, source, params, created_at FROM user_formula_versions
                                WHERE formula_id=? ORDER BY version DESC""", (_int(fid),)).fetchall()
        return {"items": [{**dict(r), "params": _p(r["params"], [])} for r in rows]}

    def restore(self, fid, version) -> dict:
        with self.db.read() as c:
            v = c.execute("SELECT * FROM user_formula_versions WHERE formula_id=? AND version=?",
                          (_int(fid), _int(version))).fetchone()
        if not v:
            raise ApiError("not_found", "没有这个版本", 404)
        return self.update(fid, {"source": v["source"], "params": _p(v["params"], []), "pane": v["pane"]})

    def _snapshot(self, c, r) -> None:
        c.execute("""INSERT OR IGNORE INTO user_formula_versions (formula_id, version, name, pane, source, params, created_at)
                     VALUES (?,?,?,?,?,?,?)""",
                  (r["id"], r["version"], r["name"], r["pane"], r["source"], r["params"], self.now()))
        c.execute("""DELETE FROM user_formula_versions WHERE formula_id=? AND version <= (
                         SELECT version FROM user_formula_versions WHERE formula_id=? ORDER BY version DESC LIMIT 1 OFFSET ?)""",
                  (r["id"], r["id"], FORMULA_HISTORY))


# ====================================================================== 策略
def check_strategy(definition) -> dict:
    try:
        return {"ok": True, "definition": clean(definition)}
    except StrategyError as e:
        return {"ok": False, "error": str(e)}


def _strategy_row(r) -> dict:
    return {"id": r["id"], "name": r["name"], "note": r["note"], "version": r["version"], "definition": _p(r["definition"]),
            "created_at": r["created_at"], "updated_at": r["updated_at"], "origin": _p(r["origin"])}


class Strategies:
    def __init__(self, db: Database, clock: MarketClock):
        self.db, self.clock = db, clock

    def now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    @staticmethod
    def _clean(body: dict, partial: bool = False) -> dict:
        vals = {}
        if "name" in body or not partial:
            name = str(body.get("name") or "").strip()
            if not NAME_RE.match(name):
                raise ApiError("bad_value", "名称 1～20 个字，不能有空格和引号")
            vals["name"] = name
        if "note" in body:
            note = str(body.get("note") or "")
            if len(note) > 1000:
                raise ApiError("bad_value", "说明最多 1000 字")
            vals["note"] = note
        if "definition" in body or not partial:
            try:
                vals["definition"] = clean(body.get("definition"))
            except StrategyError as e:
                raise ApiError("strategy_error", str(e)) from None
        return vals

    def list(self) -> dict:
        with self.db.read() as c:
            rows = c.execute("SELECT * FROM user_strategies ORDER BY updated_at DESC, id DESC").fetchall()
        return {"items": [_strategy_row(r) for r in rows], "limit": MAX_STRATEGIES}

    def get(self, sid, version=None) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM user_strategies WHERE id=?", (_int(sid),)).fetchone()
            if not r:
                raise ApiError("not_found", "没有这个策略", 404)
            out = _strategy_row(r)
            if version is not None and int(version) != r["version"]:
                v = c.execute("SELECT * FROM strategy_versions WHERE strategy_id=? AND version=?", (r["id"], int(version))).fetchone()
                if not v:
                    raise ApiError("not_found", "没有这个版本", 404)
                out.update(version=v["version"], definition=_p(v["definition"]))
        return out

    def create(self, body: dict, origin: dict | None = None) -> dict:
        vals = self._clean(body or {})
        now = self.now()
        with self.db.write() as c:
            if c.execute("SELECT count(*) FROM user_strategies").fetchone()[0] >= MAX_STRATEGIES:
                raise ApiError("capacity", f"策略最多 {MAX_STRATEGIES} 个", 409)
            if c.execute("SELECT 1 FROM user_strategies WHERE name=?", (vals["name"],)).fetchone():
                raise ApiError("exists", f"已经有叫「{vals['name']}」的策略了", 409)
            cur = c.execute("INSERT INTO user_strategies (name, note, definition, created_at, updated_at, origin) VALUES (?,?,?,?,?,?)",
                            (vals["name"], vals.get("note", ""), _j(vals["definition"]), now, now, _j(origin) if origin else None))
            r = c.execute("SELECT * FROM user_strategies WHERE id=?", (cur.lastrowid,)).fetchone()
            self._snapshot(c, r)
        return _strategy_row(r)

    def update(self, sid, body: dict) -> dict:
        vals = self._clean(body or {}, partial=True)
        if not vals:
            raise ApiError("bad_value", "没有要改的内容")
        with self.db.write() as c:
            old = c.execute("SELECT * FROM user_strategies WHERE id=?", (_int(sid),)).fetchone()
            if not old:
                raise ApiError("not_found", "没有这个策略", 404)
            if "name" in vals and vals["name"] != old["name"] and c.execute(
                    "SELECT 1 FROM user_strategies WHERE name=?", (vals["name"],)).fetchone():
                raise ApiError("exists", f"已经有叫「{vals['name']}」的策略了", 409)
            changed = "definition" in vals and vals["definition"] != _p(old["definition"])
            sets = {k: (_j(v) if k == "definition" else v) for k, v in vals.items()}
            cols = ", ".join(f"{k}=?" for k in sets)
            c.execute(f"UPDATE user_strategies SET {cols}, updated_at=?{', version=version+1' if changed else ''} WHERE id=?",
                      (*sets.values(), self.now(), old["id"]))
            r = c.execute("SELECT * FROM user_strategies WHERE id=?", (old["id"],)).fetchone()
            if changed:
                self._snapshot(c, r)
        return _strategy_row(r)

    def delete(self, sid) -> dict:
        with self.db.write() as c:
            n = c.execute("DELETE FROM user_strategies WHERE id=?", (_int(sid),)).rowcount
        if not n:
            raise ApiError("not_found", "没有这个策略", 404)
        return {"ok": True}

    def versions(self, sid) -> dict:
        self.get(sid)
        with self.db.read() as c:
            rows = c.execute("SELECT version, definition, created_at FROM strategy_versions WHERE strategy_id=? ORDER BY version DESC",
                             (_int(sid),)).fetchall()
        out = []
        for r in rows:
            d = _p(r["definition"]) or {}
            out.append({"version": r["version"], "mode": d.get("mode"), "created_at": r["created_at"], "formula": d.get("formula", "")})
        return {"items": out}

    def _snapshot(self, c, r) -> None:
        c.execute("INSERT OR IGNORE INTO strategy_versions (strategy_id, version, definition, created_at) VALUES (?,?,?,?)",
                  (r["id"], r["version"], r["definition"], self.now()))
        c.execute("""DELETE FROM strategy_versions WHERE strategy_id=? AND version <= (
                         SELECT version FROM strategy_versions WHERE strategy_id=? ORDER BY version DESC LIMIT 1 OFFSET ?)
                     AND version NOT IN (SELECT version FROM backtest_runs WHERE strategy_id=?)""",
                  (r["id"], r["id"], STRATEGY_HISTORY, r["id"]))


# ====================================================================== 回测记录
def _bt_brief(r) -> dict:
    return {"id": r["id"], "strategy_id": r["strategy_id"], "version": r["version"], "name": r["name"],
            "params": _p(r["params"], {}), "status": r["status"], "error": r["error"], "summary": _p(r["summary"]),
            "created_at": r["created_at"], "finished_at": r["finished_at"]}


class Backtests:
    def __init__(self, db: Database, clock: MarketClock):
        self.db, self.clock = db, clock
        self.unstick()

    def now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    def unstick(self) -> None:
        """服务启动时：上次还在跑的回测已经没了（计算进程随服务退出），记为失败。"""
        with self.db.write() as c:
            c.execute("UPDATE backtest_runs SET status='failed', error='服务重启，没有算完，请重新回测', finished_at=? "
                      "WHERE status='running'", (self.now(),))

    def start(self, strategy: dict, params: dict) -> dict:
        with self.db.write() as c:
            if c.execute("SELECT 1 FROM backtest_runs WHERE status='running'").fetchone():
                raise ApiError("busy", "上一个回测还没算完，算完再开始下一个", 409)
            cur = c.execute("""INSERT INTO backtest_runs (strategy_id, version, name, params, status, created_at)
                               VALUES (?,?,?,?,'running',?)""",
                            (strategy["id"], strategy["version"], strategy["name"], _j(params), self.now()))
            r = c.execute("SELECT * FROM backtest_runs WHERE id=?", (cur.lastrowid,)).fetchone()
            c.execute("""DELETE FROM backtest_runs WHERE strategy_id=? AND id < (
                             SELECT min(id) FROM (SELECT id FROM backtest_runs WHERE strategy_id=? ORDER BY id DESC LIMIT ?))""",
                      (strategy["id"], strategy["id"], BACKTEST_KEEP))
        return _bt_brief(r)

    def finish(self, run_id: int, res: dict) -> None:
        with self.db.write() as c:
            if res.get("ok"):
                result = res["result"]
                c.execute("UPDATE backtest_runs SET status='done', summary=?, result=?, finished_at=? WHERE id=?",
                          (_j(result.get("summary")), _j(result), self.now(), run_id))
            else:
                c.execute("UPDATE backtest_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                          (str(res.get("error") or "回测失败")[:500], self.now(), run_id))

    def list(self, strategy_id=None, limit: int = 30) -> dict:
        sid = _int(strategy_id) if strategy_id not in (None, "") else None
        with self.db.read() as c:
            rows = c.execute("""SELECT id, strategy_id, version, name, params, status, error, summary, created_at, finished_at
                                FROM backtest_runs WHERE (? IS NULL OR strategy_id=?) ORDER BY id DESC LIMIT ?""",
                             (sid, sid, max(1, min(int(limit), 100)))).fetchall()
        return {"items": [_bt_brief(r) for r in rows]}

    def get(self, run_id) -> dict:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM backtest_runs WHERE id=?", (_int(run_id),)).fetchone()
        if not r:
            raise ApiError("not_found", "没有这条回测", 404)
        return {**_bt_brief(r), "result": _p(r["result"])}


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError("bad_value", "编号要是整数") from None
