"""插件清单（manifest）解析与校验（需求文档 7.2、7.3、7.5、3.4）。

校验只做「清单本身是否合规」：字段、取值、交叉约束、引用的文件是否存在。
是否给予「受信任」等级由管理员代码审查决定，不在这里。

开源单机版用的新字段（2026-12-03 产品负责人定 D18，只增不改）：
- runtime: local —— 在用户自己电脑上运行的代码插件，能力和 trusted 一样、按权限管（D19）；scope 可不写（单机只有一个用户）；
- provides.datasource（数据源：K 线、报价、证券表）、provides.notifier（推送渠道）—— 只给 runtime: local；
- 权限 network:<域名>（可写 *.域名 含子域名）—— 插件要联网时逐个声明，只给 runtime: local，装的时候用户同意；
- license（许可证，SPDX 写法，例如 MIT）、requires.os（[windows, macos, linux] 里的几个）—— 说明性字段，平台和单机版都认。
runtime: local、datasource / notifier、network:<域名> 只有调用方传 local=True（开源单机版）时才认；平台不传，
照旧当作不认识的取值报错（平台上的插件按原规则审核，不受影响）。
- runtime: remote（O3 第 3 批，D29、D30）—— 远程插件的「显示包」：平台把上线的平台插件打成只含前端文件的包、签名后给开源版装，
  计算在平台上（开源版附设备令牌转发）。清单照原样（入口只是名字，代码不随包下发），能声明的扩展点和受信任插件一样；
  不能带数据源、推送渠道、联网权限，不要求金样测试。也只在 local=True 时认；开源版不在本机运行它（CODE_RUNTIMES 不含 remote）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PLUGIN_TYPES = ("engine", "indicator", "layer", "screener", "block", "strategy", "page", "job", "ai")
EXTRA_PROVIDES = ("analysis", "column", "data", "card")   # 7.2 示例里的分析方法；column＝扩展点「持仓表的列」「观察池的列」，
                                                          # card＝扩展点「今日决策卡片」（7.4）
COLUMN_PLACES = ("holdings", "watchlist")
CARD_PLACES = ("decision", "holdings", "watchlist")    # 今日总览·今日决策；我的持仓（持仓表上方）；观察池（表上方）
JOB_AFTER = ("daily_data", "minute_data")               # 插件定时任务可以排在这些平台任务之后（当天成功才跑）
RISK_LEVELS = ("tool", "analysis", "signal")
AI_TIERS = ("small", "medium", "large")
RUNTIMES = ("trusted", "engine")
LOCAL = "local"                                           # 开源单机版的本机代码插件（D18；validate(local=True) 才认）
CODE_RUNTIMES = ("trusted", LOCAL)                        # 能带代码入口、能用受信任能力的运行等级（在哪儿运行代码）
REMOTE = "remote"                                         # 开源单机版装的远程插件显示包（validate(local=True) 才认）
_CAPABLE = CODE_RUNTIMES + (REMOTE,)                      # 清单能声明受信任能力的（remote 的能力在平台上执行）
LOCAL_PROVIDES = ("datasource", "notifier")               # 只给本机插件的扩展点
DATASOURCE_SERVES = ("daily", "minute", "quotes", "securities")   # 数据源能提供的：日线、分钟线、实时报价、证券表
NOTIFIER_FIELD_TYPES = ("text", "secret", "url")          # 推送渠道的设置项（secret：机器人密钥这类，界面上遮住）
OS_NAMES = ("windows", "macos", "linux")
SCOPES = ("shared", "per_user")
PERIODS = ("1m", "5m", "15m", "30m", "60m", "1d", "1w", "1mo", "1q", "1y")
METER_UNITS = ("symbol_day", "call", "run", "content")      # 3.4.2，上传者只能从这里选
PLOT_TYPES = ("line", "histogram", "marker", "text", "area", "hline", "band", "candle_color")
PLOT_PANES = ("main", "sub")
MARKER_SHAPES = ("arrowUp", "arrowDown", "circle", "square", "triangle")
# 导航分组（需求文档 2.4）：插件页面只能挂在这几个分组下；顺序就是导航里的顺序
NAV_GROUPS = {"overview": "今日总览", "trade": "交易管理", "market": "市场盘面", "research": "研究中心",
              "info": "信息中心", "create": "策略与创作", "me": "我的"}
PAGE_ROLES = ("developer", "reviewer", "admin", "admin_ops", "admin_finance")
_PAGE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

# 个人数据权限：需用户单独授权；scope=shared 的插件不得申请（结果全站共享，不能依赖个人数据）
PERSONAL_PERMISSIONS = frozenset({
    "read:holdings", "read:watchlist", "read:pools", "read:oplog", "write:watchlist", "write:alerts",
})
KNOWN_PERMISSIONS = PERSONAL_PERMISSIONS | frozenset({
    "read:bars", "read:quotes", "read:securities", "read:financials", "read:market_stats",
    "read:news", "read:calendar", "read:macro", "read:facts", "write:results",
    "storage", "notify", "ai:invoke", "write:public_pool", "read:knowledge",
})

# 安装时要用户逐条同意的权限（个人数据、给用户发消息）；界面用这里的中文说明
GRANT_PERMISSIONS = PERSONAL_PERMISSIONS | frozenset({"notify"})
PERMISSION_NAMES = {
    "read:holdings": "读取你的持仓（代码、买入日、成本、数量）",
    "read:watchlist": "读取你的观察池（股票和你写的买卖条件）和总资产（核对单笔买入占成交的比例）",
    "read:pools": "读取你的自建股票池",
    "read:oplog": "读取你的持仓交易台账",
    "write:watchlist": "往你的观察池里加股票",
    "write:alerts": "替你设置提醒",
    "notify": "给你发站内消息（以后也会经你开通的推送渠道发送）",
}
# 联网权限（D18，只给 runtime: local）：network:域名 或 network:*.域名（含子域名）
_NETWORK = re.compile(r"^network:(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def is_network(perm: str) -> bool:
    return isinstance(perm, str) and bool(_NETWORK.match(perm))


def needs_grant(perm: str) -> bool:
    """安装时要用户逐条同意的权限：个人数据、发消息、联网。"""
    return perm in GRANT_PERMISSIONS or is_network(perm)


def permission_text(perm: str) -> str:
    """权限的中文说明（安装确认界面用）。"""
    if is_network(perm):
        host = perm.split(":", 1)[1]
        return f"连接网络：{host[2:]} 及其子域名" if host.startswith("*.") else f"连接网络：{host}"
    return PERMISSION_NAMES.get(perm, perm)

JOB_AUDIENCE = ("installed",)              # 任务面向谁：装了这个插件、有使用权、同意了授权的用户

_ID = re.compile(r"^(?P<pub>[a-z0-9][a-z0-9-]{1,38})/[a-z0-9][a-z0-9-]{1,63}$")
_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")
_RANGE = re.compile(r"^\s*(>=|<=|>|<|==|\^|~)?\s*\d+(\.\d+){0,2}\s*$")
_PY_ENTRY = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
_BLOCK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_REF_SYMBOL = re.compile(r"^(sh|sz|bj)\d{6}$")
_LICENSE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]{0,39}( (AND|OR|WITH) [A-Za-z0-9][A-Za-z0-9.+-]{0,39}){0,3}$")


@dataclass(frozen=True)
class Issue:
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass
class Manifest:
    raw: dict
    root: Path | None = None
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    @property
    def id(self) -> str:
        return self.raw.get("id", "")

    @property
    def version(self) -> str:
        return str(self.raw.get("version", ""))

    @property
    def declarative(self) -> bool:
        return self.raw.get("kind") == "declarative-indicator"

    def provides(self, kind: str) -> Any:
        return (self.raw.get("provides") or {}).get(kind)

    @property
    def network(self) -> list[str]:
        """声明的联网域名（network:<域名> 去掉前缀；*.域名 原样保留）。"""
        return [p.split(":", 1)[1] for p in self.raw.get("permissions") or [] if is_network(p)]


class ManifestError(ValueError):
    def __init__(self, issues: list[Issue]):
        super().__init__("; ".join(map(str, issues)))
        self.issues = issues


def load_manifest(path: str | Path, *, strict: bool = True, local: bool = False) -> Manifest:
    """读取并校验 manifest.yaml。strict=True 时有问题直接抛 ManifestError。local=True：开源单机版（认 runtime: local 等）。"""
    p = Path(path)
    if p.is_dir():
        p = p / "manifest.yaml"
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    m = Manifest(raw=raw if isinstance(raw, dict) else {}, root=p.parent)
    if not isinstance(raw, dict):
        m.issues.append(Issue("$", "清单必须是映射"))
    else:
        m.issues.extend(validate(raw, root=p.parent, local=local))
    if strict and m.issues:
        raise ManifestError(m.issues)
    return m


def validate(raw: dict, *, root: Path | None = None, local: bool = False) -> list[Issue]:
    """local=True：开源单机版，另外认 runtime: local、provides.datasource / notifier、权限 network:<域名>（D18）。"""
    out: list[Issue] = []
    err = lambda path, msg: out.append(Issue(path, msg))

    pid = raw.get("id")
    mid = _ID.match(pid) if isinstance(pid, str) else None
    if not mid:
        err("id", "应为「上传账号/插件名」，小写字母、数字、连字符")
    pub = raw.get("publisher")
    if not isinstance(pub, str) or not pub:
        err("publisher", "必填")
    elif mid and mid.group("pub") != pub:
        err("publisher", f"必须与 id 前缀一致（{mid.group('pub')}）")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 40:
        err("name", "必填，不超过 40 字")
    if not isinstance(raw.get("version"), str) or not _SEMVER.match(raw["version"]):
        err("version", "必须是语义化版本号，例如 1.6.19（写成字符串）")
    if raw.get("risk_level") not in RISK_LEVELS:
        err("risk_level", f"必须是 {'/'.join(RISK_LEVELS)} 之一")

    perms = raw.get("permissions", [])
    if not isinstance(perms, list) or not all(isinstance(x, str) for x in perms):
        err("permissions", "必须是字符串列表")
        perms = []
    # AI 类插件按次计价的档位（2026-11-28）：small / medium / large，每档多少积分在平台后台设；调 AI 又按用户跑的插件要写
    if "ai_tier" in raw and raw["ai_tier"] not in AI_TIERS:
        err("ai_tier", f"必须是 {'/'.join(AI_TIERS)} 之一")
    # 没写 ai_tier 不算清单错误（已上线的旧版本照常加载，计费按中档）；新提交的版本由审核检查要求写（plugins/review.py）
    is_local = local and raw.get("runtime") == LOCAL
    for i, x in enumerate(perms):
        if is_network(x):
            if not is_local:
                err(f"permissions[{i}]", f"联网权限 {x} 只给开源单机版的本机插件（runtime: local）")
        elif x.startswith("network:"):
            err(f"permissions[{i}]", "联网权限写成 network:域名（例如 network:qyapi.weixin.qq.com，或 network:*.example.com 含子域名）")
        elif x not in KNOWN_PERMISSIONS:
            err(f"permissions[{i}]", f"未知权限 {x}")
    if len(set(perms)) != len(perms):
        err("permissions", "有重复项")

    lic = raw.get("license")
    if lic is not None and not (isinstance(lic, str) and _LICENSE.match(lic)):
        err("license", "许可证用 SPDX 写法，例如 MIT、Apache-2.0、GPL-3.0-only，或 proprietary（不开源）")

    if raw.get("kind") == "declarative-indicator":
        _validate_declarative(raw, root, err)
    elif "kind" in raw:
        err("kind", "目前只支持 declarative-indicator")
    else:
        _validate_coded(raw, root, perms, err, local)

    if "pricing" in raw and raw["pricing"] is not None:
        _validate_pricing(raw["pricing"], err)

    req = raw.get("requires")
    if req is not None:
        if not isinstance(req, dict):
            err("requires", "必须是映射")
        else:
            core = req.get("core")
            if core is not None and not _valid_range(core):
                err("requires.core", "版本范围写法不对，例如 \">=1.0\" 或 \">=1.0,<2\"")
            deps = req.get("plugins", {})
            if not isinstance(deps, dict) or not all(isinstance(k, str) and _ID.match(k) and _valid_range(v)
                                                    for k, v in deps.items()):
                err("requires.plugins", "应为 {插件 id: 版本范围}")
            opt = req.get("optional", {})
            if not isinstance(opt, dict) or not all(isinstance(k, str) and _ID.match(k) and _valid_range(v) for k, v in opt.items()):
                err("requires.optional", "应为 {插件 id: 版本范围}")
            elif set(opt) & set(deps if isinstance(deps, dict) else {}):
                err("requires.optional", "同一个插件不能既是依赖又是可选依赖")
            oses = req.get("os")
            if oses is not None and not (isinstance(oses, list) and oses and all(o in OS_NAMES for o in oses)
                                         and len(set(oses)) == len(oses)):
                err("requires.os", f"能运行的系统列表，可选 {', '.join(OS_NAMES)}（不写＝都能运行）")
    return out


def _valid_range(spec: Any) -> bool:
    return isinstance(spec, str) and bool(spec.strip()) and all(_RANGE.match(s) for s in spec.split(","))


def _file_ok(root: Path | None, rel: Any) -> bool:
    if not isinstance(rel, str) or not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return False
    return root is None or (root / rel).exists()


def _validate_coded(raw: dict, root: Path | None, perms: list[str], err, local: bool = False) -> None:
    runtime = raw.get("runtime")
    allowed = RUNTIMES + ((LOCAL, REMOTE) if local else ())
    if runtime not in allowed:
        err("runtime", f"必须是 {'/'.join(allowed)} 之一")
    # 本机插件（单机只有一个用户）可以不写 scope，按 per_user
    scope = raw.get("scope", "per_user" if local and runtime == LOCAL else None)
    if scope not in SCOPES:
        err("scope", f"必须是 {'/'.join(SCOPES)} 之一")
    elif scope == "shared":
        bad = sorted(set(perms) & PERSONAL_PERMISSIONS)
        if bad:
            err("scope", f"shared 插件结果全站共享，不能申请个人数据权限 {bad}；需要个人数据请声明 per_user")

    prov = raw.get("provides")
    if not isinstance(prov, dict) or not prov:
        err("provides", "至少提供一种类型")
        return
    for kind, spec in prov.items():
        path = f"provides.{kind}"
        if kind in LOCAL_PROVIDES and local:
            if runtime != LOCAL:
                err(path, "数据源、推送渠道只给开源单机版的本机插件（runtime: local）")
        elif kind not in PLUGIN_TYPES + EXTRA_PROVIDES:
            err(path, f"未知类型，可选 {', '.join(PLUGIN_TYPES)}")
            continue
        items = spec if isinstance(spec, list) else [spec]
        for j, it in enumerate(items):
            ip = f"{path}[{j}]" if isinstance(spec, list) else path
            if not isinstance(it, dict):
                err(ip, "必须是映射")
                continue
            entries = {k: v for k, v in it.items() if k == "entry" or kind == "analysis"}
            if not entries and kind != "card":           # 卡片没有自己的入口：数据来自本插件的数据函数，前端是 web
                err(ip, "缺少 entry")
            for k, v in entries.items():
                if kind in ("layer", "page"):
                    if not (isinstance(v, str) and v.endswith((".js", ".mjs"))):
                        err(f"{ip}.{k}", "前端入口必须是 .js 文件")
                    elif not _file_ok(root, v):
                        err(f"{ip}.{k}", f"文件不存在：{v}")
                elif not (isinstance(v, str) and _PY_ENTRY.match(v)):
                    err(f"{ip}.{k}", "入口写法应为 模块:函数")
            if runtime == "engine" and kind not in ("layer", "page"):
                # 用户插件只能用公式、积木、声明式指标，平台不运行用户代码（5.2、7.5）
                err(ip, "runtime=engine 的插件不能带代码入口；代码插件只能由运营方账号上传并申请 trusted")
            if kind == "engine":
                per = it.get("periods")
                if not isinstance(per, list) or not per or any(p not in PERIODS for p in per):
                    err(f"{ip}.periods", f"必须是非空列表，可选 {', '.join(PERIODS)}")
                for flag in ("incremental", "repaints"):
                    if not isinstance(it.get(flag, False), bool):
                        err(f"{ip}.{flag}", "必须是 true/false")
                # 多周期输入：计算时还要哪些周期的 K 线（平台放在 ctx.series）
                inp = it.get("inputs", [])
                if not isinstance(inp, list) or any(p not in PERIODS for p in inp):
                    err(f"{ip}.inputs", f"必须是周期列表，可选 {', '.join(PERIODS)}")
                # 参照行情：计算时还要哪些固定代码的 K 线（例如上证指数日线判逆势），不复权，平台放在 ctx.refs
                refs = it.get("refs", [])
                if not isinstance(refs, list) or len(refs) > 4 or any(
                        not isinstance(r, dict) or not isinstance(r.get("symbol"), str) or not _REF_SYMBOL.match(r["symbol"])
                        or r.get("period") not in PERIODS for r in refs):
                    err(f"{ip}.refs", "参照行情列表（最多 4 个）：[{symbol: sh000001, period: 1d}]")
                # 跨轮缓存：symbol＝平台按「插件版本 + 复权 + 股票」替插件保管一个缓存（ctx.state）
                if it.get("state", "none") not in ("none", "symbol"):
                    err(f"{ip}.state", "可选 none、symbol")
                elif it.get("state") == "symbol" and runtime not in _CAPABLE:
                    err(f"{ip}.state", "只有受信任插件能用跨轮缓存")
                _validate_products(it, ip, raw, err)
                hist = it.get("history", 1000)
                if not (hist == "all" or (isinstance(hist, int) and not isinstance(hist, bool) and 20 <= hist <= 20000)):
                    err(f"{ip}.history", "用多少根 K 线：all（日线类全部历史、分钟线最近 2000 根）或 20～20000（默认 1000）")
                to = it.get("timeout", 20)
                if isinstance(to, bool) or not isinstance(to, (int, float)) or not 5 <= to <= 120:
                    err(f"{ip}.timeout", "单次计算的最长秒数，5～120（默认 20）")
            if kind == "layer" and "parent" in it:
                # 挂在哪个图层下面（例如买卖点挂在画线下面）：K 线「指标」面板里两个插件放在同一个设置里，
                # 父插件必须是依赖（装子插件会自动装上父插件；父插件可以单独用）
                deps = ((raw.get("requires") or {}).get("plugins") or {}) if isinstance(raw.get("requires"), dict) else {}
                if not isinstance(it["parent"], str) or it["parent"] not in deps:
                    err(f"{ip}.parent", "父图层插件 id，必须写在 requires.plugins 里")
            if kind == "column":
                _validate_column(it, ip, root, raw, err)
            if kind == "screener":
                _validate_screener(it, ip, raw, err)
            if kind == "data":
                _validate_data(it, ip, raw, err)
            if kind == "card":
                _validate_card(it, ip, root, raw, err)
            if kind == "datasource":
                _validate_datasource(it, ip, err)
            if kind == "notifier":
                _validate_notifier(it, ip, err)
            if kind == "block" and not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
                err(f"{ip}.id", "积木必须有 id（小写字母、数字、连字符）")
            if kind == "page":
                # 页面（7.3）：路由 id、标题、可选图标、需要的身份、手机端和通达信模式下是否显示
                if not (isinstance(it.get("id"), str) and _PAGE_ID.match(it["id"])):
                    err(f"{ip}.id", "页面必须有 id（小写字母、数字、连字符，不超过 32 位），用作路由")
                t = it.get("title")
                if not (isinstance(t, str) and t.strip() and len(t) <= 12):
                    err(f"{ip}.title", "必填，不超过 12 字（显示在导航里）")
                roles = it.get("roles", [])
                if not (isinstance(roles, list) and all(r in PAGE_ROLES for r in roles)):
                    err(f"{ip}.roles", f"必须是身份列表，可选 {', '.join(PAGE_ROLES)}")
                for flag in ("mobile", "tdx", "nav"):
                    if not isinstance(it.get(flag, True), bool):
                        err(f"{ip}.{flag}", "必须是 true/false")
                if "icon" in it and not (isinstance(it["icon"], str) and re.fullmatch(r"[a-z-]{1,20}", it["icon"])):
                    err(f"{ip}.icon", "图标名只能是小写字母和连字符（用平台图标库里的名字）")
            if kind == "job":
                _validate_job(it, ip, raw, perms, err)
                _validate_uses_data(it, ip, raw, err)
                if not isinstance(it.get("trading_days_only", True), bool):
                    err(f"{ip}.trading_days_only", "必须是 true/false")
                if not (isinstance(it.get("id", "run"), str) and _BLOCK_ID.match(it.get("id", "run"))):
                    err(f"{ip}.id", "任务 id（小写字母、数字、连字符）")
                if it.get("after") is not None and it["after"] not in JOB_AFTER:
                    err(f"{ip}.after", f"只能排在这些平台任务之后：{', '.join(JOB_AFTER)}")
                to = it.get("timeout", 3600)
                if isinstance(to, bool) or not isinstance(to, (int, float)) or not 60 <= to <= 4 * 3600:
                    err(f"{ip}.timeout", "单次运行的最长秒数，60～14400")
                w = it.get("workers", 1)
                if isinstance(w, bool) or not isinstance(w, int) or not 1 <= w <= 8:
                    err(f"{ip}.workers", "并行进程数 1～8")
                if runtime not in _CAPABLE:
                    err(ip, "定时任务只能由受信任插件提供")
    nav = raw.get("navigation")
    if nav is not None and not (isinstance(nav, dict) and nav.get("group") in NAV_GROUPS):
        err("navigation", "为 null（不新增页面）或 {group: 导航分组, order: 排序}，分组可选 "
            + "、".join(f"{k}（{v}）" for k, v in NAV_GROUPS.items()))
    elif nav is not None and not isinstance(nav.get("order", 100), int):
        err("navigation.order", "必须是整数")
    pages = prov.get("page")
    pages = pages if isinstance(pages, list) else [pages] if pages else []
    ids = [p.get("id") for p in pages if isinstance(p, dict)]
    if len(set(ids)) != len(ids):
        err("provides.page", "页面 id 重复")
    if any(isinstance(p, dict) and p.get("nav", True) for p in pages) and nav is None:
        err("navigation", "提供了要进导航的页面，必须声明挂在哪个导航分组")
    if "settings" in raw and not valid_options(raw["settings"]):
        err("settings", "插件设置：[{key, label, choices: {值: 名称}, default}] 或 [{key, label, type: bool, default}]，"
            "key 不重复（「我的插件」里自动生成设置界面，作为参数传给插件）")
    if "settings_schema" in raw and not _file_ok(root, raw["settings_schema"]):
        err("settings_schema", f"文件不存在：{raw['settings_schema']}")
    tests = raw.get("tests")
    if runtime == "trusted":
        if not (isinstance(tests, dict) and tests.get("golden")):
            err("tests.golden", "受信任插件必须带金样测试（7.3、7.8）")
        elif not _file_ok(root, tests["golden"]):
            err("tests.golden", f"目录不存在：{tests['golden']}")
    elif runtime == LOCAL and isinstance(tests, dict) and tests.get("golden") and not _file_ok(root, tests["golden"]):
        err("tests.golden", f"目录不存在：{tests['golden']}")         # 本机插件金样测试可选（写了就要有）


def _validate_column(it: dict, ip: str, root: Path | None, raw: dict, err) -> None:
    """扩展点「持仓表的列」「观察池的列」：每只股票算一份（平台按「插件版本 + 列 + 代码 + 数据版本 + 用户给的参数」缓存），
    前端文件把结果翻译成单元格。
      { id, place: holdings|watchlist, title, headers: [列名…], entry: 模块:函数, web: web/xx.js,
        inputs: [周期…]（平台放进 ctx.series：日线类全部历史、分钟线最近 2000 根）,
        uses: [{plugin, periods: [周期…]}]（被依赖插件的对外结果，放进 ctx.uses；必须写在 requires.plugins 里）,
        params: [参数名…]（例如持仓的 buy_date、cost，平台从用户自己的数据里填）, timeout }"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "列要有 id（小写字母、数字、连字符）")
    if it.get("place") not in COLUMN_PLACES:
        err(f"{ip}.place", f"可选 {', '.join(COLUMN_PLACES)}")
    t = it.get("title")
    if not (isinstance(t, str) and t.strip() and len(t) <= 12):
        err(f"{ip}.title", "必填，不超过 12 字")
    heads = it.get("headers")
    if not (isinstance(heads, list) and 1 <= len(heads) <= 8 and all(isinstance(h, str) and 0 < len(h) <= 8 for h in heads)):
        err(f"{ip}.headers", "列名列表（1～8 个，每个不超过 8 字）")
    refs = it.get("refs", [])
    if not isinstance(refs, list) or len(refs) > 4 or any(
            not isinstance(r, dict) or not isinstance(r.get("symbol"), str) or not _REF_SYMBOL.match(r["symbol"])
            or r.get("period") not in PERIODS for r in refs):
        err(f"{ip}.refs", "参照行情列表（最多 4 个）：[{symbol: sh000300, period: 1w}]")
    if it.get("state", "none") not in ("none", "symbol"):
        err(f"{ip}.state", "可选 none、symbol")
    elif it.get("state") == "symbol" and raw.get("runtime") not in _CAPABLE:
        err(f"{ip}.state", "只有受信任插件能用跨轮缓存")
    for flag in ("meta", "limits"):
        if not isinstance(it.get(flag, False), bool):
            err(f"{ip}.{flag}", "必须是 true/false")
    _validate_products(it, ip, raw, err)
    w = it.get("web")
    if not (isinstance(w, str) and w.endswith((".js", ".mjs"))):
        err(f"{ip}.web", "前端文件必须是 .js 文件")
    elif not _file_ok(root, w):
        err(f"{ip}.web", f"文件不存在：{w}")
    inp = it.get("inputs", [])
    if not isinstance(inp, list) or any(p not in PERIODS for p in inp):
        err(f"{ip}.inputs", f"必须是周期列表，可选 {', '.join(PERIODS)}")
    deps = ((raw.get("requires") or {}).get("plugins") or {}) if isinstance(raw.get("requires"), dict) else {}
    uses = it.get("uses", [])
    if not isinstance(uses, list) or any(
            not isinstance(u, dict) or u.get("plugin") not in deps or not isinstance(u.get("periods"), list)
            or not u["periods"] or any(p not in PERIODS for p in u["periods"])
            or ("symbol" in u and not (isinstance(u["symbol"], str) and _REF_SYMBOL.match(u["symbol"]))) for u in uses):
        err(f"{ip}.uses", "[{plugin: 依赖的插件 id（写在 requires.plugins 里）, periods: [周期…], symbol: 固定代码（可选）}]")
    params = it.get("params", [])
    if not isinstance(params, list) or any(p not in COLUMN_PARAMS.get(it.get("place"), ()) for p in params):
        err(f"{ip}.params", f"可选 {COLUMN_PARAMS}")
    if not valid_options(it.get("options", [])):
        err(f"{ip}.options", "[{key, label, choices: {值: 名称}, default}]（用户自己选，平台作为参数传给列函数）")
    to = it.get("timeout", 30)
    if isinstance(to, bool) or not isinstance(to, (int, float)) or not 5 <= to <= 120:
        err(f"{ip}.timeout", "单只股票计算的最长秒数，5～120（默认 30）")


