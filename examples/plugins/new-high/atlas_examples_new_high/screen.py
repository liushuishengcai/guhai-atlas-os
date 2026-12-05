"""新高与放量（示例插件的选股器）。

ctx.market 是全市场的不复权日线（本机 K 线库）：trading_days()、symbols()、raw_daily(代码, start) →
{d: 日期, o, h, l, c, v（股）, amt（元）}（numpy 数组，没成交的日子不给）。ctx.params 是用户填的参数（清单声明过，都是整数）。
返回 {day, total, hits: [{symbol, note}]}；本机还没有 K 线库这类「数据还没有」的情况抛 ValueError，界面显示这句话。
"""
from __future__ import annotations


def _last_day(ctx) -> tuple[list[int], int]:
    days = ctx.market.trading_days()
    if not days:
        raise ValueError("本机还没有 K 线库：先在「本机设置」里建库")
    return days, days[-1]


def new_high(ctx) -> dict:
    n = ctx.params["N"]
    days, last = _last_day(ctx)
    start = days[max(0, len(days) - n - 10)]
    symbols = ctx.market.symbols()
    hits = []
    for s in symbols:
        d = ctx.market.raw_daily(s, start)
        if d is None or len(d["c"]) < n or int(d["d"][-1]) != last:
            continue
        c = d["c"][-n:]
        if c[-1] >= c.max():
            hits.append({"symbol": s, "note": f"收盘 {c[-1]:.2f}，{n} 日最高"})
    return {"day": str(last), "total": len(symbols), "hits": hits}


def volume_surge(ctx) -> dict:
    n, x = ctx.params["N"], ctx.params["X10"] / 10
    days, last = _last_day(ctx)
    start = days[max(0, len(days) - n - 10)]
    symbols = ctx.market.symbols()
    hits = []
    for s in symbols:
        d = ctx.market.raw_daily(s, start)
        if d is None or len(d["v"]) < n + 1 or int(d["d"][-1]) != last:
            continue
        avg = float(d["v"][-n - 1:-1].mean())
        if avg > 0 and d["v"][-1] >= avg * x:
            hits.append({"symbol": s, "note": f"量是前 {n} 日平均的 {d['v'][-1] / avg:.1f} 倍"})
    return {"day": str(last), "total": len(symbols), "hits": hits}
