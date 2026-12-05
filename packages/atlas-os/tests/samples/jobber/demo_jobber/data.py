import json


def product(ctx):
    d = ctx.products.get("demo-pub/jobber")
    if d is None:
        raise ValueError("全市场统计还没跑过")
    return json.loads((d / "summary.json").read_text())