def _validate_datasource(it: dict, ip: str, err) -> None:
    """扩展点「数据源」（D18，只给 runtime: local）：开源单机版从插件取 K 线、报价、证券表（和通达信本地、腾讯行情并列，
    用户在设置里排先后）。
      { id, title（≤16 字）, entry: 模块:函数, serves: [daily|minute|quotes|securities]（至少一种）, timeout: 5～120（默认 30） }
    entry(ctx) 按 ctx.params["what"] 返回对应数据；缺数据抛错，不补零、不冒充。"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "数据源要有 id（小写字母、数字、连字符）")
    t = it.get("title")
    if not (isinstance(t, str) and t.strip() and len(t) <= 16):
        err(f"{ip}.title", "必填，不超过 16 字")
    sv = it.get("serves")
    if not (isinstance(sv, list) and sv and all(x in DATASOURCE_SERVES for x in sv) and len(set(sv)) == len(sv)):
        err(f"{ip}.serves", f"提供哪些数据（至少一种，不重复）：{', '.join(DATASOURCE_SERVES)}")
    to = it.get("timeout", 30)
    if isinstance(to, bool) or not isinstance(to, (int, float)) or not 5 <= to <= 120:
        err(f"{ip}.timeout", "单次取数的最长秒数 5～120（默认 30）")


def _validate_notifier(it: dict, ip: str, err) -> None:
    """扩展点「推送渠道」（D18，只给 runtime: local）：把提醒、定时任务的消息发到企业微信、飞书、钉钉机器人等。
      { id, title（≤16 字）, entry: 模块:函数, fields: [{key, label（≤20 字）, type: text|secret|url, required, help}]（最多 8 个，
        用户在「我的插件」里填，作为 ctx.params 传给插件；secret 界面上遮住、不进日志）, timeout: 5～60（默认 15） }
    entry(ctx, message) 发送 {title, body, url}；发不出去抛错（平台记失败、不重试刷屏）。"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "推送渠道要有 id（小写字母、数字、连字符）")
    t = it.get("title")
    if not (isinstance(t, str) and t.strip() and len(t) <= 16):
        err(f"{ip}.title", "必填，不超过 16 字")
    fields = it.get("fields", [])
    ok = isinstance(fields, list) and len(fields) <= 8
    keys = set()
    for f in fields if ok else []:
        if not (isinstance(f, dict) and isinstance(f.get("key"), str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}", f["key"])
                and f["key"] not in keys and isinstance(f.get("label"), str) and 0 < len(f["label"]) <= 20
                and f.get("type", "text") in NOTIFIER_FIELD_TYPES and isinstance(f.get("required", False), bool)
                and isinstance(f.get("help", ""), str) and len(f.get("help", "")) <= 200):
            ok = False
            break
        keys.add(f["key"])
    if not ok:
        err(f"{ip}.fields", "最多 8 个设置项：[{key: 小写, label: ≤20 字, type: text|secret|url, required: true/false, help}]，key 不重复")
    to = it.get("timeout", 15)
    if isinstance(to, bool) or not isinstance(to, (int, float)) or not 5 <= to <= 60:
        err(f"{ip}.timeout", "单次发送的最长秒数 5～60（默认 15）")


