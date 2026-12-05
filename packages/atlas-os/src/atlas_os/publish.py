"""发布作品和插件到股海星图市场（O4 第 1、3 批；方案 8.2、8.3；平台 /publish/v1，设备权限 publish）。

- 本机「我的指标 / 我的策略」点「发布」：先在本机预检（公式能编译、策略定义合法、策略的选股范围不能用观察池和自建池——
  本机的池子平台上没有；从市场下载的别人的作品不能再发布），过了才上传**定义**（公式文本 / 积木 JSON），不传本机数据和本机回测；
- 平台上：定义存成作者账号里的私有公式 / 策略（`/publish/v1/sources`，网页「我的指标 / 我的策略」里也看得到），作品挂在它上面，
  走和网页版一样的流水线：样本试运行和自动检查 →（策略）用平台数据跑标准回测 → 人工审核 → 上架；
- 策略提交时平台没有当前版本的标准回测就自动发起（计入作者每天的回测次数，同一版本同一数据日算过的不计），返回 202 还在算，
  本机界面隔几秒再提交一次，算完自动接着提交；
- 本机记住每个作品在平台上的私有内容和作品编号、上传的本机版本（表 `published`，换了市场地址就不算）：本机改了以后提示「有新改动」，
  再点发布就是提交新版本；
- 开发者中心：审核进度、被退回原因、在线版本、收入（冻结 / 可提现）、近 30 天收入、策略的订阅人数；入驻申请、成为开发者、提现在平台网页上做；
- 插件包（第 3 批）：`atlas plugin publish` 或「开发者中心」上传 .atlaspkg（同网页版的插件审核：自动检查、内容审核、代码审查）。
"""
from __future__ import annotations

import base64

from atlas_core.clock import MarketClock

from .creation import check_formula, check_strategy
from .db import Database
from .errors import ApiError

KINDS = ("indicator", "screen", "strategy")
INTRO = ("name", "summary", "description", "risk_level", "mode", "hide_logic", "images")
SUBMIT_TIMEOUT = 150.0          # 平台提交时要在计算服务上试运行（最长约 120 秒）
PACKAGE_MAX = 8 << 20


def local_pools(definition) -> list[str]:
    scope = ((definition or {}).get("universe") or {}).get("scope") if isinstance(definition, dict) else None
    return [s for s in (scope or []) if isinstance(s, str) and (s == "watch" or s.startswith("pool:"))]


