"""测试用数据源：从 ctx.settings["dir"]/data.json 读，令牌要是 letmein。"""
import json
from pathlib import Path


def fetch(ctx):
    if ctx.settings.get("token") != "letmein":
        raise PermissionError("Token 不对")
    d = Path(ctx.settings["dir"])
    data = json.loads((d / "data.json").read_text(encoding="utf-8"))
    what = ctx.params["what"]
    with open(d / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(ctx.params, ensure_ascii=False) + "\n")
    if what == "universe":
        return sorted(data["daily"])
    if what == "daily":
        start = ctx.params["start"]
        out = {}
        for s in ctx.params["symbols"]:
            b = data["daily"].get(s)
            if b is None:
                continue
            keep = [i for i, x in enumerate(b["date"]) if x >= start]
            out[s] = {k: [v[i] for i in keep] for k, v in b.items()}
        return out
    if what == "minute":
        return data["minute"][ctx.params["symbol"]]
    if what == "quotes":
        return {s: data["quotes"][s] for s in ctx.params["symbols"] if s in data["quotes"]}
    if what == "securities":
        return data["securities"]
    raise ValueError(what)