_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


EVERY_MIN, EVERY_MAX_ROUNDS = 5, 288


def _every_times(sch: dict) -> list[str]:
    """{every: 分钟, from: "HH:MM", to: "HH:MM"} → 从 from 起每 every 分钟一个时刻，到 to 为止（含）。"""
    try:
        step = int(sch["every"])
        h0, m0 = (int(x) for x in str(sch.get("from", "00:00")).split(":"))
        h1, m1 = (int(x) for x in str(sch.get("to", "23:59")).split(":"))
    except (KeyError, TypeError, ValueError):
        return []
    if step < EVERY_MIN:
        return []
    return [f"{t // 60:02d}:{t % 60:02d}" for t in range(h0 * 60 + m0, h1 * 60 + m1 + 1, step)]


def job_times(it: dict) -> list[str]:
    """任务一天里的运行时刻（schedule 可以写一个或一组 HH:MM，或 {every, from, to}），从早到晚、去重。"""
    sch = it.get("schedule")
    if isinstance(sch, dict):
        return _every_times(sch)
    sch = [sch] if isinstance(sch, str) else sch if isinstance(sch, list) else []
    return sorted({x for x in sch if isinstance(x, str) and _HHMM.fullmatch(x)})


def _validate_job(it: dict, ip: str, raw: dict, perms: list[str], err) -> None:
    """定时任务：
      { id, entry, schedule: "16:45" 或 ["09:20", "10:02", …]（每个时刻独立一轮，ctx.params["round"] 是哪一轮）
                或 {every: 分钟（≥5）, from: "HH:MM", to: "HH:MM"}（全天定频检查，一天最多 288 轮，window 默认 every 分钟）,
        window: 分钟（过了这么久还没跑上就不跑；一组时刻时默认 25）, after, trading_days_only, timeout, workers,
        audience: installed（面向装了插件、有使用权、同意授权的用户：ctx.audience()；只给受信任插件）,
        inputs: [周期…]（ctx.bars 能取的周期）, columns: ["插件 id#列 id"]（ctx.column 能取的依赖插件的列）,
        feeds: [盘面数据项]（ctx.feeds：全市场快照、涨跌停明细、板块行情……，和数据函数同一份）,
        screeners: ["插件 id#选股器 id"]（ctx.screen：依赖插件的选股器，和条件选股页同一份结果）,
        on_demand: {per_day: 次数, params: [...]}（用户可以自己点「运行」：平台只给这一个用户跑一轮，ctx.params 里
          trigger=manual、user=用户 id 和 params 声明的参数；每人每天最多 per_day 次、同时只跑一轮；要 audience: installed）,
        rerun: {params: [...]}（管理员可以手动重跑一轮，例如定时生成失败后补生成：平台按定时任务的身份跑，ctx.params 里
          trigger=rerun 和 params 声明的参数；同一任务同时只跑一轮） }"""
    sch = it.get("schedule")
    many = isinstance(sch, list)
    every = isinstance(sch, dict)
    if every:
        keys_ok = set(sch) <= {"every", "from", "to"} and isinstance(sch.get("every"), int) and not isinstance(sch.get("every"), bool)
        hhmm_ok = all(isinstance(sch.get(k, d), str) and _HHMM.fullmatch(sch.get(k, d)) for k, d in (("from", "00:00"), ("to", "23:59")))
        n = len(_every_times(sch)) if keys_ok and hhmm_ok else 0
        if not (keys_ok and hhmm_ok and sch["every"] >= EVERY_MIN and 1 <= n <= EVERY_MAX_ROUNDS):
            err(f"{ip}.schedule", f"定频写法 {{every: 分钟（≥{EVERY_MIN}）, from: HH:MM, to: HH:MM}}，from 不晚于 to，一天最多 {EVERY_MAX_ROUNDS} 轮")
    elif sch is None and it.get("on_demand"):
        pass                                       # 只由用户自己运行的任务（例如公司研究）：没有定时
    elif not ((isinstance(sch, str) and _HHMM.fullmatch(sch))
              or (many and 1 <= len(sch) <= 48 and all(isinstance(x, str) and _HHMM.fullmatch(x) for x in sch)
                  and len(set(sch)) == len(sch))):
        err(f"{ip}.schedule", "北京时间 HH:MM，或一组不重复的 HH:MM（最多 48 个），或 {every, from, to}")
    win = it.get("window")
    if win is not None and (isinstance(win, bool) or not isinstance(win, int) or not 1 <= win <= 240):
        err(f"{ip}.window", "分钟数 1～240（过了这么久还没跑上就不跑这一轮）")
    aud = it.get("audience")
    if aud is not None:
        if aud not in JOB_AUDIENCE:
            err(f"{ip}.audience", f"可选 {', '.join(JOB_AUDIENCE)}")
        elif raw.get("scope") != "per_user":
            err(f"{ip}.audience", "面向用户的任务依赖个人设置和数据，scope 必须是 per_user")
    od = it.get("on_demand")
    if od is not None:
        pd = od.get("per_day") if isinstance(od, dict) else None
        if not (isinstance(od, dict) and set(od) <= {"per_day", "params"} and isinstance(pd, int) and not isinstance(pd, bool)
                and 1 <= pd <= 200 and _valid_data_params(od.get("params", []), 4, DATA_PARAM_TYPES + ("text",))):
            err(f"{ip}.on_demand", "{per_day: 1～200, params: [{name: 小写, type: int|str|date|symbol|text（长文，max_len ≤ 65000）, default, …}]（最多 4 个）}")
        if aud != "installed":
            err(f"{ip}.on_demand", "用户自己运行的任务要 audience: installed（平台只给这个用户跑）")
    rr = it.get("rerun")
    if rr is not None:
        if not (isinstance(rr, dict) and set(rr) <= {"params"} and _valid_data_params(rr.get("params", []), 4)):
            err(f"{ip}.rerun", "{params: [{name: 小写, type: int|str|date|symbol, default, choices, …}]（最多 4 个）}")
        if sch is None:
            err(f"{ip}.rerun", "管理员重跑只给定时任务（要有 schedule）")
    inp = it.get("inputs", [])
    if not isinstance(inp, list) or any(x not in PERIODS for x in inp):
        err(f"{ip}.inputs", f"必须是周期列表，可选 {', '.join(PERIODS)}")
    deps = ((raw.get("requires") or {}).get("plugins") or {}) if isinstance(raw.get("requires"), dict) else {}
    cols = it.get("columns", [])
    if not isinstance(cols, list) or any(not isinstance(c, str) or "#" not in c or c.split("#", 1)[0] not in deps
                                         for c in cols):
        err(f"{ip}.columns", "依赖插件的列：[\"插件 id#列 id\"]（插件写在 requires.plugins 里）")
    scr = it.get("screeners", [])
    if not isinstance(scr, list) or len(scr) > 8 or any(not isinstance(c, str) or "#" not in c or c.split("#", 1)[0] not in deps
                                                        for c in scr):
        err(f"{ip}.screeners", "依赖插件的选股器（最多 8 个）：[\"插件 id#选股器 id\"]（插件写在 requires.plugins 里）")
    feeds = it.get("feeds", [])
    if not isinstance(feeds, list) or any(f not in MARKET_FEEDS for f in feeds):
        err(f"{ip}.feeds", f"盘面数据项，可选 {', '.join(MARKET_FEEDS)}")
    _validate_products(it, ip, raw, err)


