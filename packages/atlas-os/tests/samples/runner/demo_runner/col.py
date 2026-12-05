def last(ctx):
    b = ctx.series.get("1d")
    price = round(float(b.close[-1]), 2) if b is not None and len(b.t) else None
    cost = ctx.params.get("cost")
    return {"price": price, "cost": cost, "name": ctx.meta.get("name"),
            "pnl": None if price is None or cost is None else round(price / cost - 1, 4)}
