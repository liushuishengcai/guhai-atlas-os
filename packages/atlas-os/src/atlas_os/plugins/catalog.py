"""插件信息（O2 第 2 批）。

PluginInfo 和 _pages 拷自平台 atlas_platform/plugins/catalog.py（提交 2d95cad），改动：
- 去掉 is_ai（AI 类按次计费，开源版没有）；用户定时任务的设置说明去掉 AI 额度；
- 要用户同意的权限加上联网（network:<域名>，D19），说明文字用 atlas_core 的 permission_text；
- 加 network、os、requires_ranges、datasources、notifiers（本机插件的扩展点，D18）；summary 多给许可证、系统、联网、出现位置。
扫描目录的 Catalog 不拷：开源版的插件从「我的插件」安装，由 plugins.manager 按安装记录加载。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from atlas_core.plugin.manifest import is_network, job_times, needs_grant, permission_text


@dataclass
class PluginInfo:
    id: str
    name: str
    version: str
    root: Path
    raw: dict
    pages: list[dict] = field(default_factory=list)

    @property
    def kinds(self) -> list[str]:
        return sorted((self.raw.get("provides") or {}).keys()) or (["indicator"] if self.raw.get("kind") else [])

    @property
    def group(self) -> str | None:
        nav = self.raw.get("navigation")
        return nav.get("group") if isinstance(nav, dict) else None

    @property
    def order(self) -> int:
        nav = self.raw.get("navigation")
        return int(nav.get("order", 100)) if isinstance(nav, dict) else 100

    @property
    def periods(self) -> list[str]:
        """引擎支持的周期（图层只在这些周期下能叠加）。"""
        eng = (self.raw.get("provides") or {}).get("engine")
        return list(eng.get("periods") or []) if isinstance(eng, dict) else []

    @property
    def layer_entry(self) -> str | None:
        lay = (self.raw.get("provides") or {}).get("layer")
        return lay.get("entry") if isinstance(lay, dict) else None

    PLACE_NAMES = {"holdings": "我的持仓", "watchlist": "观察池", "decision": "今日决策", "screen": "条件选股"}

    @property
    def places(self) -> list[str]:
        """装上以后出现在哪里（按清单的扩展点算，插件改不了平台页面，只在这些位置多出来功能）。"""
        out = []
        prov = self.raw.get("provides") or {}
        if prov.get("layer"):
            out.append("K 线图的指标面板")
        for c in self.columns:
            out.append(self.PLACE_NAMES.get(c.get("place"), str(c.get("place"))) + "表格的列")
        for c in self.cards:
            out.append(self.PLACE_NAMES.get(c.get("place"), str(c.get("place"))) + "页的卡片")
        for p in self.pages:
            if p.get("nav"):
                out.append("导航里的页面「" + str(p.get("title")) + "」")
        if self.screeners:
            out.append("条件选股的选股条件")
        if self.user_jobs:
            out.append("「插件中心 → 我的」里的自动运行")
        if self.datasources:
            out.append("本机设置里的数据来源")
        if self.notifiers:
            out.append("本机设置里的推送渠道")
        seen = set()
        return [x for x in out if not (x in seen or seen.add(x))]

    @property
    def layer_parent(self) -> str | None:
        """图层挂在哪个插件的图层下面（同一个设置里开关，例如买卖点挂在画线下面）。"""
        lay = (self.raw.get("provides") or {}).get("layer")
        return lay.get("parent") if isinstance(lay, dict) and isinstance(lay.get("parent"), str) else None

    @property
    def requires(self) -> list[str]:
        req = self.raw.get("requires") or {}
        return sorted((req.get("plugins") or {}).keys()) if isinstance(req, dict) else []

    @property
    def columns(self) -> list[dict]:
        """扩展点「持仓表的列」「观察池的列」（清单 provides.column）。"""
        col = (self.raw.get("provides") or {}).get("column")
        return [c for c in (col if isinstance(col, list) else [col] if col else []) if isinstance(c, dict)]

    def column(self, cid: str) -> dict | None:
        return next((c for c in self.columns if c.get("id") == cid), None)

    @property
    def settings(self) -> list[dict]:
        """用户对这个插件的设置项：清单顶层 settings 加各个列的 options（同名的以先出现的为准），
        再加给「用户定时任务」生成的两项：自动运行开关（auto@任务，默认关）和运行时间（time@任务，5 分钟一档）。"""
        out, seen = [], set()
        for o in list(self.raw.get("settings") or []) + [o for c in self.columns for o in c.get("options") or []] + self.user_job_settings():
            if isinstance(o, dict) and o.get("key") not in seen:
                seen.add(o.get("key"))
                out.append(o)
        return out

    @property
    def user_jobs(self) -> list[dict]:
        """用户定时任务：面向用户（audience: installed）又有 schedule 的任务。在「我的插件」里打开自动运行（默认关）：
        一天一次的（schedule 是一个时刻）还能自己选时间，清单里的时刻只是默认时间；一天多轮的（一组时刻或定频）时刻照清单，只管开关。
        → [{id, title, default: HH:MM, timed: 能不能选时间}]"""
        out = []
        for j in self.jobs:
            if j.get("audience") == "installed" and j.get("schedule"):
                times = job_times(j)
                t = times[0] if times else "09:30"
                hh, mm = t.split(":")
                out.append({"id": j.get("id", "run"), "title": str(j.get("title") or ""), "default": f"{hh}:{int(mm) // 5 * 5:02d}",
                            "timed": isinstance(j.get("schedule"), str)})
        return out

    def user_job_settings(self) -> list[dict]:
        out = []
        many = len(self.user_jobs) > 1
        for j in self.user_jobs:
            name = (j["title"] or j["id"]) if many else ""
            out.append({"key": f"auto@{j['id']}", "label": "自动运行" + (f"（{name}）" if name else ""), "type": "bool", "default": False,
                        "help": ("打开后每个交易日在下面的时间自动运行一次" if j["timed"] else "打开后每个交易日按插件的时刻自动运行")
                        + "；不打开就只在你自己点「运行」时运行", "platform": True})
            if not j["timed"]:
                continue
            out.append({"key": f"time@{j['id']}", "label": "运行时间" + (f"（{name}）" if name else ""), "type": "time",
                        "default": j["default"], "help": "北京时间，5 分钟一档（06:00–22:55）", "platform": True})
        return out

    @property
    def cards(self) -> list[dict]:
        """扩展点「今日决策卡片」（清单 provides.card）。"""
        c = (self.raw.get("provides") or {}).get("card")
        return [x for x in (c if isinstance(c, list) else [c] if c else []) if isinstance(x, dict)]

    @property
    def screeners(self) -> list[dict]:
        """扩展点「选股器」（清单 provides.screener）：条件选股页面里列出来。"""
        sc = (self.raw.get("provides") or {}).get("screener")
        return [x for x in (sc if isinstance(sc, list) else [sc] if sc else []) if isinstance(x, dict)]

    def screener(self, sid: str) -> dict | None:
        return next((x for x in self.screeners if x.get("id") == sid), None)

    @property
    def datas(self) -> list[dict]:
        """插件的数据函数（清单 provides.data）：插件页面、卡片取服务器上算好的数据。"""
        d = (self.raw.get("provides") or {}).get("data")
        return [x for x in (d if isinstance(d, list) else [d] if d else []) if isinstance(x, dict)]

    def data(self, did: str) -> dict | None:
        return next((x for x in self.datas if x.get("id") == did), None)

    @property
    def jobs(self) -> list[dict]:
        job = (self.raw.get("provides") or {}).get("job")
        return [j for j in (job if isinstance(job, list) else [job] if job else []) if isinstance(j, dict)]

    @property
    def grants(self) -> list[str]:
        """安装时要用户同意的权限（个人数据、发消息、联网）。"""
        return sorted(p for p in set(self.raw.get("permissions") or []) if needs_grant(p))

    @property
    def network(self) -> list[str]:
        """能连的域名（network:<域名> 权限；只给本机插件）。"""
        return [p.split(":", 1)[1] for p in self.raw.get("permissions") or [] if is_network(p)]

    @property
    def os(self) -> list[str]:
        req = self.raw.get("requires") if isinstance(self.raw.get("requires"), dict) else {}
        return list(req.get("os") or [])

    @property
    def requires_ranges(self) -> dict[str, str]:
        req = self.raw.get("requires") if isinstance(self.raw.get("requires"), dict) else {}
        return dict(req.get("plugins") or {})

    @property
    def datasources(self) -> list[dict]:
        """扩展点「数据源」（清单 provides.datasource，只给本机插件）。"""
        d = (self.raw.get("provides") or {}).get("datasource")
        return [x for x in (d if isinstance(d, list) else [d] if d else []) if isinstance(x, dict)]

    @property
    def notifiers(self) -> list[dict]:
        """扩展点「推送渠道」（清单 provides.notifier，只给本机插件）。"""
        n = (self.raw.get("provides") or {}).get("notifier")
        return [x for x in (n if isinstance(n, list) else [n] if n else []) if isinstance(x, dict)]

    def web_files(self) -> set[str]:
        """前端可以取的文件：页面、图层、列的入口（相对插件根目录）。"""
        out = {p["entry"] for p in self.pages}
        layer = (self.raw.get("provides") or {}).get("layer")
        for it in (layer if isinstance(layer, list) else [layer] if layer else []):
            if isinstance(it, dict) and isinstance(it.get("entry"), str):
                out.add(it["entry"])
        out.update(c["web"] for c in self.columns if isinstance(c.get("web"), str))
        out.update(c["web"] for c in self.cards if isinstance(c.get("web"), str))
        return out

    def summary(self) -> dict:
        # description：清单里的插件介绍（K 线「指标」面板取第一句当一行说明）
        return {"id": self.id, "name": self.name, "version": self.version, "kinds": self.kinds,
                "description": " ".join(str(self.raw.get("description") or "").split()),
                "risk_level": self.raw.get("risk_level"), "publisher": self.raw.get("publisher"),
                "group": self.group, "requires": self.requires, "periods": self.periods, "layer": self.layer_entry, "layer_parent": self.layer_parent,
                "pages": [{k: p[k] for k in ("id", "title", "nav", "tdx")} for p in self.pages],
                "columns": [{k: c.get(k) for k in ("id", "place", "title", "headers", "web")} for c in self.columns],
                "cards": [{k: c.get(k) for k in ("id", "place", "title")} for c in self.cards],
                "settings": self.settings, "grants": [{"key": g, "text": permission_text(g)} for g in self.grants],
                "jobs": [{"id": j.get("id", "run"), "times": job_times(j)} for j in self.jobs],
                "screeners": [{"id": x.get("id"), "title": x.get("title")} for x in self.screeners],
                "license": self.raw.get("license"), "os": self.os, "network": self.network, "places": self.places,
                "runtime": self.raw.get("runtime", "declarative"),
                "datasources": [{"id": x.get("id"), "title": x.get("title"), "serves": x.get("serves")} for x in self.datasources],
                "notifiers": [{"id": x.get("id"), "title": x.get("title")} for x in self.notifiers]}


def local_issues(raw: dict) -> list[str]:
    """atlas_core 清单校验以外、本机另外查的：数据源的设置项 fields（同推送渠道的规则；O3 时收进 atlas-core）。"""
    from .fields import valid_fields
    d = (raw.get("provides") or {}).get("datasource") if isinstance(raw.get("provides"), dict) else None
    out = []
    for i, it in enumerate(d if isinstance(d, list) else [d] if d else []):
        if isinstance(it, dict) and not valid_fields(it.get("fields")):
            out.append(f"provides.datasource[{i}].fields：最多 8 个设置项 [{{key: 小写, label: ≤20 字, type: text|secret|url, "
                       "required: true/false, help}]，key 不重复")
    return out


def _pages(raw: dict) -> list[dict]:
    spec = (raw.get("provides") or {}).get("page")
    items = spec if isinstance(spec, list) else [spec] if spec else []
    out = []
    for it in items:
        out.append({"id": it["id"], "title": it["title"].strip(), "entry": it["entry"], "icon": it.get("icon", "grid"),
                    "roles": list(it.get("roles", [])), "mobile": it.get("mobile", True), "tdx": it.get("tdx", True),
                    "nav": it.get("nav", True)})
    return out