_PARAM = re.compile(r"^[A-Z][A-Z0-9_]{0,11}$")


def _validate_screener(it: dict, ip: str, raw: dict, err) -> None:
    """扩展点「选股器」（条件选股页面列出来）：
      { id, title, summary, entry: 模块:函数, params: [{name: 大写, label, help, min, max, default}]（整数，最多 8 个）,
        products: [插件 id] }
    entry(ctx) → {day, total, hits: [{symbol, note, source}]}；按选股范围筛、不含 ST、补名称由平台做。"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "选股器要有 id（小写字母、数字、连字符）")
    t = it.get("title")
    if not (isinstance(t, str) and t.strip() and len(t) <= 16):
        err(f"{ip}.title", "必填，不超过 16 字")
    sm = it.get("summary")
    if not (isinstance(sm, str) and sm.strip() and len(sm) <= 300):
        err(f"{ip}.summary", "必填，不超过 300 字（只讲选什么、参数怎么填）")
    if raw.get("runtime") not in _CAPABLE:
        err(ip, "代码写的选股器只能由受信任插件提供（用户公式选股另走公式引擎）")
    params = it.get("params", [])
    ok = isinstance(params, list) and len(params) <= 8
    names = set()
    for p in params if ok else []:
        good = (isinstance(p, dict) and isinstance(p.get("name"), str) and _PARAM.match(p["name"]) and p["name"] not in names
                and isinstance(p.get("label"), str) and 0 < len(p["label"]) <= 12
                and isinstance(p.get("help", ""), str) and len(p.get("help", "")) <= 120
                and all(isinstance(p.get(k), int) and not isinstance(p.get(k), bool) for k in ("min", "max", "default"))
                and p["min"] <= p["default"] <= p["max"])
        if not good:
            ok = False
            break
        names.add(p["name"])
    if not ok:
        err(f"{ip}.params", "最多 8 个整数参数：[{name: 大写字母开头, label: ≤12 字, help, min, max, default（在上下限内）}]，name 不重复")
    _validate_products(it, ip, raw, err)


DATA_PARAM_TYPES = ("int", "str", "date", "symbol")
TEXT_MAX = 65000          # 用户运行任务的长文参数（例如重组公告原文）最多这么多字
# 平台的盘面数据项（行情接收进程取，数据函数声明 feeds 才给）：全市场快照、涨跌停明细、涨停原因、板块行情、板块和个股主力资金、
# 指数、宏观四格、快讯（上一交易日收盘以来的快讯账本）、海外行情（美股指数和科技龙头、港股指数）
MARKET_FEEDS = ("snapshot", "limit_ladder", "limit_reasons", "board_quotes", "sector_flow", "stock_flow", "index_quotes", "macro",
                "news", "overseas")


def _validate_uses_data(it: dict, ip: str, raw: dict, err) -> None:
    """uses_data: [{plugin, data}]（最多 8 个）：数据函数、定时任务读依赖插件的数据函数结果（ctx.use(插件, 数据函数, 参数)）；
    插件必须写在 requires.plugins 里，或写在 requires.optional 里（可选依赖：不自动安装、不算依赖环，对方没上线时 ctx.use
    抛 ValueError，调用方按缺失处理）。依赖的结果当输入用，不另外计费；缓存键带上依赖插件的版本和它的数据版本。"""
    uses = it.get("uses_data", [])
    rq = raw.get("requires") if isinstance(raw.get("requires"), dict) else {}
    req = set((rq.get("plugins") or {}).keys()) | set((rq.get("optional") or {}).keys() if isinstance(rq.get("optional"), dict) else ())
    if not isinstance(uses, list) or len(uses) > 8 or any(
            not isinstance(u, dict) or not isinstance(u.get("plugin"), str) or not isinstance(u.get("data"), str)
            or not _BLOCK_ID.match(u["data"]) for u in uses):
        err(f"{ip}.uses_data", "依赖插件的数据函数（最多 8 个）：[{plugin: 发布者/插件, data: 数据函数 id}]")
        return
    for u in uses:
        if u["plugin"] not in req:
            err(f"{ip}.uses_data", f"{u['plugin']} 要先写进 requires.plugins（或 requires.optional）")


def _validate_card(it: dict, ip: str, root: Path | None, raw: dict, err) -> None:
    """扩展点「今日决策卡片」：平台的今日决策页按 order 排列已安装插件的卡片；卡片的数据取插件自己的数据函数
    （和插件页面同一个接口、同样计费：按天买了、会员、免费的直接显示，没买的显示开通按钮，不在卡片上自动扣费），
    前端文件只画。
      { id, place: decision, title（≤12 字）, data: 本插件数据函数的 id, params: {参数名: 值}（固定参数，可选）,
        web: web/xx.js（export function mount(el, ctx)，ctx.value 是数据函数的结果）, order: 0～999（默认 100，小的在前）,
        span: 1～3（占几列，默认 1） }"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "卡片要有 id（小写字母、数字、连字符）")
    if it.get("place") not in CARD_PLACES:
        err(f"{ip}.place", f"可选 {', '.join(CARD_PLACES)}")
    t = it.get("title")
    if not (isinstance(t, str) and t.strip() and len(t) <= 12):
        err(f"{ip}.title", "必填，不超过 12 字")
    datas = (raw.get("provides") or {}).get("data")
    datas = datas if isinstance(datas, list) else [datas] if datas else []
    spec = next((d for d in datas if isinstance(d, dict) and d.get("id") == it.get("data")), None)
    if spec is None:
        err(f"{ip}.data", "要写本插件 provides.data 里某个数据函数的 id")
    params = it.get("params", {})
    names = {p.get("name") for p in (spec or {}).get("params") or [] if isinstance(p, dict)}
    if not isinstance(params, dict) or len(params) > 8 or any(
            k not in names or isinstance(v, bool) or not isinstance(v, (int, str)) for k, v in params.items()):
        err(f"{ip}.params", "固定参数 {参数名: 值}：参数名要是那个数据函数声明过的，值是整数或字符串")
    w = it.get("web")
    if not (isinstance(w, str) and w.endswith((".js", ".mjs"))):
        err(f"{ip}.web", "前端文件必须是 .js 文件")
    elif not _file_ok(root, w):
        err(f"{ip}.web", f"文件不存在：{w}")
    order = it.get("order", 100)
    if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 999:
        err(f"{ip}.order", "排序 0～999（小的在前）")
    span = it.get("span", 1)
    if isinstance(span, bool) or not isinstance(span, int) or not 1 <= span <= 3:
        err(f"{ip}.span", "占几列 1～3")


