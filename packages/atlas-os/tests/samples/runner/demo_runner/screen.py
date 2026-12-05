def run(ctx):
    n = ctx.params["N"]
    days = ctx.market.trading_days()
    hits = []
    for s in ctx.market.symbols():
        d = ctx.market.raw_daily(s)
        if d is None or len(d["c"]) <= n:
            continue
        if d["c"][-1] > d["c"][-1 - n]:
            hits.append({"symbol": s, "note": f"{n} 天前 {d['c'][-1 - n]:.2f} → {d['c'][-1]:.2f}"})
    return {"day": str(days[-1]), "total": len(ctx.market.symbols()), "hits": hits}
