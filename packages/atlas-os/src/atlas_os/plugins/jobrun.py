"""插件定时任务的子进程（O2 第 3 批）：主进程（plugins/jobs.py）为每一轮起一个，低优先级，超时由主进程结束。

    python -m atlas_os.plugins.jobrun <运行 id>

运行记录（plugin_runs 表的一行：插件、任务、触发方式、运行日、这一轮的时刻、参数）由主进程先写好，这里读出来跑，
结束时写回状态和结果。退出码 0 成功、1 失败。

拷自平台 atlas_platform/compute/jobs.py（提交 2d95cad）的 run 和 compute/job_services.py 的 JobServices，改动：
- 插件代码在审计钩子里跑（同插件子进程，plugins/worker.py 的 WorkerContext）；平台服务由外壳的代码做（sandbox.host）；
- 单用户：audience 是本机这一个用户（user_id = 1），要同意了插件申请的全部授权；用户定时任务（audience + schedule）
  定时的一轮还要打开了「自动运行」；
- notify 写本机消息中心；storage 是插件私有存储；bars、column、screen 本机现算；
- quotes 向本机服务要（同 K 线页的报价，主进程把地址和本机令牌经环境变量交给这个进程，插件代码跑之前就从环境变量里拿掉）；
- 没有的：公共股票池（pool）、知识库、AI、盘面数据项（feeds 都是 None）。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from atlas_core.errors import DataError

from ..remote import user_data
from . import products as prod
from . import sandbox

log = logging.getLogger("atlas_os.jobrun")
LOCAL_USER = 1
QUOTE_BATCH = 200
QUOTE_RUN_MAX = 5000
_API = os.environ.pop("ATLAS_OS_API", "")
_TOKEN = os.environ.pop("ATLAS_OS_TOKEN", "")


def _host(fn):
    def call(*a, **kw):
        with sandbox.host():
            return fn(*a, **kw)
    return call


def security_meta(db, symbol: str) -> dict:
    """证券资料（同网关 security_meta）：本机证券表的名称、ST、退市整理、上市日；没有流通股本。"""
    with db.read() as c:
        r = c.execute("SELECT name, kind, is_st, status, list_date FROM securities WHERE symbol=?", (symbol,)).fetchone()
    idx = bool(r and r["kind"] == "index")
    lst = str(r["list_date"] or "") if r else ""
    return {"symbol": symbol, "name": r["name"] if r else None, "index": idx,
            "is_st": None if not r else (False if idx else bool(r["is_st"])),
            "is_delisting": None if not r else r["status"] == "delisting",
            "list_date": f"{lst[:4]}-{lst[4:6]}-{lst[6:8]}" if len(lst) == 8 else None,
            "float_shares": None, "suspended": None, "as_of": None}


class LocalJobServices:
    """JobContext.services（atlas_core.plugin.job）：按清单声明开放，没声明的抛 PermissionError。"""

    def __init__(self, info, spec: dict, wctx, db, pm, granted: set, *, trigger: str, only_user: int | None):
        self.info, self.spec, self.wctx, self.db, self.pm = info, spec, wctx, db, pm
        self.granted, self.trigger, self.only_user = granted, trigger, only_user
        self.perms = set(info.raw.get("permissions") or [])
        self._aud: dict | None = None
        self._quoted = 0
        for name in ("audience", "notify", "storage", "bars", "column", "quotes"):
            setattr(self, name, _host(getattr(self, "_" + name)))

    # ------------------------------------------------------------------ 面向用户
    def _audience(self) -> list[dict]:
        if self.spec.get("audience") != "installed":
            raise PermissionError("清单 job.audience 没声明 installed，不能取用户名单")
        out: list[dict] = []
        ok = set(self.info.grants) <= self.granted
        if ok and self.trigger == "scheduled":
            jid = self.spec.get("id", "run")
            if any(u["id"] == jid for u in self.info.user_jobs):
                ok = self.pm.options(self.info.id).get(f"auto@{jid}") is True     # 用户定时任务：打开了自动运行才跑
        if ok:
            u: dict = {"user_id": LOCAL_USER, "options": self.pm.options(self.info.id)}
            with self.db.read() as c:
                u.update(user_data(c, self.perms))       # 持仓、观察池、账户（按权限；远程一轮发给平台的也是这一份）
            out.append(u)
        self._aud = {x["user_id"]: x for x in out}
        return out

    def allowed_user(self, user_id) -> bool:
        try:
            return self._aud is not None and int(user_id) in self._aud
        except (TypeError, ValueError):
            return False

    def _notify(self, user_id: int, title: str, lines=(), *, footer: str = "", url: str | None = None,
                dedup: str | None = None, tag: str | None = None, symbol: str | None = None):
        from ..notify import Notices
        if "notify" not in self.perms:
            raise PermissionError("清单 permissions 没有 notify，不能发消息")
        if not self.allowed_user(user_id):
            raise PermissionError("只能发给本轮 audience() 里的用户")
        kind = "signal" if self.info.raw.get("risk_level") == "signal" else "info"
        return Notices(self.db).send(self.info.id, title, lines, footer=footer, url=url, kind=kind, dedup=dedup, tag=tag,
                                     symbol=symbol)

    def _storage(self, user_id):
        from .worker import _Storage
        if "storage" not in self.perms:
            raise PermissionError("清单 permissions 没有 storage，不能用插件私有存储")
        if not self.allowed_user(user_id):
            raise PermissionError("只能读写本轮 audience() 里的用户的存储")
        return _Storage(self.wctx, self.info.id)

    def pool(self):
        raise PermissionError("开源版没有公共股票池")

    # ------------------------------------------------------------------ 行情
    def _bars(self, symbol: str, period: str, limit: int = 2000):
        from .worker import load_bars
        if period not in (self.spec.get("inputs") or ()):
            raise PermissionError(f"清单 job.inputs 没声明 {period}")
        return load_bars(self.wctx, symbol, period, "qfq", int(limit))

    def _quotes(self, symbols) -> dict:
        """{代码: 报价（另加 age_seconds）| {"error": {code, message}}}：和 K 线页同一份（向本机服务要）。"""
        import urllib.parse
        import urllib.request
        if "read:quotes" not in self.perms:
            raise PermissionError("清单 permissions 没有 read:quotes，不能取实时报价")
        syms = list(dict.fromkeys(str(s).lower() for s in symbols))
        if len(syms) > QUOTE_BATCH:
            raise ValueError(f"一次最多取 {QUOTE_BATCH} 只")
        self._quoted += len(syms)
        if self._quoted > QUOTE_RUN_MAX:
            raise PermissionError(f"这一轮任务取报价超过 {QUOTE_RUN_MAX} 只次")
        if not syms:
            return {}
        if not _API:
            return {s: {"error": {"code": "unavailable", "message": "本机服务没开，取不到报价"}} for s in syms}
        out: dict = {}
        for i in range(0, len(syms), 50):                  # 网关一次最多 50 只
            part = syms[i:i + 50]
            req = urllib.request.Request(_API + "/api/v1/quotes?symbols=" + urllib.parse.quote(",".join(part)),
                                         headers={"X-Atlas-Token": _TOKEN})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    body = json.loads(r.read())
            except Exception as e:  # noqa: BLE001
                for s in part:
                    out[s] = {"error": {"code": "unavailable", "message": f"取报价失败：{type(e).__name__}"}}
                continue
            data, errors = body.get("data") or {}, body.get("errors") or {}
            for s in part:
                q = data.get(s)
                if isinstance(q, dict) and "error" not in q:
                    try:
                        at = datetime.fromisoformat(q.get("source_at"))
                        q["age_seconds"] = round(max(0.0, (datetime.now(at.tzinfo) - at).total_seconds()), 1)
                    except (TypeError, ValueError):
                        q["age_seconds"] = None
                    out[s] = q
                else:
                    e = (q or {}).get("error") or errors.get(s) or {"code": "missing", "message": "没有取到报价"}
                    out[s] = {"error": {"code": e.get("code"), "message": e.get("message")}}
        return out

    # ------------------------------------------------------------------ 依赖插件的列
    def _column(self, ref: str, symbol: str, params: dict, user: int | None = None) -> dict:
        from .worker import column_value
        if ref not in (self.spec.get("columns") or ()):
            raise PermissionError(f"清单 job.columns 没声明 {ref}")
        pid, cid = ref.split("#", 1)
        info = self.pm.get(pid)
        col = info.column(cid) if info else None
        if col is None:
            raise DataError("not_found", f"没有这个列 {ref}")
        if user is not None:
            if not self.allowed_user(user):
                raise PermissionError("只能替本轮面向的用户算")
            mine = self.pm.options(pid)
            params = {**{o["key"]: mine[o["key"]] for o in col.get("options") or () if o["key"] in mine}, **(params or {})}
        keys_ = list(col.get("params") or ()) + [o["key"] for o in col.get("options") or ()]
        defaults = {o["key"]: o.get("default") for o in col.get("options") or ()}
        p = {k: (params or {}).get(k, defaults.get(k)) for k in keys_}
        meta = security_meta(self.db, symbol) if col.get("meta") or col.get("limits") else {}
        return column_value(self.wctx, pid, cid, symbol, "qfq", p, meta)["value"]


def make_screen(spec: dict, wctx, pm, market):
    """ctx.screen：清单 job.screeners 声明过的依赖插件选股器；参数按清单校验，结果去掉 ST（同条件选股页）。"""
    from ..screen import clean_screener_params
    from .worker import screen_value
    allowed = set(spec.get("screeners") or [])

    def screen(ref: str, params: dict | None = None) -> dict:
        if ref not in allowed:
            raise PermissionError(f"清单 job.screeners 没有声明 {ref}")
        pid, sid = ref.split("#", 1)
        info = pm.get(pid)
        sspec = info.screener(sid) if info else None
        if sspec is None:
            raise PermissionError(f"没有这个选股器 {ref}")
        out = screen_value(wctx, pid, sid, clean_screener_params(sspec, params or {}))
        st = market.st_symbols() or set()
        out["hits"] = [h for h in out["hits"] if h["symbol"] not in st]
        return out
    return _host(screen)


def run(run_id: str) -> dict:
    from atlas_core.clock import MarketClock
    from atlas_core.plugin.job import JobContext

    from .. import config as config_mod
    from ..db import Database
    from .manager import PluginManager
    from .market import LocalMarket
    from .runtime import worker_init
    from .worker import WorkerContext, make_use

    cfg = config_mod.load()
    home = cfg.home
    db = Database(cfg.db_path)
    with db.read() as c:
        row = c.execute("SELECT * FROM plugin_runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise SystemExit(f"没有这次运行 {run_id}")
    pid, job_id, trigger = row["plugin_id"], row["job_id"], row["trigger"]
    params = json.loads(row["params"] or "{}")
    clock = MarketClock()
    started = clock.now()
    with db.write() as c:
        c.execute("UPDATE plugin_runs SET state='running', started_at=? WHERE id=?", (started.isoformat(timespec="seconds"), run_id))
    summary: dict = {"plugin": pid, "job": job_id, "run_date": row["run_date"], "trigger": trigger,
                     "started": started.isoformat(timespec="seconds")}
    t0 = time.time()
    staging = None
    stamp = started.strftime("%Y%m%dT%H%M%S")
    try:
        pm = PluginManager(db, home)
        info = pm.get(pid)
        if info is None:
            raise DataError("not_loaded", "插件没有加载（停用了、卸载了，或者开发者模式关了）")
        spec = next((j for j in info.jobs if j.get("id", "run") == job_id), None)
        if spec is None:
            raise DataError("not_found", f"插件没有任务 {job_id}")
        if trigger == "manual" and not spec.get("on_demand"):
            raise DataError("not_allowed", "这个任务不能自己运行")
        summary["version"] = info.version
        with db.read() as c:
            g = c.execute("SELECT granted FROM plugin_installs WHERE plugin_id=?", (pid,)).fetchone()
        granted = set(json.loads(g["granted"])) if g else set()
        init = worker_init(pm, cfg.panel_dir, home, cfg.vipdoc, cfg.source_dir)
        init.pop("_tasks", None)
        wctx = WorkerContext(**init)                          # 装上审计钩子
        base = prod.data_dir(home, pid)
        work, staging = base / "work", base / "staging" / stamp
        for d in (work, staging, base / "product"):
            d.mkdir(parents=True, exist_ok=True)
        market = LocalMarket(wctx.panel(), wctx.bars(), cfg.db_path)
        services = LocalJobServices(info, spec, wctx, db, pm, granted, trigger=trigger,
                                    only_user=LOCAL_USER if trigger == "manual" else None)
        req = info.raw.get("requires") if isinstance(info.raw.get("requires"), dict) else {}
        ctx = JobContext(now=clock.now(), run_date=row["run_date"], plugin_id=info.id, plugin_version=info.version,
                         market=market, work_dir=work, out_dir=staging, calendar=wctx.calendar(),
                         workers=1, params=dict(params), log=log, services=services,
                         products=wctx.products(spec.get("products")), feeds={n: None for n in spec.get("feeds") or ()},
                         use=make_use(wctx, {**spec, "_optional": list((req.get("optional") or {}).keys())}))
        if row["round"]:
            ctx.params["round"] = row["round"]
        if trigger == "manual":
            ctx.params = {**ctx.params, "trigger": "manual", "user": LOCAL_USER}
        if spec.get("screeners"):
            ctx.screen = make_screen(spec, wctx, pm, market)
        try:
            fn = wctx.entry(pid, spec["entry"])
        except sandbox.SandboxError as e:
            raise DataError("blocked", str(e)) from None
        res = wctx.call(pid, fn, ctx) or {}
        if not isinstance(res, dict):
            raise DataError("bad_result", "任务要返回字典（摘要）")
        from .worker import _plain
        res = _plain(res)
        ok = bool(res.get("ok", True))
        summary.update(result=res, ok=ok)
        if ok and res.get("unchanged") and prod.current(home, pid) is not None:
            summary["unchanged"] = True                       # 这一轮没有新结果：保留现有产出
    except Exception as e:  # noqa: BLE001
        if not isinstance(e, DataError):
            traceback.print_exc()
        msg = e.message if isinstance(e, DataError) else f"{type(e).__name__}: {e}"
        summary.update(ok=False, error=msg[:500])
    summary["seconds"] = round(time.time() - t0, 1)
    with sandbox.host():
        wrote = staging is not None and staging.exists() and any(staging.iterdir())
        if wrote and summary["ok"] and not summary.get("unchanged"):
            prod.publish(home, pid, staging, stamp)
            summary["product"] = stamp
        elif staging is not None:
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        name = row["run_date"] + (f"-{str(row['round']).replace(':', '')}" if row["round"] else "") + f"-{trigger}-{stamp[9:]}"
        try:
            prod.write_summary(home, pid, name, summary)
        except OSError:
            pass
        with db.write() as c:
            c.execute("""UPDATE plugin_runs SET state=?, result=?, error=?, finished_at=?, seconds=? WHERE id=?""",
                      ("done" if summary["ok"] else "failed", json.dumps(summary.get("result"), ensure_ascii=False, default=str),
                       summary.get("error") or (None if summary["ok"] else "任务说没成功（ok: false）"),
                       clock.now().isoformat(timespec="seconds"), summary["seconds"], run_id))
    return summary


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(argv) != 1:
        print(__doc__)
        return 2
    out = run(argv[0])
    print(json.dumps({k: out.get(k) for k in ("plugin", "job", "run_date", "ok", "error", "seconds", "product")},
                     ensure_ascii=False, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
