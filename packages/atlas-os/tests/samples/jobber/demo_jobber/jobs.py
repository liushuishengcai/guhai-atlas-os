import json


def build(ctx):
    """全市场任务：产出写 ctx.out_dir（成功后换成当前产出），工作目录里记跑了几次。"""
    syms = ctx.market.symbols()
    n = ctx.work_dir / "count.txt"
    k = int(n.read_text()) + 1 if n.exists() else 1
    n.write_text(str(k))
    (ctx.out_dir / "summary.json").write_text(json.dumps({"symbols": len(syms), "run_date": ctx.run_date, "runs": k}))
    return {"symbols": len(syms), "runs": k}


def watch(ctx):
    """面向用户：给每只持仓发一条消息（同一只同一天、同一个 note 只发一次），私有存储里记次数。"""
    users = ctx.audience()
    sent = 0
    for u in users:
        for h in u.get("holdings", []):
            b = ctx.bars(h["symbol"], "1d", 5)
            mid = ctx.notify(u["user_id"], f"{h['name']} 收盘 {float(b.close[-1]):.2f}", [f"成本 {h['cost']}"], tag="提醒",
                             symbol=h["symbol"], url="/#/holdings", dedup=h["symbol"] + ctx.run_date + str(ctx.params.get("note", "")))
            sent += mid is not None
        st = ctx.storage(u["user_id"])
        st.put("runs", (st.get("runs", 0) or 0) + 1)
    return {"users": len(users), "sent": sent, "trigger": ctx.params.get("trigger", "scheduled")}
