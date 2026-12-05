def compute(bars, ctx):
    c = [float(x) for x in bars.close]
    return {"n": len(c), "last": round(c[-1], 4), "period": ctx.period, "symbol": ctx.symbol}