class Publisher:
    def __init__(self, market, db: Database, formulas, strategies, clock: MarketClock | None = None):
        self.market, self.db, self.formulas, self.strategies = market, db, formulas, strategies
        self.clock = clock or MarketClock()

    # ------------------------------------------------------------------ 本机作品
    def _local(self, kind: str, lid) -> dict:
        if kind not in KINDS:
            raise ApiError("bad_value", "kind 只能是 indicator、screen、strategy", 400)
        if kind == "strategy":
            return self.strategies.get(lid)
        f = self.formulas.get(lid)
        if f["kind"] != kind:
            raise ApiError("not_found", "没有这个" + ("指标" if kind == "indicator" else "选股公式"), 404)
        return f

    def precheck(self, kind: str, item: dict) -> list[str]:
        """本机预检：过不了不让提交（平台还会再查一遍）。"""
        errs = []
        if item.get("origin"):
            errs.append("这是从市场下载的作品，不能再发布（发布自己写的）")
        if kind == "strategy":
            res = check_strategy(item.get("definition"))
            if not res["ok"]:
                errs.append("策略定义不对：" + res["error"])
            pools = local_pools(item.get("definition"))
            if pools:
                errs.append("选股范围用了观察池或自建池（本机的池子平台上没有）：改成全 A、板块或公共池再发布")
        else:
            res = check_formula(item.get("source"), item.get("params"))
            if not res["ok"]:
                e = res["error"]
                errs.append("公式不对：" + (f"第 {e['line']} 行第 {e['col']} 列：" if e.get("line") else "") + e["message"])
        return errs

    def _url(self) -> str:
        return (self.market.cfg.market.url or "").rstrip("/")

    def _link(self, kind: str, lid: int) -> dict | None:
        with self.db.read() as c:
            r = c.execute("SELECT * FROM published WHERE kind=? AND local_id=? AND market=?", (kind, int(lid), self._url())).fetchone()
        return dict(r) if r else None

    def _links(self) -> list[dict]:
        with self.db.read() as c:
            return [dict(r) for r in c.execute("SELECT * FROM published WHERE market=?", (self._url(),)).fetchall()]

    def _save_link(self, kind: str, lid: int, source_id: int, work_id, version: int) -> None:
        with self.db.write() as c:
            c.execute("""INSERT INTO published (kind, local_id, market, source_id, work_id, version, updated_at) VALUES (?,?,?,?,?,?,?)
                         ON CONFLICT (kind, local_id) DO UPDATE SET market=excluded.market, source_id=excluded.source_id,
                           work_id=excluded.work_id, version=excluded.version, updated_at=excluded.updated_at""",
                      (kind, int(lid), self._url(), int(source_id), work_id, int(version),
                       self.clock.now().isoformat(timespec="seconds")))

    def forget(self, kind: str, lid) -> None:
        """本机作品删了：对应关系也删（平台上的作品不动，在开发者中心里管）。"""
        with self.db.write() as c:
            c.execute("DELETE FROM published WHERE kind=? AND local_id=?", (kind, int(lid)))

    def local_state(self) -> dict:
        """本机作品的发布状态（列表上显示用，不连市场）：{"<kind>:<本机 id>": {work_id, version, changed}}。"""
        out = {}
        vers = {("strategy", s["id"]): s["version"] for s in self.strategies.list()["items"]}
        vers.update({(f["kind"], f["id"]): f["version"] for f in self.formulas.list()["items"]})
        for ln in self._links():
            v = vers.get((ln["kind"], ln["local_id"]))
            if v is None:
                continue
            out[f"{ln['kind']}:{ln['local_id']}"] = {"work_id": ln["work_id"], "version": ln["version"], "changed": v != ln["version"]}
        return out

    # ------------------------------------------------------------------ 市场
    def developer(self) -> dict:
        out = self.market.request("GET", "/publish/v1/developer")
        links = {ln["work_id"]: ln for ln in self._links() if ln["work_id"]}
        names = {("strategy", s["id"]): (s["name"], s["version"]) for s in self.strategies.list()["items"]}
        names.update({(f["kind"], f["id"]): (f["name"], f["version"]) for f in self.formulas.list()["items"]})
        for w in out.get("works") or []:
            ln = links.get(w["id"])
            nv = names.get((ln["kind"], ln["local_id"])) if ln else None
            w["local"] = ({"kind": ln["kind"], "id": ln["local_id"], "name": nv[0], "changed": nv[1] != ln["version"]}
                          if ln and nv else None)
        base = self._url()
        out["web"] = {k: base + v for k, v in (out.get("web") or {}).items() if isinstance(v, str) and v.startswith("/#/")}
        return out

    def status(self, kind: str, lid) -> dict:
        """一个本机作品的发布状态：没发布过 / 平台上作品的审核进度、在线版本、退回原因；本机有没有新改动。"""
        item = self._local(kind, lid)
        ln = self._link(kind, item["id"])
        out = {"kind": kind, "id": item["id"], "name": item["name"], "version": item["version"], "precheck": self.precheck(kind, item),
               "published": None, "work": None, "changed": False}
        if ln:
            out["published"] = {"source_id": ln["source_id"], "work_id": ln["work_id"], "version": ln["version"]}
            out["changed"] = item["version"] != ln["version"]
            if ln["work_id"]:
                try:
                    out["work"] = self.market.request("GET", f"/publish/v1/works/{int(ln['work_id'])}")
                except ApiError as e:
                    if e.code != "not_found":
                        raise
        return out

    def publish(self, kind: str, lid, form: dict) -> dict:
        """上传定义（新建或更新平台上的私有内容）→ 新建或修改作品 → 提交审核。返回 {work, submit}；submit 可能是 {state: backtesting}。"""
        item = self._local(kind, lid)
        errs = self.precheck(kind, item)
        if errs:
            raise ApiError("precheck", "；".join(errs), 400, errors=errs)
        form = form if isinstance(form, dict) else {}
        ln = self._link(kind, item["id"])
        body = {"kind": kind, "source_id": ln["source_id"] if ln else None, "name": item["name"], "note": item.get("note") or ""}
        if kind == "strategy":
            body["definition"] = item["definition"]
        else:
            body.update(source=item["source"], params=item.get("params") or [], pane=item.get("pane") or "sub")
        src = self.market.request("POST", "/publish/v1/sources", body)
        intro = {k: form[k] for k in INTRO if k in form}     # 已有作品：只改带来的介绍字段（提交新版本时不带，作品名不跟着本机名字变）
        work = None
        wid = ln["work_id"] if ln and not src.get("created") else None
        if wid:
            try:
                work = self.market.request("PUT", f"/publish/v1/works/{int(wid)}", intro) if intro else self.work(wid)
            except ApiError as e:
                if e.code != "not_found":
                    raise
                work = None
            if work and "pricing" in form and form["pricing"] != work.get("pricing"):
                work = self.market.request("PUT", f"/publish/v1/works/{int(wid)}/price", {"pricing": form["pricing"]})
        if work is None:
            try:
                work = self.market.request("POST", "/publish/v1/works",
                                           {**intro, "name": intro.get("name") or item["name"], "kind": kind, "source_id": src["id"],
                                            "pricing": form.get("pricing")})
            except ApiError as e:                    # 上次建好了作品但本机没记上（例如断网）：按私有内容找回来
                if e.code != "exists":
                    raise
                work = next((w for w in self.works()["items"] if w["kind"] == kind and w["source_id"] == src["id"]), None)
                if work is None:
                    raise
                if intro:
                    work = self.market.request("PUT", f"/publish/v1/works/{int(work['id'])}", intro)
        self._save_link(kind, item["id"], src["id"], work["id"], item["version"])
        return {"work": work, "submit": self.submit(work["id"])}

    def submit(self, wid, retry: bool = False) -> dict:
        return self.market.request("POST", f"/publish/v1/works/{int(wid)}/submit", {"retry": True} if retry else {},
                                   timeout=SUBMIT_TIMEOUT)

    def works(self) -> dict:
        return self.market.request("GET", "/publish/v1/works")

    def work(self, wid) -> dict:
        return self.market.request("GET", f"/publish/v1/works/{int(wid)}")

    def update(self, wid, body: dict) -> dict:
        return self.market.request("PUT", f"/publish/v1/works/{int(wid)}", {k: body[k] for k in INTRO if k in body})

    def price(self, wid, pricing) -> dict:
        return self.market.request("PUT", f"/publish/v1/works/{int(wid)}/price", {"pricing": pricing})

    def cancel(self, wid) -> dict:
        return self.market.request("POST", f"/publish/v1/works/{int(wid)}/cancel", {})

    def offline(self, wid, off: bool) -> dict:
        return self.market.request("POST", f"/publish/v1/works/{int(wid)}/offline", {"offline": bool(off)})

    def delete(self, wid) -> dict:
        out = self.market.request("DELETE", f"/publish/v1/works/{int(wid)}")
        with self.db.write() as c:
            c.execute("UPDATE published SET work_id=NULL WHERE work_id=? AND market=?", (int(wid), self._url()))
        return out

    def add_image(self, data_url: str) -> dict:
        if not (isinstance(data_url, str) and data_url.startswith("data:image/") and len(data_url) < 1_200_000):
            raise ApiError("bad_value", "截图要是 PNG、JPEG、WebP，最大 800 KB", 400)
        return self.market.request("POST", "/publish/v1/images", {"data": data_url}, timeout=60.0)

    def image(self, iid) -> tuple[bytes, str]:
        return self.market.fetch(f"/publish/v1/images/{int(iid)}", limit=1 << 20)

    # ------------------------------------------------------------------ 插件包（第 3 批）
    def packages(self) -> dict:
        return self.market.request("GET", "/publish/v1/plugin-packages")

    def upload_package(self, filename: str, raw: bytes) -> dict:
        if not raw:
            raise ApiError("bad_package", "插件包是空的", 400)
        if len(raw) > PACKAGE_MAX:
            raise ApiError("too_large", f"插件包最大 {PACKAGE_MAX >> 20} MB", 400)
        name = str(filename or "plugin.atlaspkg").replace("\\", "/").rsplit("/", 1)[-1][:120]
        return self.market.request("POST", "/publish/v1/plugin-packages",
                                   {"filename": name, "data": base64.b64encode(raw).decode("ascii")}, timeout=120.0)