def _valid_data_params(params, most: int, types=DATA_PARAM_TYPES) -> bool:
    ok = isinstance(params, list) and len(params) <= most
    for p in params if ok else []:
        if not (isinstance(p, dict) and isinstance(p.get("name"), str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}", p["name"])
                and p.get("type", "str") in types
                and ("max_len" not in p or (isinstance(p["max_len"], int) and 1 <= p["max_len"] <= (TEXT_MAX if p.get("type") == "text" else 1000)))
                and ("choices" not in p or (isinstance(p["choices"], list) and p["choices"]))):
            ok = False
    return ok


def _validate_data(it: dict, ip: str, raw: dict, err) -> None:
    """插件的数据函数（插件页面、卡片取服务器上算好的数据）：
      { id, entry: 模块:函数, params: [{name, type: int|str|date|symbol, default, choices, min, max}]（最多 8 个）,
        market: true（要全市场日线、证券资料）, feeds: [snapshot, limit_ladder, limit_reasons]（平台的盘面数据项），
        snapshot: true（等于 feeds 里有 snapshot）, products: [插件 id],
        ttl: 结果缓存秒数（10～86400，默认 60）, timeout: 5～120,
        uses_data: [{plugin, data}]（读依赖插件的数据函数结果，ctx.use）,
        user: true（按用户：结果只给发请求的用户，ctx.user_id、ctx.storage 是这个用户的；缓存按用户、带存储版本；
          别的插件不能经 uses_data 读它） }
    entry(ctx) → 可序列化的字典；平台按「插件版本 + 函数 + 参数 + 数据版本 + 缓存时段」全站共享缓存。"""
    if not (isinstance(it.get("id"), str) and _BLOCK_ID.match(it["id"])):
        err(f"{ip}.id", "数据函数要有 id（小写字母、数字、连字符）")
    if not (isinstance(it.get("entry"), str) and _PY_ENTRY.match(it["entry"])):
        err(f"{ip}.entry", "入口写成 模块:函数")
    if raw.get("runtime") not in _CAPABLE:
        err(ip, "数据函数只能由受信任插件提供")
    if not _valid_data_params(it.get("params", []), 8):
        err(f"{ip}.params", "最多 8 个：[{name: 小写, type: int|str|date|symbol, default, choices: [...], min, max}]")
    if not isinstance(it.get("user", False), bool):
        err(f"{ip}.user", "必须是 true/false")
    elif it.get("user") and raw.get("scope") != "per_user":
        err(f"{ip}.user", "按用户的数据函数（结果只给发请求的用户、读这个用户的插件存储）要 scope: per_user")
    for flag in ("market", "snapshot"):
        if not isinstance(it.get(flag, False), bool):
            err(f"{ip}.{flag}", "必须是 true/false")
    feeds = it.get("feeds", [])
    if not isinstance(feeds, list) or any(f not in MARKET_FEEDS for f in feeds):
        err(f"{ip}.feeds", f"盘面数据项，可选 {', '.join(MARKET_FEEDS)}")
    ttl = it.get("ttl", 60)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 10 <= ttl <= 86400:
        err(f"{ip}.ttl", "结果缓存秒数 10～86400")
    to = it.get("timeout", 30)
    if isinstance(to, bool) or not isinstance(to, (int, float)) or not 5 <= to <= 120:
        err(f"{ip}.timeout", "单次计算的最长秒数 5～120")
    _validate_products(it, ip, raw, err)
    _validate_uses_data(it, ip, raw, err)


