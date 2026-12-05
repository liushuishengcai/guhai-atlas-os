"""命令行：atlas-os run | build | info | desktop | uninstall。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, config as config_mod


def _web_dist() -> Path | None:
    env = os.environ.get("ATLAS_OS_WEB_DIST")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    # 免安装包：<根>/web（python/ 的上一级）；开发时用仓库的 web/dist
    for p in (Path(sys.prefix).parent / "web", *(q / "web" / "dist" for q in here.parents[:5])):
        if (p / "modern" / "index.html").exists():
            return p
    return None


def cmd_run(a) -> int:
    import uvicorn

    from .gateway import State, create_app

    cfg = config_mod.load()
    if not cfg.data.tdx_root:
        cfg.data.tdx_root = config_mod.guess_tdx_root()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    # --port、--no-lan 只管这一次运行，不写进配置文件（界面里保存别的设置时不会把它们带进去）
    state = State(cfg, web_dist=_web_dist(), port=a.port or None, no_lan=a.no_lan)
    host = "0.0.0.0" if state.lan_now else "127.0.0.1"
    print(f"股海星图开源版 v{__version__}：本机打开 http://127.0.0.1:{state.port}/"
          + ("（局域网访问已打开，新设备要在本机确认配对）" if state.lan_now else ""))
    print(f"数据目录：{cfg.home}")
    state.start_background()
    try:
        uvicorn.run(create_app(state), host=host, port=state.port, log_level="warning", access_log=False,
                    proxy_headers=False, server_header=False)
    finally:
        state.stop_background()
    return 0


def cmd_build(a) -> int:
    """建库。--progress-json：每行一个 JSON（{"step"} 进度、最后 {"done"} 或 {"error"}），本地服务拉起的建库子进程用。
    设置里选了插件数据源（[data] source = plugin:...）时，先从数据源把日线增量同步到本机缓存，再按缓存建库；
    --if-newer：同步完数据源没有比 K 线库新的交易日就不建（自动更新用）。"""
    from .db import Database
    from .portfolio import Portfolio

    cfg = config_mod.load()
    out = (lambda o: print(json.dumps(o, ensure_ascii=False, default=str), flush=True)) if a.progress_json else None
    say = (lambda k, msg: out({"step": msg})) if out else (lambda k, msg: print("…", msg))
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    cfg.ensure_dirs()
    start = a.start or cfg.data.panel_start
    try:
        if cfg.plugin_source and not a.tdx:
            res = _build_plugin_source(cfg, start, say, a.if_newer)
            if res is None:
                if out:
                    out({"done": True, "skipped": True, "result": {"note": "数据源还没有新的交易日"}})
                else:
                    print("数据源还没有新的交易日，没有建库")
                return 0
            n, steps = res
        else:
            from .build import build_panel
            from .tdx import TdxLocal
            root = a.tdx or cfg.data.tdx_root or config_mod.guess_tdx_root()
            if not root:
                if out:
                    out({"error": "没找到通达信目录"})
                else:
                    print("没找到通达信目录，用 --tdx 指定", file=sys.stderr)
                return 2
            tdx = TdxLocal(root)
            say("securities", "证券名称和行业")
            n = Portfolio(Database(cfg.db_path)).replace_securities(tdx.securities())
            steps = build_panel(tdx.root, cfg.panel_dir, start, progress=say)
    except Exception as e:  # noqa: BLE001 —— 失败原因原样告诉用户
        if out:
            out({"error": getattr(e, "message", None) or str(e)})
            return 1
        raise
    if out:
        out({"done": True, "securities": n, "result": steps})
    else:
        print(f"证券 {n} 只")
        print(json.dumps({k: v for k, v in steps.items() if k in ("source", "sync", "panel", "events", "index", "boards",
                                                                   "calendar", "published", "seconds")},
                         ensure_ascii=False, indent=1, default=str))
    return 0


def _build_plugin_source(cfg, start: int, say, if_newer: bool):
    """插件数据源建库：插件代码在这个进程起的插件子进程里跑（审计钩子照常），这个进程只写缓存和面板库。
    返回 (证券数, 建库结果)；if_newer 且没有新交易日时返回 None。"""
    from atlas_core.bars.store import DailyPanel
    from atlas_core.bars.vipdoc import is_a_share
    from atlas_core.errors import DataError, NotFound

    from .build import build_from
    from .db import Database
    from .plugins import PluginManager
    from .plugins.runtime import PluginRuntime
    from .portfolio import Portfolio
    from .sources.plugin import CacheReader, DailyCache, Datasources, sync_daily, to_securities
    from .tdx import is_fund
    from .vault import Vault

    name = cfg.plugin_source
    db = Database(cfg.db_path)
    pm = PluginManager(db, cfg.home)
    rt = PluginRuntime(pm, cfg.panel_dir, cfg.home, lambda: cfg.vipdoc, workers=1, source_dir=lambda: cfg.source_dir)
    try:
        ds = Datasources(pm, rt, Vault(cfg.home / "secrets.bin"), db)
        if name not in ds.specs():
            raise DataError("not_loaded", "设置里选的数据源插件没有加载（停用了、卸载了，或者开发者模式关了）", name)
        serves = ds.specs()[name][1].get("serves") or []
        if "daily" not in serves:
            raise DataError("not_served", "这个数据源不提供日线，不能用来建库", name)
        cache = DailyCache(cfg.source_dir)
        say("sync", "从数据源同步日线")
        sync = sync_daily(ds, name, cache, start, say)
        if if_newer:
            try:
                last = int(DailyPanel(cfg.panel_dir).dates[-1])
            except (NotFound, OSError, ValueError, IndexError):
                last = 0
            if (cache.last_day("sh000001") or 0) <= last:
                return None
        say("securities", "证券名称和行业")
        if "securities" in serves:
            rows = to_securities(ds.call(name, "securities", {}, priority="scheduled"))
        else:                                    # 数据源不给证券表：按代码列表建（没有名称、行业）
            rows = [{"symbol": s, "code": s[2:], "name": "", "industry": "",
                     "kind": "stock" if is_a_share(s) else "fund" if is_fund(s) else "index"}
                    for s in cache.universe() if is_a_share(s) or is_fund(s) or s.startswith(("sh000", "sz399", "bj899"))]
        n = Portfolio(db).replace_securities(rows)
        steps = build_from(CacheReader(cache), cfg.panel_dir, start, progress=say, source=name)
        steps["sync"] = sync
        return n, steps
    finally:
        rt.close()


def cmd_info(a) -> int:
    cfg = config_mod.load()
    print(json.dumps({"version": __version__, "home": str(cfg.home), "port": cfg.server.port, "lan": cfg.server.lan,
                      "tdx_root": cfg.data.tdx_root or config_mod.guess_tdx_root(), "web_dist": str(_web_dist() or "")},
                     ensure_ascii=False, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="atlas-os", description="股海星图开源版")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="启动本地服务")
    r.add_argument("--port", type=int, default=0)
    r.add_argument("--no-lan", action="store_true", help="这次只允许本机访问")
    r.set_defaults(fn=cmd_run)
    b = sub.add_parser("build", help="建 K 线库（通达信本地目录，或设置里选的插件数据源）")
    b.add_argument("--tdx", default="")
    b.add_argument("--start", type=int, default=0, help="面板库从哪天开始（默认按配置）")
    b.add_argument("--progress-json", action="store_true", help=argparse.SUPPRESS)
    b.add_argument("--if-newer", action="store_true", help="插件数据源：没有新交易日就不建（自动更新用）")
    b.set_defaults(fn=cmd_build)
    i = sub.add_parser("info", help="显示配置")
    i.set_defaults(fn=cmd_info)
    d = sub.add_parser("desktop", help="桌面模式：后台服务 + 托盘图标（免安装包的「股海星图.exe」用它）")
    d.add_argument("--port", type=int, default=0)
    d.add_argument("--no-lan", action="store_true", help="这次只允许本机访问")
    d.add_argument("--background", action="store_true", help="不打开浏览器（开机自启用）")
    d.add_argument("--no-tray", action="store_true", help=argparse.SUPPRESS)
    d.set_defaults(fn=lambda a: __import__("atlas_os.desktop", fromlist=["x"]).cmd_desktop(a))
    u = sub.add_parser("uninstall", help="卸载免安装包（问是否保留数据）")
    u.set_defaults(fn=lambda a: __import__("atlas_os.desktop", fromlist=["x"]).cmd_uninstall(a))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
