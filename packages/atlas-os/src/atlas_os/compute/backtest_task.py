"""来源：平台 atlas_platform/compute/backtest_task.py（提交 c8adc66）；改了一处：开源版没有 14:30 定格价格库，
成交价一律用收盘价（报告里注明）。O3 时收回 atlas-core，两边共用一份。

计算进程里跑回测（需求文档 10.5：回测在计算进程池的回测队列里运行，按用户限并发）。

全市场全历史一次约 20～30 秒（信号十几秒，主回测、逐年分段、3 次随机对照十秒左右）；旧系统保护开关亮起时回测队列暂停。
成交价：每天 14:30 的价格（14:30 定格日线库 var/panel/m30/bar1430.sqlite3，2026-11-29 起；没有的日子用收盘价代替，报告注明）。
"""
from __future__ import annotations

from atlas_core.backtest.strategy import run_strategy
from atlas_core.formula import FormulaError


def px_matrix(panel):
    """开源版没有 14:30 定格价格库：返回 None，回测按收盘价成交（报告注明）。"""
    return None


def run(ctx, definition: dict, symbols: list | None = None, start: int | None = None, end: int | None = None,
        cash: float = 1_000_000.0, fees: dict | None = None, phases: dict | None = None, industry: dict | None = None) -> dict:
    p = ctx.panel()
    if not (p.dir / "adj_factor.npy").exists():         # 开源版加的：没有 gbbq 时建库不做复权，回测要用后复权价算信号
        return {"ok": False, "error": "K 线库里没有除权除息数据（通达信的 T0002/hq_cache/gbbq），不能回测。"
                                      "请在通达信里下载盘后数据，再到「本机设置」重新建库"}
    try:
        out = run_strategy(p, definition, set(symbols) if symbols is not None else None, start=start, end=end, cash=cash, fees=fees,
                           phases=phases, industry=industry, px=px_matrix(p))
    except FormulaError as e:
        return {"ok": False, "error": ("第 %d 行第 %d 列：" % (e.line, e.col) if e.line else "") + e.message}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    syms = p.symbols
    out["panel_version"] = p.version
    out.setdefault("symbols_total", len(symbols) if symbols is not None else len(syms))
    return {"ok": True, "result": out}