def valid_options(opts) -> bool:
    """用户选项：[{key, label, choices: {值: 名称}, default}] 单选，或 [{key, label, type: bool, default: true/false}] 开关。"""
    if not isinstance(opts, list):
        return False
    keys = set()
    for o in opts:
        if not (isinstance(o, dict) and isinstance(o.get("key"), str) and _BLOCK_ID.match(o["key"].replace("_", "-"))
                and isinstance(o.get("label"), str) and 0 < len(o["label"]) <= 20) or o["key"] in keys:
            return False
        keys.add(o["key"])
        if o.get("type") == "bool":
            if not isinstance(o.get("default"), bool) or "choices" in o:
                return False
        elif not (o.get("type") in (None, "choice") and isinstance(o.get("choices"), dict) and o["choices"]
                  and o.get("default") in o["choices"]):
            return False
        if "help" in o and not (isinstance(o["help"], str) and len(o["help"]) <= 200):
            return False
    return True


def _validate_products(it: dict, ip: str, raw: dict, err) -> None:
    """products：要读哪些插件定时任务的当前产出（只读）；只能是自己或 requires.plugins 里依赖的插件，只给受信任插件。"""
    pr = it.get("products", [])
    deps = ((raw.get("requires") or {}).get("plugins") or {}) if isinstance(raw.get("requires"), dict) else {}
    if not isinstance(pr, list) or any(p != raw.get("id") and p not in deps for p in pr):
        err(f"{ip}.products", "插件 id 列表（自己或 requires.plugins 里依赖的插件）")
    elif pr and raw.get("runtime") not in _CAPABLE:
        err(f"{ip}.products", "只有受信任插件能读别的插件的产出")


