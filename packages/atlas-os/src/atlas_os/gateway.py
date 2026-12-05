"""本地网关（方案 4.1、5.3）：没有登录；接口路径和返回形状尽量和平台 /api/v1 一样，前端共用。

谁能调什么：
- 公开（不带令牌也行）：/api/v1/ping、配对申请与查询、扫码配对；静态文件和入口页；
- 带令牌（本机或已配对的局域网设备）：其余 /api/v1；
- 只限本机（127.0.0.1 访问）：确认配对、生成配对二维码、管理已配对设备、改通达信目录、建库、改局域网开关；
  安装、升级、回滚、卸载、停用插件，开发者模式（插件代码在这台电脑上跑，只能在电脑上决定装什么）；
- 插件前端文件 /plugins/<发布者>/<插件名>/<文件>：不要令牌（同前端静态文件），只给已加载插件入口目录里的前端文件。
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import threading
import time
from pathlib import Path

import orjson
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from atlas_core.clock import MarketClock
from atlas_core.errors import DataError

from . import __version__, config as config_mod
from .bars import DAILY_BASED, MINUTE, BarService, parse_limit
from .db import Database
from .errors import ApiError
from .jobs import AutoBuild, Builder
from . import backup as backup_mod
from .compute import Compute
from .creation import Backtests, Formulas, Strategies, check_formula, check_strategy
from .plugins import PluginManager
from .plugins.nav import build_nav
from .plugins.jobs import PluginJobs
from .plugins.push import Pusher
from .plugins.runtime import PluginRuntime
from .plugins import products as products_mod
from .notify import Notices
from .vault import Vault
from .market import Market
from .marketplace import Marketplace
from .plugins.package import MAX_PACKAGE
from .portfolio import Portfolio
from .remote import Remote, align_work, is_remote
from .screen import Screens, clean_screener_params, clean_values
from .quotes import QuoteHub
from .sources.plugin import Datasources, MinuteCache, parse_name, source_name
from .sources.tq import ANCHOR_TEXT, anchor_path, tq_status
from .security import HEADER, Guard, host_allowed, is_local_client, local_addresses
from . import folders
from .tdx import TdxLocal
from . import web

SYM = re.compile(r"^(sh|sz|bj)\d{6}$")
MAX_QUOTES = 50
SCREEN_TIMEOUT = 60                           # 公式选股（全市场）最长秒数
BACKTEST_TIMEOUT = 900                        # 回测最长秒数
log = logging.getLogger("atlas_os.gateway")
BARS_DEF, BARS_RANGE = 1000, (100, 10000)     # 加载根数（前端 lib/chart-settings.js 的 BARS_DEF / BARS_RANGE）
# 导航（同平台 /api/v1/nav 的形状）：本地基础功能；装了插件以后由插件追加（O2）
NAV = [   # 栏目和顺序同股海星图平台（生产上管理员存的默认侧栏布局，2026-12-05 对照）；自建股票池在「条件选股」里、「我的插件」在「插件中心」里
    {"key": "create", "title": "策略与创作", "items": [
        {"key": "strategies", "title": "策略中心", "icon": "chart", "kind": "platform", "mobile": True, "tdx": False},
        {"key": "indicators", "title": "指标中心", "icon": "code", "kind": "platform", "mobile": True, "tdx": False},
        {"key": "market", "title": "插件中心", "icon": "grid", "kind": "platform", "mobile": True, "tdx": False},
        {"key": "developer", "title": "开发者中心", "icon": "code", "kind": "platform", "mobile": False, "tdx": False}]},   # O4：发布
    {"key": "trade", "title": "交易管理", "items": [
        {"key": "holdings", "title": "我的持仓", "icon": "list", "kind": "platform", "mobile": True, "tdx": True},
        {"key": "watchlist", "title": "观察池", "icon": "star", "kind": "platform", "mobile": True, "tdx": True},
        {"key": "kline", "title": "K线图表", "icon": "chart", "kind": "platform", "mobile": True, "tdx": True},
        {"key": "screen", "title": "条件选股", "icon": "search", "kind": "platform", "mobile": True, "tdx": True},
        {"key": "holding-log", "title": "交易记录", "icon": "code", "kind": "platform", "mobile": True, "tdx": True}]},
    {"key": "me", "title": "本机", "items": [
        {"key": "settings", "title": "本机设置", "icon": "user", "kind": "platform", "mobile": True, "tdx": False}]},
]


def local_user(who: str | None) -> dict:
    """本地版的「当前用户」：就是这台电脑的主人（没有账号）。形状同平台 /auth/me 里页面用到的字段。"""
    return {"id": 1, "level": "member", "roles": [], "phone": "", "local": who == "local",
            "device": int(who.split(":", 1)[1]) if who and who.startswith("device:") else None}


def lan_urls(port: int) -> list[str]:
    """这台电脑的局域网地址（给手机打开、做配对二维码）：私有 IPv4，不含回环。"""
    out = []
    for a in sorted(local_addresses()):
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local:
            out.append(f"http://{a}:{port}")
    return out
PUBLIC_API = ("/api/v1/ping", "/api/v1/pair/request", "/api/v1/pair/status", "/api/v1/pair/ticket")
STATIC = Path(__file__).parent / "static"
BODY_MAX = 2 << 20


def _json(obj, status: int = 200) -> Response:
    return Response(orjson.dumps(obj, option=orjson.OPT_SERIALIZE_NUMPY), status_code=status,
                    media_type="application/json", headers={"Cache-Control": "no-store"})


def _err(code: str, message: str, status: int, **extra) -> Response:
    return _json({"error": {"code": code, "message": message, **extra}}, status)


class SecurityMiddleware:
    """纯 ASGI 中间件：Host 校验 → /api/ 令牌校验。身份放进 scope['atlas_who']（'local' / 'device:<id>' / None）。"""

    def __init__(self, app, state: "State"):
        self.app, self.state = app, state

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
        server_ip = (scope.get("server") or (None,))[0]
        client_ip = (scope.get("client") or ("",))[0]
        if not host_allowed(headers.get("host", ""), server_ip, self.state.port):
            return await _send(scope, receive, send, _err("bad_host", "请用本机地址或局域网 IP 访问", 421))
        if not is_local_client(client_ip) and not self.state.lan_now:
            return await _send(scope, receive, send, _err("lan_off", "局域网访问已关闭", 403))
        path = scope.get("path", "")
        who = None
        token = headers.get(HEADER)
        if not token and path.startswith("/api/") and scope["type"] == "http":
            # EventSource 不能带请求头，SSE 接口用查询参数传令牌
            qs = scope.get("query_string", b"").decode("latin-1")
            m = re.search(r"(?:^|&)token=([^&]+)", qs)
            token = m.group(1) if m else None
        if token:
            who = await run_in_threadpool(self.state.guard.check, token, client_ip)
        scope["atlas_who"] = who
        if path.startswith("/api/") and not path.startswith(PUBLIC_API) and who is None:
            return await _send(scope, receive, send,
                               _err("unpaired", "这台设备还没有配对，请在配对页申请，然后到电脑上确认", 401))
        return await self.app(scope, receive, send)


async def _send(scope, receive, send, resp: Response):
    await resp(scope, receive, send)


class State:
    def __init__(self, cfg: config_mod.Config, db: Database | None = None, clock: MarketClock | None = None,
                 web_dist: Path | None = None, port: int | None = None, no_lan: bool = False,
                 quote_components: list | None = None):
        self.cfg = cfg
        self.port = port or cfg.server.port              # 这次运行实际用的端口（--port 不写进配置）
        self.lan_now = cfg.server.lan and not no_lan     # 这次运行实际开没开局域网（--no-lan 不写进配置）
        cfg.ensure_dirs()
        self.clock = clock or MarketClock()
        self.db = db or Database(cfg.db_path)
        self.guard = Guard(self.db, self.clock)
        self.portfolio = Portfolio(self.db, self.clock)
        self.bars = BarService(cfg.panel_dir, cfg.vipdoc, cfg.source_dir)
        # 插件（O2 第 2 批）：数据目录 plugins/，安装记录在业务库
        self.plugins = PluginManager(self.db, cfg.home, self.clock)
        # 插件代码在单独的插件子进程里跑（审计钩子，D19；用到时才起）
        self.plugin_rt = PluginRuntime(self.plugins, cfg.panel_dir, cfg.home, lambda: self.bars.vipdoc,
                                       config_mod.compute_workers(cfg), source_dir=lambda: self.cfg.source_dir)
        self.vault = Vault(cfg.home / "secrets.bin")
        # 插件数据源（O2 第 3 批 3b）：报价排进行情路由；建库、分钟线、证券表按设置里选的数据来源
        self.datasources = Datasources(self.plugins, self.plugin_rt, self.vault, self.db, self.clock)
        self.minutes: MinuteCache | None = MinuteCache(cfg.source_dir) if cfg.source_dir else None
        # 实时行情（D15）：来源按 config.toml 的 [quotes]；quote_components 给测试注入假来源
        self.quotes = QuoteHub(self.bars, self.clock, self.portfolio.names, cfg, cfg.logs_dir, components=quote_components,
                               datasources=self.datasources)
        self.web_dist = web_dist
        self.builder = Builder(cfg, self.clock, on_done=self.bars.reload)
        self.backups = backup_mod.Backups(self.db, cfg.home, self.clock)
        self.auto_build = AutoBuild(cfg, self.clock, self.builder, self.bars, self.quotes.calendar, self.backups)
        # 本地创作（O2 第 1 批）：公式、选股、回测在计算子进程里算（用到时才起进程）
        self.compute = Compute(cfg.panel_dir, cfg.home, config_mod.compute_workers(cfg))
        self.formulas = Formulas(self.db, self.clock)
        self.strategies = Strategies(self.db, self.clock)
        self.backtests = Backtests(self.db, self.clock)
        self.screens = Screens(self.db, self.portfolio, self.clock)
        # 消息中心、推送渠道、插件定时任务（O2 第 3 批）：定时任务每一轮起一个子进程；推送在插件子进程里调推送渠道插件
        self.notices = Notices(self.db, self.clock)
        self.push = Pusher(self.db, self.notices, self.vault, self.plugins, self.plugin_rt, self.clock)
        # 连接股海星图市场（O3 第 1 批）：设备授权、令牌（secrets.bin）
        self.market = Market(cfg, self.vault, self.clock)
        # 远程插件与收费作品（O3 第 3 批）：计算请求附设备令牌转发到市场的 /remote/v1
        self.remote = Remote(self.market, self.db, self.plugins, self.notices, self.clock, on_notice=self.push.wake)
        self.jobs = PluginJobs(self.db, cfg.home, self.plugins, self.clock, calendar=self.quotes.calendar,
                               panel_day=self._panel_day, paused=lambda: self.builder.running,
                               api=lambda: (f"http://127.0.0.1:{self.port}", self.guard.local_token), on_done=self.push.wake,
                               remote=self.remote)
        # 市场目录、下载作品、装签名插件、签名清单（O3 第 2 批）
        self.shelf = Marketplace(self.market, self.db, self.plugins, self.formulas, self.strategies, self.notices, self.clock)
        # 发布作品和插件、订阅策略收信号（O4）
        from .publish import Publisher
        from .signals import Signals
        self.publisher = Publisher(self.market, self.db, self.formulas, self.strategies, self.clock)
        self.signals = Signals(self.market, self.db, self.notices, self.clock, on_notice=self.push.wake)
        self.started = time.time()

    def _panel_day(self) -> int | None:
        """K 线库最后一天（yyyymmdd）；还没建库为 None。插件任务的 after: daily_data 按它判断。"""
        try:
            d = self.bars.panel().dates
        except Exception:  # noqa: BLE001
            return None
        return int(d[-1]) if len(d) else None

    @property
    def build_job(self) -> dict:
        return self.builder.job

    # ---------------------------------------------------------------- 数据来源（O2 第 3 批 3b）
    def set_data_source(self, source: str) -> dict:
        """建库的数据来源：tdx 或插件数据源（要提供日线）。换了不自动建库，界面提示用户点「重新建库」。"""
        if source != "tdx":
            info = self.datasources.specs().get(source)
            if info is None:
                raise ApiError("not_found", "没有这个数据源（插件没装、停用了或没加载）", 404)
            if "daily" not in (info[1].get("serves") or ()):
                raise ApiError("not_served", "这个数据源不提供日线，不能用来建库", 400)
        if self.builder.running:
            raise ApiError("busy", "正在建库，等这一次完成再换", 409)
        self.cfg.data.source = source
        config_mod.save(self.cfg)
        self.bars.source_dir = self.cfg.source_dir
        self.bars.reload()
        self.minutes = MinuteCache(self.cfg.source_dir) if self.cfg.source_dir else None
        return self.data_source()

    def data_source(self) -> dict:
        name = self.cfg.plugin_source
        spec = self.datasources.specs().get(name) if name else None
        return {"source": self.cfg.data.source, "title": "通达信本地目录" if not name else self.datasources.title(name),
                "loaded": name is None or spec is not None, "serves": list(spec[1].get("serves") or ()) if spec else [],
                "adjust": "qfq" if not name else "none"}

    def load_bars(self, symbol: str, period: str, adjust: str, limit: int) -> dict:
        """K 线；选了插件数据源时分钟线先向数据源要最新的（同一只 60 秒内只要一次），落缓存再读。"""
        name = self.cfg.plugin_source
        if period in MINUTE and name and self.minutes is not None:
            spec = self.datasources.specs().get(name)
            if spec is None:
                raise DataError("not_loaded", "设置里选的数据源插件没有加载", name)
            if "minute" not in (spec[1].get("serves") or ()):
                raise DataError("not_served", "设置里选的数据源不提供分钟线", name)
            self.minutes.refresh(self.datasources, name, symbol)
        return self.bars.load(symbol, period, adjust, limit)

    def start_background(self) -> None:
        """常驻的后台工作：行情轮询、每日自动建库、插件定时任务、推送。"""
        self.quotes.start()
        self.auto_build.start()
        self.jobs.start()
        self.push.start()
        self.shelf.start()
        self.signals.start()

    def stop_background(self) -> None:
        self.signals.stop()
        self.shelf.stop()
        self.market.stop()
        self.jobs.stop()
        self.push.stop()
        self.auto_build.stop()
        self.quotes.stop()
        self.builder.stop()
        self.compute.close()
        self.plugin_rt.close()

    # ---------------------------------------------------------------- 建库（子进程，一次只跑一个）
    def start_build(self, trigger: str = "manual") -> dict:
        return self.builder.start(trigger)


def create_app(state: State) -> Starlette:
    S = state

    def api(fn, *, local_only: bool = False, raw_max: int = 0, json_max: int = 0):
        """统一处理：只限本机的检查、读 JSON 请求体、ApiError / DataError 转成结构化错误。
        raw_max > 0：请求体原样（bytes）交给 fn，最大 raw_max 字节（上传备份文件用）。"""
        async def endpoint(req: Request) -> Response:
            if local_only and req.scope.get("atlas_who") != "local":
                return _err("local_only", "这个操作只能在电脑上做", 403)
            body = {}
            if req.method in ("POST", "PUT", "PATCH"):
                raw = await req.body()
                if len(raw) > (raw_max or json_max or BODY_MAX):
                    return _err("too_large", "请求太大", 413)
                if raw_max:
                    body = raw
                elif raw:
                    try:
                        body = orjson.loads(raw)
                    except orjson.JSONDecodeError:
                        return _err("bad_json", "请求体要是 JSON", 400)
            try:
                out = await fn(req, body)
            except ApiError as e:
                return _json({"error": e.to_dict()}, e.status)
            except DataError as e:
                return _json({"error": e.to_dict()}, 404 if e.code == "not_found" else 502)
            return out if isinstance(out, Response) else _json(out)
        return endpoint

    def run(f, *a):
        return run_in_threadpool(f, *a)

    pf = S.portfolio
    ip_of = lambda req: req.client.host if req.client else ""

    # ---------------------------------------------------------------- 系统
    async def ping(req, body):
        return {"ok": True, "app": "guhai-atlas-os", "version": __version__}

    async def status(req, body):
        who = req.scope.get("atlas_who")
        return {"version": __version__, "now": S.clock.now().isoformat(timespec="seconds"), "who": who,
                "local": who == "local", "uptime_s": round(time.time() - S.started, 1),
                "tdx_root": S.cfg.data.tdx_root, "data_source": await run(S.data_source), "lan": S.cfg.server.lan, "lan_now": S.lan_now, "port": S.port,
                "panel": await run(S.bars.status), "securities": await run(pf.securities_count),
                "build": {k: v for k, v in S.build_job.items() if k != "result"},
                "auto_build": {"on": S.cfg.data.auto_build, "last": S.auto_build.last},
                **({"home": str(S.cfg.home), "lan_urls": lan_urls(S.port) if S.lan_now else []} if who == "local" else {})}

    # ---------------------------------------------------------------- 首次设置、建库（只限本机）
    async def tdx_check(req, body):
        root = req.query_params.get("root") or S.cfg.data.tdx_root or config_mod.guess_tdx_root()
        if not root:
            return {"ok": False, "root": "", "message": "没找到通达信，请填安装目录"}
        return await run(TdxLocal(root).check)

    async def setup_dirs(req, body):
        """页面里选目录：列一个目录下的子目录（标出通达信目录），不给 path 列各个盘。"""
        try:
            return await run(folders.list_dir, req.query_params.get("path") or "")
        except PermissionError as e:
            raise ApiError("bad_path", "没有权限打开这个文件夹", 400) from e
        except (ValueError, OSError) as e:
            raise ApiError("bad_path", str(e), 400) from e

    find_lock = threading.Lock()

    def find_tdx():
        with find_lock:                                   # 同时只扫一遍
            r = folders.find_tdx()
        items = []
        for f in r["found"]:
            try:
                items.append({**f, **TdxLocal(f["root"]).check()})
            except Exception:                             # noqa: BLE001  读不了的目录照样列出来，检查时再报
                items.append({**f, "ok": False})
        items.sort(key=lambda x: -(x.get("last_day") or 0))
        return {**r, "found": items}

    async def tdx_find(req, body):
        """自动查找本机的通达信目录（常见位置、安装记录、各个本地硬盘往下几层；最多约 20 秒）。"""
        return await run(find_tdx)

    async def tdx_set(req, body):
        root = str(body.get("root") or "").strip()
        chk = await run(TdxLocal(root).check) if root else {"ok": False}
        if not chk.get("ok"):
            raise ApiError("bad_tdx", "这个目录里没有通达信日线（vipdoc/sh/lday），请确认是通达信的安装目录", 400, check=chk)
        S.cfg.data.tdx_root = root
        config_mod.save(S.cfg)
        S.bars.vipdoc = S.cfg.vipdoc
        await run(S.quotes.configure)                    # 通达信 TQ 跟着通达信目录走
        return {"ok": True, "check": chk}

    # ---------------------------------------------------------------- 实时行情来源（D15：都在本机跑）
    async def quote_sources(req, body):
        return {"sources": S.quotes.sources(), "tick": S.quotes.last_tick}

    async def quote_sources_set(req, body):
        src = body.get("sources")
        if not isinstance(src, list) or not all(config_mod.quote_source_ok(x) for x in src):
            raise ApiError("bad_value", "sources 要是 " + "、".join(config_mod.QUOTE_SOURCES) + " 或插件数据源里的几个（按先后顺序）")
        S.cfg.quotes.sources = list(dict.fromkeys(src))
        config_mod.save(S.cfg)
        await run(S.quotes.configure)
        return {"sources": S.quotes.sources()}

    async def tq_setup(req, body):
        """启用 / 停用通达信 TQ：在通达信 PYPlugins/user 里放（或删）锚点文件。只动这一个文件，不碰通达信的其他东西。"""
        if not isinstance(body.get("enable"), bool):
            raise ApiError("bad_value", "enable 要是 true 或 false")
        root, name = S.cfg.data.tdx_root, S.cfg.quotes.tq_anchor
        st = tq_status(root, name)
        if body["enable"]:
            if not st["available"]:
                raise ApiError("tq_unavailable", st["message"], 409)
            a = anchor_path(root, name)
            if not a.exists():
                a.write_text(ANCHOR_TEXT, encoding="utf-8")
            if "tq" not in S.cfg.quotes.sources:
                S.cfg.quotes.sources = ["tq", *S.cfg.quotes.sources]
                config_mod.save(S.cfg)
        else:
            a = anchor_path(root, name)
            if a and a.exists() and a.read_text(encoding="utf-8", errors="replace") == ANCHOR_TEXT:
                a.unlink()                               # 只删我们自己放的（内容一致才删）
            if "tq" in S.cfg.quotes.sources:
                S.cfg.quotes.sources = [x for x in S.cfg.quotes.sources if x != "tq"]
                config_mod.save(S.cfg)
        await run(S.quotes.configure)
        return {"sources": S.quotes.sources()}

    async def quote_health(req, body):
        return await run(S.quotes.health, req.path_params["name"])

    async def build_start(req, body):
        return S.start_build()

    # ---------------------------------------------------------------- 插件数据源（O2 第 3 批 3b）
    def ds_name(req) -> str:
        pp = req.path_params
        return source_name(f"{pp['pub']}/{pp['name']}", pp["sid"])

    async def datasource_list(req, body):
        return {"sources": await run(S.datasources.list), "current": await run(S.data_source)}

    async def datasource_save(req, body):
        return await run(S.datasources.save, ds_name(req), body.get("settings") or {})

    async def datasource_test(req, body):
        """试一下能不能取到数：报价取上证指数，日线取代码列表，证券表取全表（只数条数）。"""
        name = ds_name(req)
        info, d = S.datasources.spec(name)
        serves = d.get("serves") or []
        t0 = time.perf_counter()
        try:
            if "quotes" in serves:
                from .sources.plugin import to_quote
                raw = await run(S.datasources.call, name, "quotes", {"symbols": ["sh000001"]})
                q = to_quote("sh000001", (raw or {}).get("sh000001") if isinstance(raw, dict) else None, name, S.clock.now())
                if isinstance(q, DataError):
                    raise q
                detail = f"上证指数 {q.price}（来源时钟 {q.source_at:%m-%d %H:%M:%S}）"
            elif "daily" in serves:
                uni = await run(S.datasources.call, name, "universe", {})
                if not isinstance(uni, list):
                    raise DataError("invalid", "universe 要是代码列表", name)
                detail = f"能给 {len(uni)} 只的日线" + ("" if "sh000001" in uni else "（缺上证指数 sh000001，不能建库）")
            elif "securities" in serves:
                from .sources.plugin import to_securities
                rows = to_securities(await run(S.datasources.call, name, "securities", {}))
                detail = f"证券表 {len(rows)} 只"
            else:
                detail = "这个数据源只提供分钟线：在 K 线页看 5 分钟线"
        except (DataError, ApiError) as e:
            return {"ok": False, "error": {"code": e.code, "message": e.message}}
        return {"ok": True, "detail": detail, "ms": round((time.perf_counter() - t0) * 1000)}

    async def data_source_set(req, body):
        src = body.get("source")
        if not (src == "tdx" or parse_name(src)):
            raise ApiError("bad_value", "source 要是 tdx 或插件数据源（plugin:发布者/插件名#数据源）")
        return await run(S.set_data_source, src)

    async def build_state(req, body):
        return S.build_job

    # ---------------------------------------------------------------- 备份与恢复（只限本机）
    async def backup_list(req, body):
        return {"items": await run(S.backups.list), "dir": str(S.backups.dir), "keep": backup_mod.KEEP,
                "last_auto": S.auto_build.last_backup}

    async def backup_make(req, body):
        return await run(S.backups.make, "manual")

    async def backup_download(req, body):
        p = await run(S.backups.path_of, req.path_params["name"])
        return FileResponse(p, media_type="application/zip", filename=p.name)

    async def backup_restore(req, body):
        """从这台电脑上的某份备份恢复。"""
        p = await run(S.backups.path_of, str(body.get("name") or ""))
        return await run(S.backups.restore, p.read_bytes())

    async def backup_import(req, body):
        """上传备份文件恢复（换电脑）：请求体就是 zip。"""
        if not body:
            raise ApiError("empty", "没有收到备份文件", 400)
        return await run(S.backups.restore, body)

    async def auto_build_set(req, body):
        if not isinstance(body.get("enable"), bool):
            raise ApiError("bad_value", "enable 要是 true 或 false")
        S.cfg.data.auto_build = body["enable"]
        config_mod.save(S.cfg)
        return {"on": S.cfg.data.auto_build, "last": S.auto_build.last}

    async def lan_set(req, body):
        if not isinstance(body.get("lan"), bool):
            raise ApiError("bad_value", "lan 要是 true 或 false")
        S.cfg.server.lan = body["lan"]
        if not body["lan"]:
            S.lan_now = False                            # 关掉立刻生效（局域网的请求马上拒绝）；打开要重启才监听局域网
        config_mod.save(S.cfg)
        return {"lan": S.cfg.server.lan, "lan_now": S.lan_now, "note": "监听地址在下次启动时生效"}

    # ---------------------------------------------------------------- 局域网配对
    async def pair_request(req, body):
        if is_local_client(ip_of(req)):
            raise ApiError("is_local", "本机访问不用配对", 400)
        return S.guard.request_pair(ip_of(req), req.headers.get("user-agent", ""), body.get("name", ""))

    async def pair_status(req, body):
        return S.guard.pair_status(req.path_params["rid"])

    async def pair_ticket_use(req, body):
        return await run(S.guard.use_ticket, str(body.get("ticket") or ""), ip_of(req),
                         req.headers.get("user-agent", ""), body.get("name", ""))

    async def pair_pending(req, body):
        return {"items": S.guard.pending()}

    async def pair_decide(req, body):
        return await run(S.guard.decide, str(body.get("id") or ""), bool(body.get("approve")))

    async def pair_ticket_new(req, body):
        return {**S.guard.new_ticket(), "urls": lan_urls(S.port) if S.lan_now else []}

    async def devices(req, body):
        return {"items": await run(S.guard.devices)}

    async def device_revoke(req, body):
        await run(S.guard.revoke, req.path_params["did"])
        return {"ok": True}

    # ---------------------------------------------------------------- K 线
    async def bars(req, body):
        period, symbol = req.path_params["period"], req.path_params["symbol"].lower()
        if not SYM.match(symbol):
            raise ApiError("bad_request", "代码形如 sh600519")
        if period not in DAILY_BASED + MINUTE:
            raise ApiError("bad_request", "周期只能是 5m、30m、1d、1w、1mo、1q")
        adjust = req.query_params.get("adjust", "qfq")
        if adjust not in ("qfq", "none"):
            raise ApiError("bad_request", "adjust 只能是 qfq 或 none")
        try:
            limit = parse_limit(req.query_params.get("limit"))
        except ValueError:
            raise ApiError("bad_request", "limit 要是数字或 all") from None
        return await run(S.load_bars, symbol, period, adjust, limit)

    # ---------------------------------------------------------------- 交易管理
    async def search(req, body):
        return {"items": await run(pf.search, req.query_params.get("q", ""), req.query_params.get("limit", "20"))}

    sym = lambda req: req.path_params["symbol"].lower()

    async def holdings(req, body):
        return await run(pf.holdings)

    async def add_holding(req, body):
        return _json(await run(pf.add_holding, body), 201)

    async def order_holdings(req, body):
        return {"symbols": await run(pf.reorder_holdings, body.get("symbols"))}

    async def sell_holding(req, body):
        return _json(await run(pf.sell_holding, sym(req), body), 201)

    async def update_holding(req, body):
        return await run(pf.update_holding, sym(req), body)

    async def remove_holding(req, body):
        await run(pf.remove_holding, sym(req), req.query_params.get("note", ""))
        return {"ok": True}

    async def set_meta(req, body):
        return await run(pf.set_meta, body)

    async def holding_log(req, body):
        if req.method == "POST":
            await run(pf.add_note, body.get("symbol", ""), body.get("note", ""))
            return _json({"ok": True}, 201)
        return {"items": await run(pf.log, req.query_params.get("symbol") or None, req.query_params.get("limit", "200"))}

    async def diary(req, body):
        if req.method == "POST":
            return _json(await run(pf.add_diary, body.get("day"), body.get("body")), 201)
        return {"items": await run(pf.diary, req.query_params.get("limit", "30"))}

    async def delete_diary(req, body):
        await run(pf.delete_diary, req.path_params["nid"])
        return {"ok": True}

    async def watchlist(req, body):
        return await run(pf.watchlist)

    async def add_watch(req, body):
        return _json(await run(pf.add_watch, body), 201)

    async def order_watch(req, body):
        return {"symbols": await run(pf.reorder_watch, body.get("symbols"))}

    async def update_watch(req, body):
        return await run(pf.update_watch, sym(req), body)

    async def remove_watch(req, body):
        await run(pf.remove_watch, sym(req))
        return {"ok": True}

    async def stock_notes(req, body):
        if req.method == "POST":
            return _json(await run(pf.add_stock_note, body.get("symbol", ""), body.get("content")), 201)
        return {"items": await run(pf.stock_notes, req.query_params.get("symbol", ""), req.query_params.get("limit", "100"))}

    async def delete_stock_note(req, body):
        await run(pf.delete_stock_note, req.path_params["nid"])
        return {"ok": True}

    async def pools(req, body):
        return await run(pf.pools)

    async def create_pool(req, body):
        return _json(await run(pf.create_pool, body.get("name")), 201)

    async def rename_pool(req, body):
        await run(pf.rename_pool, req.path_params["pid"], body.get("name"))
        return {"ok": True}

    async def delete_pool(req, body):
        await run(pf.delete_pool, req.path_params["pid"])
        return {"ok": True}

    async def pool_members(req, body):
        if req.method == "POST":
            return await run(pf.add_members, req.path_params["pid"], body.get("symbols"))
        return await run(pf.pool_members, req.path_params["pid"])

    async def remove_member(req, body):
        await run(pf.remove_member, req.path_params["pid"], sym(req))
        return {"ok": True}

    # ---------------------------------------------------------------- 图表设置（同平台 /me/chart-settings：PUT {settings}，GET {settings, updated_at}）
    async def chart_settings(req, body):
        if req.method == "PUT":
            st = body.get("settings") if isinstance(body, dict) else None
            if not isinstance(st, dict) or len(orjson.dumps(st)) > 64 * 1024:
                raise ApiError("bad_value", "settings 要是不超过 64KB 的对象")
            now = S.clock.now().isoformat(timespec="seconds")
            with S.db.write() as c:
                c.execute("""INSERT INTO settings (key, value, updated_at) VALUES ('chart', ?, ?)
                             ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                          (json.dumps(st, ensure_ascii=False), now))
            return {"settings": st, "updated_at": now}
        return await run(read_chart_settings)

    def read_chart_settings() -> dict:
        with S.db.read() as c:
            r = c.execute("SELECT value, updated_at FROM settings WHERE key='chart'").fetchone()
        return {"settings": json.loads(r[0]), "updated_at": r[1]} if r else {"settings": None, "updated_at": None}

    # ---------------------------------------------------------------- 本机用户、导航
    async def me(req, body):
        return local_user(req.scope.get("atlas_who"))

    async def nav(req, body):
        snap = await run(S.plugins.snapshot)
        return {"groups": build_nav(NAV, snap), "dev_mode": snap.dev_mode}

    # ---------------------------------------------------------------- 报价（实时来源 + 本地收盘价，见 quotes.py）
    def parse_symbols(raw: str) -> list[str]:
        syms = list(dict.fromkeys(x.strip().lower() for x in (raw or "").split(",") if x.strip()))
        if not syms or len(syms) > MAX_QUOTES or not all(SYM.match(x) for x in syms):
            raise ApiError("bad_request", f"symbols 为 1–{MAX_QUOTES} 个形如 sh600519 的代码")
        return syms

    async def quotes(req, body):
        data, errors = await run(S.quotes.snapshot, parse_symbols(req.query_params.get("symbols", "")))
        return {"data": data, "errors": errors, "pending": []}

    async def quote_stream(req, body):
        """SSE：先推一遍当前值；之后行情轮询线程有变化就推（盘中每 3 秒取一次）；连接还在就每分钟续订。"""
        syms = parse_symbols(req.query_params.get("symbols", ""))
        loop = asyncio.get_running_loop()
        q = S.quotes.subscribe(loop, syms)

        async def gen():
            try:
                yield b"retry: 5000\n\n"
                first = await run(S.quotes.evaluate, syms)
                for it in first.values():
                    yield b"data: " + orjson.dumps(it) + b"\n\n"
                renew = time.monotonic() + 60
                while True:
                    try:
                        it = await asyncio.wait_for(q.get(), timeout=15)
                        yield b"data: " + orjson.dumps(it) + b"\n\n"
                    except asyncio.TimeoutError:
                        yield b": ping\n\n"
                    if time.monotonic() > renew:
                        renew = time.monotonic() + 60
                        S.quotes.want(syms)
            finally:
                S.quotes.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ---------------------------------------------------------------- 通达信模式启动接口（同平台 /api/v1/tdx/boot，一次拿全）
    async def tdx_boot(req, body):
        qp = req.query_params
        symbol = qp.get("symbol", "").lower()
        if not SYM.match(symbol):
            raise ApiError("bad_request", "代码形如 sh600519")
        for k in ("adjust", "dadjust"):
            if qp.get(k) and qp.get(k) not in ("qfq", "none"):
                raise ApiError("bad_request", "adjust 只能是 qfq 或 none")
        try:
            limit0 = parse_limit(qp.get("limit"), 0) if qp.get("limit") else None
            dlimit = int(qp["dbars"]) if qp.get("dbars") else BARS_DEF
        except ValueError:
            raise ApiError("bad_request", "limit 要是数字或 all") from None
        if not (BARS_RANGE[0] <= dlimit <= BARS_RANGE[1]):
            dlimit = BARS_DEF
        cs = await run(read_chart_settings)
        st = cs["settings"] or {}
        period = qp.get("period") or (st.get("period") if st.get("period") in DAILY_BASED + MINUTE else None) or qp.get("dperiod") or "1d"
        if period not in DAILY_BASED + MINUTE:
            raise ApiError("bad_request", "周期只能是 5m、30m、1d、1w、1mo、1q")
        adjust = qp.get("adjust") or (st.get("adjust") if st.get("adjust") in ("qfq", "none") else None) or qp.get("dadjust") or "qfq"
        sb = st.get("bars")
        limit = limit0 or (sb if isinstance(sb, int) and not isinstance(sb, bool) and BARS_RANGE[0] <= sb <= BARS_RANGE[1] else dlimit)
        sec = await run(pf.security, symbol)
        user = local_user(req.scope.get("atlas_who"))
        try:
            bars = await run(S.load_bars, symbol, period, adjust, limit)
        except DataError as e:
            return _json({"error": e.to_dict(), "security": sec, "user": user}, 404 if e.code == "not_found" else 502)
        bars["limit"] = qp.get("limit") if limit0 else limit
        data, errors = await run(S.quotes.snapshot, [symbol])
        quote = data.get(symbol) or {"error": errors.get(symbol)}
        return {"bars": bars, "security": sec, "quote": quote, "user": user,
                "chart_settings": cs if cs["settings"] is not None else None,
                "entitlements": {"kline": "free", "layers": []}}

    # ---------------------------------------------------------------- 收费作品（O3 第 3 批）：在市场里添加的，公式和 K 线都在平台
    async def work_installs(req, body):
        kind = req.query_params.get("kind") or None
        return {"items": await run(S.remote.works, kind)}

    async def work_run(req, body):
        """K 线页的作品指标：前端照常带上图上这段 K 线，本机不发给平台（平台用自己的 K 线算），只用来按时间对齐结果。"""
        symbol = str(body.get("symbol") or "").lower()
        if not SYM.match(symbol):
            raise ApiError("bad_value", "代码形如 sh600519")
        values = body.get("values") or {}
        if not isinstance(values, dict):
            raise ApiError("bad_value", "values 要是 {参数: 数}")
        bars_in = body.get("bars") if isinstance(body.get("bars"), dict) else {}
        out = await run(S.remote.work_run, req.path_params["wid"], symbol, str(body.get("period") or "1d"), values,
                        bool(body.get("confirm")), str(body.get("idem") or ""))
        return align_work(out, list(bars_in.get("t") or []))

    # ---------------------------------------------------------------- 本地创作（O2 第 1 批）：公式、策略、回测、选股
    # 路径和返回形状同平台 formula_routes / strategy_routes / screen_routes；没有额度和计费。
    docs_cache: dict = {}

    async def formula_docs(req, body):
        if "v" not in docs_cache:
            from atlas_core.formula import functions_doc
            docs_cache["v"] = functions_doc()
        return docs_cache["v"]

    async def formula_check(req, body):
        return await run(check_formula, body.get("source", ""), body.get("params") or [])

    async def formula_run(req, body):
        src, params = body.get("source"), body.get("params")
        if body.get("id") is not None:
            f = await run(S.formulas.get, body["id"])
            src, params = f["source"], f["params"]
        if not isinstance(src, str) or not src.strip():
            raise ApiError("bad_value", "没有公式")
        bars_in = body.get("bars")
        if not isinstance(bars_in, dict):
            raise ApiError("bad_value", "要带上 K 线（bars）")
        symbol = str(body.get("symbol") or "").lower()
        if symbol and not SYM.match(symbol):
            raise ApiError("bad_value", "代码形如 sh600519")
        payload = {"source": src, "params": params or [], "values": body.get("values") or {}, "bars": bars_in,
                   "period": str(body.get("period") or "1d"), "symbol": symbol}
        key = "formula:" + hashlib.sha256(orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)).hexdigest()
        return await S.compute.run("formula.run", payload, timeout=15, cache_key=key)

    async def my_formulas(req, body):
        return await run(S.formulas.list, req.query_params.get("kind") or None)

    async def my_formula_create(req, body):
        return await run(S.formulas.create, body)

    async def my_formula(req, body):
        fid = req.path_params["fid"]
        if req.method == "GET":
            return await run(S.formulas.get, fid)
        if req.method == "PUT":
            return await run(S.formulas.update, fid, body)
        kind = (await run(S.formulas.get, fid))["kind"]
        out = await run(S.formulas.delete, fid)
        await run(S.publisher.forget, kind, fid)            # 发布的对应关系（平台上的作品不动）
        return out

    async def my_formula_versions(req, body):
        return await run(S.formulas.versions, req.path_params["fid"])

    async def my_formula_restore(req, body):
        return await run(S.formulas.restore, req.path_params["fid"], body.get("version"))

    async def strategy_blocks(req, body):
        if "blocks" not in docs_cache:
            from atlas_core.strategy import catalog, templates
            docs_cache["blocks"] = {**catalog(), "templates": templates()}
        return docs_cache["blocks"]

    async def strategy_check(req, body):
        return await run(check_strategy, body.get("definition"))

    async def strategy_adopt(req, body):
        from atlas_core.strategy import StrategyError, adopt_formula
        try:
            d = await run(adopt_formula, body.get("definition") or {}, str(body.get("formula") or ""))
        except StrategyError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "definition": d}

    async def my_strategies(req, body):
        return await run(S.strategies.list)

    async def my_strategy_create(req, body):
        return await run(S.strategies.create, body)

    async def my_strategy(req, body):
        sid = req.path_params["sid"]
        if req.method == "GET":
            v = req.query_params.get("version")
            return await run(S.strategies.get, sid, int(v) if v and v.isdigit() else None)
        if req.method == "PUT":
            return await run(S.strategies.update, sid, body)
        out = await run(S.strategies.delete, sid)
        await run(S.publisher.forget, "strategy", sid)
        return out

    async def my_strategy_versions(req, body):
        return await run(S.strategies.versions, req.path_params["sid"])

    def ymd(v, name):
        if v in (None, ""):
            return None
        s = str(v).replace("-", "")
        if not (len(s) == 8 and s.isdigit()):
            raise ApiError("bad_value", f"{name}要写成 2015-01-05 这样")
        return int(s)

    def industries() -> dict:
        with S.db.read() as c:
            return {r["symbol"]: r["industry"] for r in c.execute(
                "SELECT symbol, industry FROM securities WHERE kind='stock' AND industry <> ''").fetchall()}

    async def bt_start(req, body):
        v = body.get("version")
        st = await run(S.strategies.get, body.get("strategy_id") or 0, int(v) if str(v or "").isdigit() else None)
        start, end = ymd(body.get("start"), "开始日期"), ymd(body.get("end"), "结束日期")
        if start and end and start >= end:
            raise ApiError("bad_value", "开始日期要早于结束日期")
        try:
            cash = float(body.get("cash") or 1_000_000)
        except (TypeError, ValueError):
            raise ApiError("bad_value", "初始资金要是数字") from None
        if not 10_000 <= cash <= 1e9:
            raise ApiError("bad_value", "初始资金要在 1 万～10 亿之间")
        await run(S.bars.panel)                           # 还没建库：如实报错，不登记
        d = st["definition"]
        scope = await run(S.screens.resolve_scope, d["universe"]["scope"])
        # 纯板块范围交给回测引擎按代码规则全历史判断（含已退市股，消除幸存者偏差）
        syms = None if (scope["symbols"] is None or scope["key"].startswith("b:")) else sorted(scope["symbols"])
        params = {"start": start, "end": end, "cash": cash, "scope_label": scope["label"], "phase_version": None}
        rec = await run(S.backtests.start, st, params)
        payload = {"definition": d, "symbols": syms, "start": start, "end": end, "cash": cash, "phases": None,
                   "industry": await run(industries)}

        def go():                                         # 后台线程里等计算进程算完（不占事件循环）
            try:
                res = S.compute.run_sync("backtest.run", payload, timeout=BACKTEST_TIMEOUT, priority="backtest")
            except ApiError as e:
                res = {"ok": False, "error": e.message}
            except Exception as e:  # noqa: BLE001  后台任务不能把错误丢掉
                log.exception("回测 %s 出错", rec["id"])
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            S.backtests.finish(rec["id"], res)

        threading.Thread(target=go, name=f"atlas-backtest-{rec['id']}", daemon=True).start()
        return rec

    async def bt_list(req, body):
        sid = req.query_params.get("strategy_id")
        lim = req.query_params.get("limit") or ""
        return await run(S.backtests.list, int(sid) if sid and sid.isdigit() else None, int(lim) if lim.isdigit() else 30)

    async def bt_one(req, body):
        return await run(S.backtests.get, req.path_params["rid"])

    async def screen_index(req, body):
        scopes = await run(S.screens.scope_menu)
        latest = await run(S.screens.runs, 1)
        mine = (await run(S.formulas.list, "screen"))["items"]
        snap = await run(PM.snapshot)
        screeners = [{"plugin": pid, "plugin_name": info.name, "version": info.version, "id": x["id"], "title": x["title"],
                      "summary": x.get("summary") or "", "params": x.get("params") or []}
                     for pid, info in sorted(snap.plugins.items()) for x in info.screeners]
        works = await run(S.remote.works, "screen")
        return {"screeners": screeners, "scopes": scopes, "latest": latest[0] if latest else None,
                "formulas": [{"id": f["id"], "name": f["name"], "params": f["params"], "note": f["note"]} for f in mine],
                "works": [{"id": w["work_id"], "name": w["name"], "params": w["params"], "author": w["author"], "mine": w["mine"],
                           "price_text": w["price_text"], "plugin_id": w["plugin_id"]} for w in works]}

    async def screen_run(req, body):
        """我的选股公式：每只股票最近 600 根日线跑公式，最后一条输出在最后一根成立就选中。"""
        if body.get("work") is not None:
            return await work_screen(body)
        if body.get("formula") is None:
            return await plugin_screen(body)
        f = await run(S.formulas.get, body.get("formula"))
        if f["kind"] != "screen":
            raise ApiError("bad_value", "这是指标，不是选股公式")
        values = clean_values(f["params"], body.get("params"))
        scope = await run(S.screens.resolve_scope, body.get("scope"))
        panel = await run(S.bars.panel)
        syms = sorted(scope["symbols"]) if scope["symbols"] is not None else None
        payload = {"source": f["source"], "params": f["params"], "values": values, "symbols": syms}
        key = "fscreen:" + hashlib.sha256(orjson.dumps([payload, panel.version or ""], option=orjson.OPT_SORT_KEYS)).hexdigest()
        res = await S.compute.run("formula.screen", payload, timeout=SCREEN_TIMEOUT, cache_key=key)
        if not res.get("ok"):
            e = res.get("error") or {}
            raise ApiError("formula_error", (f"第 {e['line']} 行第 {e['col']} 列：" if e.get("line") else "")
                           + e.get("message", "公式算不出来"), 400, formula_error=e)
        label = "我的选股公式·" + f["name"]
        for h in res["hits"]:
            h["source"] = label
            h["note"] = "，".join(f"{n}={'--' if v is None else v}" for n, v in (h.get("values") or {}).items())
        out = await run(S.screens.finish, res, scope)
        saved = await run(S.screens.save, "me/formula", str(f["id"]), "我的选股公式：" + f["name"], values, scope, out)
        saved["suspended"] = res.get("suspended", 0)
        saved["seconds"] = res.get("seconds")
        return saved

    async def work_screen(body):
        """添加的收费选股公式作品：在平台上算（公式不出平台），本机按范围再筛一遍、存记录。"""
        try:
            wid = int(body.get("work"))
        except (TypeError, ValueError):
            raise ApiError("bad_value", "work 要是作品编号") from None
        w = await run(S.remote.work, wid)
        scope = await run(S.screens.resolve_scope, body.get("scope"))
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        res = await run(S.remote.work_screen, wid, params, scope, bool(body.get("confirm")), str(body.get("idem") or ""))
        out = await run(S.screens.finish, res, scope)
        saved = await run(S.screens.save, w["plugin_id"], "w" + str(wid), "作品：" + w["name"], params, scope, out)
        saved.update(suspended=res.get("suspended", 0), billing=res.get("billing"), remote=True)
        return saved

    async def screen_runs(req, body):
        lim = req.query_params.get("limit") or ""
        return {"runs": await run(S.screens.runs, int(lim) if lim.isdigit() else 30)}

    async def screen_one(req, body):
        return await run(S.screens.run, req.path_params["rid"])

    async def compute_status(req, body):
        return S.compute.status()

    # ---------------------------------------------------------------- 插件（O2 第 2 批）：路径和返回形状同平台 plugin_routes
    PM = S.plugins
    pid_of = lambda req: req.path_params["pub"] + "/" + req.path_params["name"]

    async def plugins_list(req, body):
        out = await run(PM.list)
        for p in out["plugins"]:
            p["installed"] = True
            p.setdefault("missing_grants", [])
        return out

    async def plugin_install(req, body):
        """请求体是 .atlaspkg 文件原样；?grant=权限1,权限2（同意的权限，逗号隔开）。"""
        g = req.query_params.get("grant")
        grant = [x for x in g.split(",") if x] if g is not None else None
        return await run(PM.install, body, grant)

    async def plugin_rollback(req, body):
        return await run(PM.rollback, pid_of(req))

    async def plugin_uninstall(req, body):
        purge = req.query_params.get("purge") == "1"
        out = await run(PM.uninstall, pid_of(req), purge)
        if purge:
            await run(S.push.forget, pid_of(req))
            await run(S.datasources.forget, pid_of(req))
            await run(S.remote.forget, pid_of(req))
        return out

    async def plugin_enabled(req, body):
        if not isinstance(body.get("enabled"), bool):
            raise ApiError("bad_value", "enabled 要是 true / false")
        return await run(PM.set_enabled, pid_of(req), body["enabled"])

    async def plugin_grant(req, body):
        return await run(PM.grant, pid_of(req), body.get("grant"))

    async def plugin_options(req, body):
        pid = pid_of(req)
        if req.method == "PUT":
            return {"options": await run(PM.set_option, pid, str(body.get("key") or ""), body.get("value"))}
        info = await run(PM.get, pid)
        return {"settings": info.settings if info else [], "options": await run(PM.options, pid)}

    async def plugin_page(req, body):
        pg = await run(PM.page, pid_of(req), req.path_params["page"])
        if pg is None:
            raise ApiError("not_installed", "没有安装这个插件，或没有这个页面", 404)
        return pg

    async def dev_mode(req, body):
        if req.method == "POST":
            if not isinstance(body.get("on"), bool):
                raise ApiError("bad_value", "on 要是 true / false")
            await run(PM.set_dev_mode, body["on"])
        return {"dev_mode": await run(PM.dev_mode)}

    async def dev_link(req, body):
        return await run(PM.link_dev, body.get("path"), body.get("grant"))

    async def plugin_web_file(req: Request) -> Response:
        got = await run(PM.web_file, pid_of(req), req.path_params["path"])
        if got is None:
            return Response(status_code=404)
        path, media, dev = got
        # 插件包按版本缓存（前端请求带 ?v=版本）；开发者模式的文件夹改了马上生效，不缓存
        return FileResponse(path, media_type=media, headers={"Cache-Control": "no-store" if dev else "private, max-age=86400"})

    # ---------------------------------------------------------------- 插件运行（O2 第 2 批后半）：路径和返回形状同平台
    # facts_routes / columns_routes / cards_routes / data_routes / screen_routes；插件代码在插件子进程里跑，网关不算。
    # 没有计费：billing 恒为 {charged: 0}，不会返回 402。
    RT = S.plugin_rt
    NO_BILL = {"charged": 0, "why": "local"}

    def slot(periods) -> str:
        """用到分钟线的结果按 5 分钟一片换缓存键（通达信盘后下载了新的分钟线，过一会儿就算新的）。"""
        return f"m{int(time.time()) // 300}" if any(p in MINUTE for p in periods if p) else ""

    def prod_tag(pids) -> str:
        """清单 products 声明的插件产出版本（产出换了，依赖它的结果要重算）。"""
        if not pids:
            return ""
        v = products_mod.product_versions(S.cfg.home, pids)
        return ":" + ",".join(f"{k}@{x}" for k, x in sorted(v.items()))

    def loaded(pid: str):
        info = PM.get(pid)
        if info is None:
            raise ApiError("not_installed", "没有安装这个插件，或者它没有加载（看「插件中心 → 我的」）", 404)
        return info

    async def plugin_facts(req, body):
        pid = pid_of(req)
        period, symbol = req.path_params["period"], req.path_params["symbol"].lower()
        adjust = req.query_params.get("adjust", "qfq")
        if not SYM.match(symbol) or adjust not in ("qfq", "none"):
            raise ApiError("bad_request", "代码形如 sh600519，adjust 只能是 qfq 或 none")
        info = await run(loaded, pid)
        eng = (info.raw.get("provides") or {}).get("engine") or {}
        if period not in (eng.get("periods") or []):
            raise ApiError("bad_period", f"「{info.name}」不支持这个周期")
        if is_remote(info):                       # 远程插件：平台算（K 线也是平台的），最后一根和本机对不上时带 mismatch
            q = req.query_params
            out = await run(S.remote.facts, pid, period, symbol, adjust, q.get("confirm") == "1", q.get("idem") or "")
            try:
                t = (await run(S.bars.load, symbol, period, adjust, 1))["t"]
            except DataError:
                t = []
            if t and out.get("last_bar") is not None and int(out["last_bar"]) != int(t[-1]):
                out["mismatch"] = {"remote": int(out["last_bar"]), "local": int(t[-1])}
            return out
        panel = await run(S.bars.panel)
        snap = await run(PM.snapshot)
        used = [period, *(eng.get("inputs") or ()), *(r.get("period") for r in eng.get("refs") or ())]
        key = f"facts:{pid}:{snap.web_version(pid)}:{symbol}:{period}:{adjust}:p{panel.version}{slot(used)}{prod_tag(eng.get('products'))}"
        out = await RT.run("plugin.facts", {"plugin": pid, "symbol": symbol, "period": period, "adjust": adjust},
                           timeout=float(min(120, max(5, eng.get("timeout", 20)))), cache_key=key)
        return {"facts": out["facts"], "plugin": pid, "version": out["version"], "period": period, "adjust": adjust,
                "last_bar": out["last_bar"], "cached": False, "billing": NO_BILL}

    def security_meta(symbol: str) -> dict:
        """证券资料（列声明了 meta / limits 时给）：本机证券表的名称、ST、退市整理、上市日；没有流通股本。"""
        with S.db.read() as c:
            r = c.execute("SELECT name, kind, is_st, status, list_date FROM securities WHERE symbol=?", (symbol,)).fetchone()
        idx = bool(r and r["kind"] == "index")
        lst = str(r["list_date"] or "") if r else ""
        return {"symbol": symbol, "name": r["name"] if r else None, "index": idx,
                "is_st": None if not r else (False if idx else bool(r["is_st"])),
                "is_delisting": None if not r else r["status"] == "delisting",
                "list_date": f"{lst[:4]}-{lst[4:6]}-{lst[6:8]}" if len(lst) == 8 else None,
                "float_shares": None, "suspended": None, "as_of": None}

    def column_rows(place: str, granted: set) -> list[tuple[str, dict]]:
        """持仓表：代码 + 买入日、成本（用户同意了读持仓才给）；观察池：代码 + 总资产（同意了读观察池才给）。"""
        if place == "holdings":
            ok = "read:holdings" in granted
            return [(h["symbol"], {"buy_date": h.get("buy_date") if ok else None,
                                   "cost": float(h["cost"]) if ok and h.get("cost") is not None else None})
                    for h in pf.holdings()["holdings"]]
        meta = pf.holdings().get("meta") or {}
        total = meta.get("total_asset") if "read:watchlist" in granted else None
        return [(w["symbol"], {"total_asset": float(total) if total is not None else None}) for w in pf.watchlist()["items"]]

    async def plugin_columns(req, body):
        place = req.path_params["place"]
        if place not in ("holdings", "watchlist"):
            raise ApiError("bad_request", "位置只能是 holdings 或 watchlist")
        only = req.query_params.get("only")
        snap = await run(PM.snapshot)
        granted = {e["id"]: set(e["granted"]) for e in snap.entries}
        cols = [(info, c) for pid, info in sorted(snap.plugins.items()) if not only or pid == only
                for c in info.columns if c.get("place") == place]
        if not cols:
            return {"columns": [], "rows": {}}
        panel = await run(S.bars.panel)
        out_cols, rows = [], {}
        for info, col in cols:
            symbols = (await run(column_rows, place, granted.get(info.id, set())))[:200]
            for s, _ in symbols:
                rows.setdefault(s, {})
            opts = await run(PM.options, info.id) if col.get("options") else {}
            if is_remote(info):                   # 远程插件：一列一次请求，个人字段只有列声明了的（没同意读持仓的是空）
                res = await run(S.remote.columns, info.id, col["id"],
                                [{"symbol": s, "params": {k: p.get(k) for k in col.get("params") or ()}} for s, p in symbols],
                                {o["key"]: opts.get(o["key"]) for o in col.get("options") or ()}, req.query_params.get("confirm") == "1")
                cid = info.id + "#" + col["id"]
                miss = res.get("error") or {"code": "missing", "message": "平台没有返回这只"}
                for s, _ in symbols:
                    rows[s][cid] = (res.get("rows") or {}).get(s) or {"error": miss}
                out_cols.append({"key": cid, "plugin": info.id, "name": info.name, "version": snap.web_version(info.id), "id": col["id"],
                                 "options": [dict(o, value=opts.get(o["key"])) for o in col.get("options") or ()],
                                 "title": col.get("title"), "headers": col.get("headers") or [], "web": col.get("web"),
                                 "need": res.get("need"), "remote": True, "stale": res.get("stale"),
                                 "stale_reason": res.get("stale_reason")})
                continue
            keys = list(col.get("params") or ()) + [o["key"] for o in col.get("options") or ()]
            dep_ver = ",".join(f"{u.get('plugin')}@{snap.web_version(u['plugin'])}" for u in col.get("uses") or ()
                               if u.get("plugin") in snap.plugins)
            used = [*(col.get("inputs") or ()), *(r.get("period") for r in col.get("refs") or ()),
                    *(p for u in col.get("uses") or () for p in u.get("periods") or ())]
            timeout = float(min(120, max(5, col.get("timeout", 30))))

            async def one(s: str, p: dict, col=col, info=info, keys=keys, opts=opts, dep_ver=dep_ver, used=used, timeout=timeout):
                params = {k: {**p, **opts}.get(k) for k in keys}
                meta = await run(security_meta, s) if col.get("meta") or col.get("limits") else {}
                ph = hashlib.sha1(orjson.dumps([params, dep_ver], option=orjson.OPT_SORT_KEYS)).hexdigest()[:12]
                key = f"col:{info.id}:{snap.web_version(info.id)}:{col['id']}:{s}:p{panel.version}{slot(used)}:{ph}{prod_tag(col.get('products'))}"
                try:
                    out = await RT.run("plugin.column", {"plugin": info.id, "column": col["id"], "symbol": s, "adjust": "qfq",
                                                         "params": params, "meta": meta}, timeout=timeout, cache_key=key)
                except ApiError as e:
                    return {"error": {"code": e.code, "message": e.message}}
                return {"value": out["value"], "cached": False, "billing": NO_BILL}
            res = await asyncio.gather(*[one(s, p) for s, p in symbols])
            cid = info.id + "#" + col["id"]
            for (s, _), r in zip(symbols, res):
                rows[s][cid] = r
            out_cols.append({"key": cid, "plugin": info.id, "name": info.name, "version": snap.web_version(info.id), "id": col["id"],
                             "options": [dict(o, value=opts.get(o["key"])) for o in col.get("options") or ()],
                             "title": col.get("title"), "headers": col.get("headers") or [], "web": col.get("web"), "need": None})
        return {"columns": out_cols, "rows": rows}

    async def plugin_cards(req, body):
        from atlas_core.plugin.manifest import CARD_PLACES
        place = req.path_params["place"]
        if place not in CARD_PLACES:
            raise ApiError("bad_request", "位置只能是 " + "、".join(CARD_PLACES))
        snap = await run(PM.snapshot)
        out = []
        for pid, info in sorted(snap.plugins.items()):
            for c in info.cards:
                if c.get("place") != place:
                    continue
                out.append({"plugin": pid, "name": info.name, "version": snap.web_version(pid), "id": c.get("id"),
                            "title": c.get("title"), "data": c.get("data"), "params": dict(c.get("params") or {}),
                            "web": c.get("web"), "order": int(c.get("order", 100)), "span": int(c.get("span", 1)),
                            "risk_level": info.raw.get("risk_level"), "group": (info.raw.get("navigation") or {}).get("group")})
        out.sort(key=lambda x: (x["order"], x["plugin"], x["id"]))
        return {"cards": out}

    DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

    def clean_data_params(spec: dict, q) -> dict:
        """数据函数的参数按清单校验（同平台 data_routes.clean_params）：类型、可选值、上下限；没给的用默认值。"""
        out = {}
        for p in spec.get("params") or []:
            name, typ = p["name"], p.get("type", "str")
            v = q.get(name)
            if v is None or v == "":
                out[name] = p.get("default")
                continue
            if typ == "int":
                try:
                    v = int(v)
                except ValueError:
                    raise ApiError("bad_value", f"{name} 要是整数") from None
                if ("min" in p and v < p["min"]) or ("max" in p and v > p["max"]):
                    raise ApiError("bad_value", f"{name} 超出范围")
            elif typ == "date" and not DATE.match(str(v)):
                raise ApiError("bad_value", f"{name} 要是 YYYY-MM-DD")
            elif typ == "symbol":
                v = str(v).lower()
                if not SYM.match(v):
                    raise ApiError("bad_value", f"{name} 要是 sh600519 这样的代码")
            elif typ in ("str", "text"):
                v = str(v)
                cap = 65000 if typ == "text" else 1000
                if len(v) > min(cap, int(p.get("max_len") or (cap if typ == "text" else 64))):
                    raise ApiError("bad_value", f"{name} 太长")
            if p.get("choices") and v not in p["choices"]:
                raise ApiError("bad_value", f"{name} 只能是 {'、'.join(map(str, p['choices']))}")
            out[name] = v
        return out

    async def plugin_data(req, body):
        pid, did = pid_of(req), req.path_params["did"]
        info = await run(loaded, pid)
        spec = info.data(did)
        if spec is None:
            raise ApiError("not_found", "插件没有这个数据", 404)
        params = clean_data_params(spec, req.query_params)
        if is_remote(info):
            q = req.query_params
            return await run(S.remote.data, info, spec, params, q.get("confirm") == "1", q.get("idem") or "")
        snap = await run(PM.snapshot)
        ttl = max(30, int(spec.get("ttl", 60)))
        ph = hashlib.sha1(orjson.dumps(params, option=orjson.OPT_SORT_KEYS, default=str)).hexdigest()[:12]
        pv = (await run(S.bars.panel)).version if spec.get("market") else "-"
        payload = {"plugin": pid, "data": did, "params": params}
        key = f"data:{pid}:{snap.web_version(pid)}:{did}:{ph}:p{pv}:t{int(time.time()) // ttl}{prod_tag(spec.get('products'))}"
        if spec.get("user"):                      # 按用户（单用户）：插件存储会变，不缓存
            payload["user"] = 1
            key = None
        out = await RT.run("plugin.data", payload, timeout=float(min(120, max(5, spec.get("timeout", 30)))), cache_key=key)
        return {"value": out["value"], "cached": False, "billing": NO_BILL}

    async def plugin_screen(body):
        """插件提供的选股器：插件算全市场，网关按范围筛、剔除 ST、补名称、存记录（同平台 screen_routes.run）。"""
        pid, sid = str(body.get("plugin") or ""), str(body.get("screener") or "")
        info = await run(loaded, pid)
        spec = info.screener(sid)
        if spec is None:
            raise ApiError("not_found", "没有这个选股条件", 404)
        params = clean_screener_params(spec, body.get("params"))
        scope = await run(S.screens.resolve_scope, body.get("scope"))
        if is_remote(info):                       # 远程插件：平台算（扣费确认 402 原样给前端），本机按范围再筛、存记录
            res = await run(S.remote.screen, pid, sid, params, scope, bool(body.get("confirm")), str(body.get("idem") or ""))
            out = await run(S.screens.finish, res, scope)
            saved = await run(S.screens.save, pid, sid, info.name + "：" + str(spec.get("title") or sid), params, scope, out)
            saved.update(billing=res.get("billing"), remote=True)
            return saved
        snap = await run(PM.snapshot)
        panel = await run(S.bars.panel)
        ph = hashlib.sha1(orjson.dumps(params, option=orjson.OPT_SORT_KEYS)).hexdigest()[:12]
        key = f"pscreen:{pid}:{snap.web_version(pid)}:{sid}:{ph}:p{panel.version}{prod_tag(spec.get('products'))}"
        res = await RT.run("plugin.screen", {"plugin": pid, "screener": sid, "params": params},
                           timeout=float(min(300, max(10, spec.get("timeout", SCREEN_TIMEOUT)))), cache_key=key)
        out = await run(S.screens.finish, res, scope)
        saved = await run(S.screens.save, pid, sid, info.name + "：" + str(spec.get("title") or sid), params, scope, out)
        saved["seconds"] = res.get("seconds")
        return saved

    async def plugin_runtime_status(req, body):
        return RT.status()

    # ---------------------------------------------------------------- 消息中心（顶栏铃铛）：路径和返回形状同平台 notify_routes
    async def notices_list(req, body):
        q = req.query_params
        try:
            before = int(q["before"]) if q.get("before") else None
            limit = int(q.get("limit") or 30)
        except ValueError:
            raise ApiError("bad_request", "before、limit 要是整数") from None
        return await run(S.notices.list, before, limit)

    async def notices_unread(req, body):
        return {"unread": await run(S.notices.unread)}

    async def notices_read(req, body):
        ids = body.get("ids")
        if ids is not None and not (isinstance(ids, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in ids)):
            raise ApiError("bad_request", "ids 要是消息编号列表")
        n = await run(S.notices.mark_read, ids)
        return {"marked": n, "unread": await run(S.notices.unread)}

    # ---------------------------------------------------------------- 插件任务：用户自己运行（同平台 run_routes），任务一览（本机的）
    async def plugin_run_start(req, body):
        pid, jid = pid_of(req), req.path_params["job"]
        info = await run(loaded, pid)
        spec = next((j for j in info.jobs if j.get("id", "run") == jid), None)
        od = (spec or {}).get("on_demand")
        if not od:
            raise ApiError("not_found", "这个插件没有可以自己运行的任务", 404)
        given = body.get("params") or {}
        if not isinstance(given, dict):
            raise ApiError("bad_value", "params 要是 {参数: 值}")
        params = clean_data_params(od, given)
        return await run(S.jobs.start_manual, pid, jid, params)

    async def plugin_run_last(req, body):
        return {"run": await run(S.jobs.last_run, pid_of(req), req.path_params["job"])}

    async def plugin_run_get(req, body):
        return await run(S.jobs.get_run, req.path_params["rid"])

    async def plugin_jobs(req, body):
        return await run(S.jobs.overview, pid_of(req))

    # ---------------------------------------------------------------- 推送渠道（插件的 notifier）：密钥只在电脑上填
    async def notifiers_list(req, body):
        return {"channels": await run(S.push.channels)}

    async def notifier_save(req, body):
        return await run(S.push.save, pid_of(req) + "#" + req.path_params["nid"], body)

    async def notifier_test(req, body):
        return await run(S.push.test, pid_of(req) + "#" + req.path_params["nid"])

    # ---------------------------------------------------------------- 连接市场（O3 第 1 批）：改设置、连接、解绑只限本机
    async def market_account(req, body):
        return await run(S.market.status, req.query_params.get("refresh") == "1")   # refresh=1：不用缓存，马上问市场

    async def market_settings(req, body):
        return await run(S.market.set_settings, body.get("url"), body.get("device_name"))

    async def market_connect(req, body):
        if req.method == "DELETE":
            if req.query_params.get("pending") == "1":            # 只是不等了（还没授权）
                await run(S.market.cancel)
                return await run(S.market.status)
            return await run(S.market.disconnect)
        return await run(S.market.connect)

    # ---------------------------------------------------------------- 市场目录与下载（O3 第 2 批）：下载、安装、检查清单只限本机
    async def market_catalog(req, body):
        out = await run(S.shelf.catalog)
        try:
            await run(S.remote.sync_works, out["items"])      # 账号上添加、移除的收费作品同步到本机
        except ApiError:
            pass
        return out

    async def market_work(req, body):
        return await run(S.shelf.work, req.path_params["wid"])

    async def market_work_download(req, body):
        return await run(S.shelf.download_work, req.path_params["wid"])

    async def market_work_image(req, body):
        raw, ctype = await run(S.shelf.work_image, req.path_params["iid"])
        return Response(raw, media_type=ctype, headers={"Cache-Control": "private, max-age=3600"})

    async def market_plugin(req, body):
        return await run(S.shelf.plugin, pid_of(req))

    async def market_plugin_install(req, body):
        g = body.get("grant") if isinstance(body, dict) else None
        return await run(S.shelf.install_plugin, pid_of(req), g)

    async def plugin_billing(req, body):
        return await run(S.remote.billing, pid_of(req))

    async def plugin_buy(req, body):
        return await run(S.remote.buy, pid_of(req), body.get("days"), str(body.get("idem") or ""))

    async def plugin_billing_prefs(req, body):
        return await run(S.remote.prefs, pid_of(req), body.get("auto"), body.get("daily_cap"))

    async def market_consent(req, body):
        return await run(S.market.consent, body.get("agreed"))

    async def market_work_add(req, body):
        return await run(S.remote.add_work, req.path_params["wid"], req.method == "POST")

    async def market_manifest(req, body):
        if req.method == "POST":
            return await run(S.shelf.check_manifest)
        return await run(S.shelf.manifest_state)

    # ---------------------------------------------------------------- 发布作品和插件（O4 第 1、3 批）：改东西的只限本机
    async def pub_developer(req, body):
        return await run(S.publisher.developer)

    async def pub_local(req, body):
        return await run(S.publisher.local_state)

    async def pub_item(req, body):
        kind, lid = req.path_params["kind"], req.path_params["lid"]
        if req.method == "POST":
            return await run(S.publisher.publish, kind, lid, body.get("form") or {})
        return await run(S.publisher.status, kind, lid)

    async def pub_works(req, body):
        return await run(S.publisher.works)

    async def pub_work(req, body):
        wid = req.path_params["wid"]
        if req.method == "PUT":
            return await run(S.publisher.update, wid, body)
        if req.method == "DELETE":
            return await run(S.publisher.delete, wid)
        return await run(S.publisher.work, wid)

    async def pub_submit(req, body):
        return await run(S.publisher.submit, req.path_params["wid"], bool(body.get("retry")))

    async def pub_price(req, body):
        return await run(S.publisher.price, req.path_params["wid"], body.get("pricing"))

    async def pub_cancel(req, body):
        return await run(S.publisher.cancel, req.path_params["wid"])

    async def pub_offline(req, body):
        return await run(S.publisher.offline, req.path_params["wid"], bool(body.get("offline", True)))

    async def pub_image_add(req, body):
        return await run(S.publisher.add_image, body.get("data"))

    async def pub_image(req, body):
        raw, ctype = await run(S.publisher.image, req.path_params["iid"])
        return Response(raw, media_type=ctype, headers={"Cache-Control": "private, max-age=3600"})

    async def pub_packages(req, body):
        if req.method == "POST":
            import base64
            import binascii
            try:
                raw = base64.b64decode(str(body.get("data") or ""), validate=True)
            except (binascii.Error, ValueError):
                raise ApiError("bad_package", "插件包要用 base64 传", 400) from None
            return await run(S.publisher.upload_package, body.get("filename"), raw)
        return await run(S.publisher.packages)

    # ---------------------------------------------------------------- 策略订阅与信号（O4 第 2 批）：订阅开关、马上拉一次只限本机
    async def sig_subs(req, body):
        return await run(S.signals.subs)

    async def sig_sub(req, body):
        wid = req.path_params["wid"]
        if req.method == "POST":
            return await run(S.signals.set_sub, wid, body)
        return await run(S.signals.sub_state, wid)

    async def sig_book(req, body):
        return await run(S.signals.book, req.path_params["wid"])

    async def sig_record(req, body):
        return await run(S.signals.record, req.path_params["wid"], req.query_params.get("seg"))

    async def sig_poll(req, body):
        return await run(S.signals.poll)

    # ---------------------------------------------------------------- 页面
    def token_for(req: Request) -> str:
        return S.guard.local_token if (req.client and is_local_client(req.client.host)) else ""

    built = bool(S.web_dist and (S.web_dist / "modern" / "index.html").exists())

    async def pair_page(req: Request) -> Response:
        if built:                                         # 完整前端自带配对界面
            return RedirectResponse("/" + (("?" + req.url.query) if req.url.query else ""), status_code=302)
        return FileResponse(STATIC / "pair.html", media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-store"})

    R = lambda path, fn, methods=("GET",), **kw: Route(path, api(fn, **kw), methods=list(methods))
    routes = [
        R("/api/v1/ping", ping),
        R("/api/v1/system/status", status),
        R("/api/v1/setup/tdx", tdx_check, local_only=True),
        R("/api/v1/setup/tdx", tdx_set, ("POST",), local_only=True),
        R("/api/v1/setup/tdx/find", tdx_find, local_only=True),
        R("/api/v1/setup/dirs", setup_dirs, local_only=True),
        R("/api/v1/setup/lan", lan_set, ("POST",), local_only=True),
        R("/api/v1/setup/auto-build", auto_build_set, ("POST",), local_only=True),
        R("/api/v1/setup/data-source", data_source_set, ("POST",), local_only=True),
        R("/api/v1/datasources", datasource_list),
        R("/api/v1/datasources/{pub}/{name}/{sid}", datasource_save, ("PUT",), local_only=True),
        R("/api/v1/datasources/{pub}/{name}/{sid}/test", datasource_test, ("POST",), local_only=True),
        R("/api/v1/backup", backup_list, local_only=True),
        R("/api/v1/backup", backup_make, ("POST",), local_only=True),
        R("/api/v1/backup/file/{name}", backup_download, local_only=True),
        R("/api/v1/backup/restore", backup_restore, ("POST",), local_only=True),
        R("/api/v1/backup/import", backup_import, ("POST",), local_only=True, raw_max=backup_mod.MAX_IMPORT),
        R("/api/v1/data/build", build_start, ("POST",), local_only=True),
        R("/api/v1/data/build", build_state),
        R("/api/v1/pair/request", pair_request, ("POST",)),
        R("/api/v1/pair/status/{rid}", pair_status),
        R("/api/v1/pair/ticket", pair_ticket_use, ("POST",)),
        R("/api/v1/pair/pending", pair_pending, local_only=True),
        R("/api/v1/pair/decide", pair_decide, ("POST",), local_only=True),
        R("/api/v1/pair/new-ticket", pair_ticket_new, ("POST",), local_only=True),
        R("/api/v1/devices", devices, local_only=True),
        R("/api/v1/devices/{did:int}", device_revoke, ("DELETE",), local_only=True),
        R("/api/v1/bars/{period}/{symbol}", bars),
        R("/api/v1/securities/search", search),
        R("/api/v1/me/holdings", holdings),
        R("/api/v1/me/holdings", add_holding, ("POST",)),
        R("/api/v1/me/holdings/order", order_holdings, ("POST",)),
        R("/api/v1/me/holdings/{symbol}/sell", sell_holding, ("POST",)),
        R("/api/v1/me/holdings/{symbol}", update_holding, ("PATCH",)),
        R("/api/v1/me/holdings/{symbol}", remove_holding, ("DELETE",)),
        R("/api/v1/me/portfolio", set_meta, ("PUT",)),
        R("/api/v1/me/holding-log", holding_log, ("GET", "POST")),
        R("/api/v1/me/diary", diary, ("GET", "POST")),
        R("/api/v1/me/diary/{nid:int}", delete_diary, ("DELETE",)),
        R("/api/v1/me/watchlist", watchlist),
        R("/api/v1/me/watchlist", add_watch, ("POST",)),
        R("/api/v1/me/watchlist/order", order_watch, ("POST",)),
        R("/api/v1/me/watchlist/{symbol}", update_watch, ("PATCH",)),
        R("/api/v1/me/watchlist/{symbol}", remove_watch, ("DELETE",)),
        R("/api/v1/me/stock-notes", stock_notes, ("GET", "POST")),
        R("/api/v1/me/stock-notes/{nid:int}", delete_stock_note, ("DELETE",)),
        R("/api/v1/me/pools", pools),
        R("/api/v1/me/pools", create_pool, ("POST",)),
        R("/api/v1/me/pools/{pid:int}", rename_pool, ("PATCH",)),
        R("/api/v1/me/pools/{pid:int}", delete_pool, ("DELETE",)),
        R("/api/v1/me/pools/{pid:int}/members", pool_members, ("GET", "POST")),
        R("/api/v1/me/pools/{pid:int}/members/{symbol}", remove_member, ("DELETE",)),
        R("/api/v1/me/chart-settings", chart_settings, ("GET", "PUT")),
        R("/api/v1/auth/me", me),
        R("/api/v1/nav", nav),
        R("/api/v1/quotes", quotes),
        R("/api/v1/quotes/sources", quote_sources),
        R("/api/v1/quotes/health/{name:path}", quote_health, local_only=True),   # 插件来源名里有 /
        R("/api/v1/setup/quotes", quote_sources_set, ("POST",), local_only=True),
        R("/api/v1/setup/tq", tq_setup, ("POST",), local_only=True),
        R("/api/v1/stream/quotes", quote_stream),
        R("/api/v1/tdx/boot", tdx_boot),
        R("/api/v1/plugins", plugins_list),
        R("/api/v1/plugins/install", plugin_install, ("POST",), local_only=True, raw_max=MAX_PACKAGE),
        R("/api/v1/plugins/dev", dev_mode),
        R("/api/v1/plugins/dev", dev_mode, ("POST",), local_only=True),
        R("/api/v1/plugins/dev/link", dev_link, ("POST",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}", plugin_uninstall, ("DELETE",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}/rollback", plugin_rollback, ("POST",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}/enabled", plugin_enabled, ("POST",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}/grant", plugin_grant, ("POST",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}/options", plugin_options, ("GET", "PUT")),
        R("/api/v1/me/plugins/{pub}/{name}/pages/{page}", plugin_page),
        R("/api/v1/formula/docs", formula_docs),
        R("/api/v1/formula/check", formula_check, ("POST",)),
        R("/api/v1/formula/run", formula_run, ("POST",)),
        R("/api/v1/me/formulas", my_formulas),
        R("/api/v1/me/formulas", my_formula_create, ("POST",)),
        R("/api/v1/me/formulas/{fid:int}", my_formula, ("GET", "PUT", "DELETE")),
        R("/api/v1/me/formulas/{fid:int}/versions", my_formula_versions),
        R("/api/v1/me/formulas/{fid:int}/restore", my_formula_restore, ("POST",)),
        R("/api/v1/strategy/blocks", strategy_blocks),
        R("/api/v1/strategy/check", strategy_check, ("POST",)),
        R("/api/v1/strategy/adopt", strategy_adopt, ("POST",)),
        R("/api/v1/me/strategies", my_strategies),
        R("/api/v1/me/strategies", my_strategy_create, ("POST",)),
        R("/api/v1/me/strategies/{sid:int}", my_strategy, ("GET", "PUT", "DELETE")),
        R("/api/v1/me/strategies/{sid:int}/versions", my_strategy_versions),
        R("/api/v1/backtests", bt_start, ("POST",)),
        R("/api/v1/backtests", bt_list),
        R("/api/v1/backtests/{rid:int}", bt_one),
        R("/api/v1/screen", screen_index),
        R("/api/v1/screen/runs", screen_run, ("POST",)),
        R("/api/v1/screen/runs", screen_runs),
        R("/api/v1/screen/runs/{rid:int}", screen_one),
        R("/api/v1/compute/status", compute_status),
        R("/api/v1/me/work-installs", work_installs),
        R("/api/v1/works/{wid:int}/run", work_run, ("POST",)),
        R("/api/v1/columns/{place}", plugin_columns),
        R("/api/v1/cards/{place}", plugin_cards),
        R("/api/v1/facts/{pub}/{name}/{period}/{symbol}", plugin_facts),
        R("/api/v1/plugin-data/{pub}/{name}/{did}", plugin_data),
        R("/api/v1/plugins/runtime", plugin_runtime_status),
        R("/api/v1/me/notifications", notices_list),
        R("/api/v1/me/notifications/unread", notices_unread),
        R("/api/v1/me/notifications/read", notices_read, ("POST",)),
        R("/api/v1/plugin-runs/{pub}/{name}/{job}", plugin_run_start, ("POST",)),
        R("/api/v1/plugin-runs/{pub}/{name}/{job}/last", plugin_run_last),
        R("/api/v1/plugin-run/{rid}", plugin_run_get),
        R("/api/v1/me/plugins/{pub}/{name}/jobs", plugin_jobs),
        R("/api/v1/notifiers", notifiers_list),
        R("/api/v1/notifiers/{pub}/{name}/{nid}", notifier_save, ("PUT",), local_only=True),
        R("/api/v1/notifiers/{pub}/{name}/{nid}/test", notifier_test, ("POST",), local_only=True),
        R("/api/v1/market/account", market_account),
        R("/api/v1/market/settings", market_settings, ("PUT",), local_only=True),
        R("/api/v1/market/connect", market_connect, ("POST", "DELETE"), local_only=True),
        R("/api/v1/market/catalog", market_catalog),
        R("/api/v1/market/works/{wid:int}", market_work),
        R("/api/v1/market/works/{wid:int}/download", market_work_download, ("POST",), local_only=True),
        R("/api/v1/market/work-images/{iid:int}", market_work_image),
        R("/api/v1/market/plugins/{pub}/{name}", market_plugin),
        R("/api/v1/market/plugins/{pub}/{name}/install", market_plugin_install, ("POST",), local_only=True),
        R("/api/v1/market/manifest", market_manifest),
        R("/api/v1/me/plugins/{pub}/{name}/billing", plugin_billing),
        R("/api/v1/me/plugins/{pub}/{name}/buy", plugin_buy, ("POST",), local_only=True),
        R("/api/v1/me/plugins/{pub}/{name}/billing-prefs", plugin_billing_prefs, ("POST",)),
        R("/api/v1/market/works/{wid:int}/add", market_work_add, ("POST", "DELETE"), local_only=True),
        R("/api/v1/market/consent", market_consent, ("POST",), local_only=True),
        R("/api/v1/market/manifest", market_manifest, ("POST",), local_only=True),
        R("/api/v1/publish/developer", pub_developer),
        R("/api/v1/publish/local", pub_local),
        R("/api/v1/publish/items/{kind}/{lid:int}", pub_item),
        R("/api/v1/publish/items/{kind}/{lid:int}", pub_item, ("POST",), local_only=True),
        R("/api/v1/publish/works", pub_works),
        R("/api/v1/publish/works/{wid:int}", pub_work),
        R("/api/v1/publish/works/{wid:int}", pub_work, ("PUT", "DELETE"), local_only=True),
        R("/api/v1/publish/works/{wid:int}/submit", pub_submit, ("POST",), local_only=True),
        R("/api/v1/publish/works/{wid:int}/price", pub_price, ("PUT",), local_only=True),
        R("/api/v1/publish/works/{wid:int}/cancel", pub_cancel, ("POST",), local_only=True),
        R("/api/v1/publish/works/{wid:int}/offline", pub_offline, ("POST",), local_only=True),
        R("/api/v1/publish/images", pub_image_add, ("POST",), local_only=True),
        R("/api/v1/publish/images/{iid:int}", pub_image),
        R("/api/v1/publish/plugin-packages", pub_packages),
        R("/api/v1/publish/plugin-packages", pub_packages, ("POST",), local_only=True, json_max=12 << 20),
        R("/api/v1/signals/subs", sig_subs),
        R("/api/v1/signals/works/{wid:int}/sub", sig_sub),
        R("/api/v1/signals/works/{wid:int}/sub", sig_sub, ("POST",), local_only=True),
        R("/api/v1/signals/works/{wid:int}/book", sig_book),
        R("/api/v1/signals/works/{wid:int}/record", sig_record),
        R("/api/v1/signals/poll", sig_poll, ("POST",), local_only=True),
        Route("/pair", pair_page),
        Route("/plugins/{pub}/{name}/{path:path}", plugin_web_file, methods=["GET"]),
        *web.routes(S.web_dist, token_for),
    ]

    async def not_found(req: Request, exc) -> Response:
        if req.url.path.startswith("/api/"):
            return _err("not_found", "没有这个接口", 404)
        return Response("Not Found", status_code=404, media_type="text/plain")

    app = Starlette(routes=routes, exception_handlers={404: not_found})
    app.add_middleware(SecurityMiddleware, state=S)
    app.state.atlas = S
    return app