# 列能拿到的用户数据（平台从用户自己的持仓、观察池里填，不给别的）
COLUMN_PARAMS = {"holdings": ("buy_date", "cost"), "watchlist": ("total_asset",)}


def _validate_declarative(raw: dict, root: Path | None, err) -> None:
    if "provides" in raw or raw.get("runtime") in CODE_RUNTIMES:
        err("kind", "声明式指标不能带代码入口或申请 trusted")
    f = raw.get("formula")
    if not (isinstance(f, str) and f.endswith(".tdx")):
        err("formula", "必须是 .tdx 公式文件")
    elif not _file_ok(root, f):
        err("formula", f"文件不存在：{f}")
    plots = raw.get("plots")
    if not isinstance(plots, list) or not plots:
        err("plots", "至少一个绘图声明")
        return
    names = set()
    for i, p in enumerate(plots):
        ip = f"plots[{i}]"
        if not isinstance(p, dict):
            err(ip, "必须是映射")
            continue
        if not isinstance(p.get("name"), str) or not p["name"]:
            err(f"{ip}.name", "必填，对应公式里的输出名")
        elif p["name"] in names:
            err(f"{ip}.name", "重名")
        else:
            names.add(p["name"])
        if p.get("type") not in PLOT_TYPES:
            err(f"{ip}.type", f"可选 {', '.join(PLOT_TYPES)}")
        if p.get("pane", "main") not in PLOT_PANES:
            err(f"{ip}.pane", "main 或 sub")
        if p.get("type") == "marker" and p.get("shape") not in MARKER_SHAPES:
            err(f"{ip}.shape", f"标记形状可选 {', '.join(MARKER_SHAPES)}")


def _validate_pricing(pr: Any, err) -> None:
    if not isinstance(pr, dict):
        err("pricing", "必须是映射")
        return
    for k in pr:
        if k not in ("free", "per_day", "per_use"):
            err(f"pricing.{k}", "计费方式只有 free / per_day / per_use（3.4.1）")
    if pr.get("free") is True and (pr.get("per_day") or pr.get("per_use")):
        err("pricing.free", "免费插件不能同时设置收费档位")
    pd = pr.get("per_day")
    if pd is not None:
        if not isinstance(pd, dict) or not pd:
            err("pricing.per_day", "应为 {天数: 积分}")
        else:
            for d, price in pd.items():
                if not (isinstance(d, int) and 1 <= d <= 366):
                    err(f"pricing.per_day.{d}", "天数必须是 1–366 的整数")
                if not (isinstance(price, int) and price > 0):
                    err(f"pricing.per_day.{d}", "价格必须是正整数积分")
    pu = pr.get("per_use")
    if pu is not None:
        if not isinstance(pu, dict):
            err("pricing.per_use", "必须是映射")
            return
        if pu.get("unit") not in METER_UNITS:
            err("pricing.per_use.unit", f"计量单位只能从平台规定里选：{', '.join(METER_UNITS)}（3.4.2）")
        if not (isinstance(pu.get("price"), int) and pu["price"] > 0):
            err("pricing.per_use.price", "价格必须是正整数积分")
        ft = pu.get("free_trial", 0)
        if not (isinstance(ft, int) and ft >= 0):
            err("pricing.per_use.free_trial", "必须是非负整数")
