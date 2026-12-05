"""策略定义（需求文档 10.1）：五部分——股票范围、买入条件、排序取前、卖出条件、仓位与择时；积木和公式文本可以互相转换。

定义（JSON）：
{
  "mode": "blocks" | "formula",
  "universe": {"scope": ["all" | "sh" | "sz" | "cyb" | "public" | "watch" | "pool:<id>"…], "exclude_st": true,
               "exclude_new_days": 60, "exclude_bj": true},
  "buy":   条件树（积木模式）,  "rank": {"block", "params", "order": "asc"|"desc", "top": N} 或 null,
  "sell":  {"take_profit": %, "stop_loss": %, "max_hold": 天, "cond": 条件树 或 null},
  "position": {"mode": "equal", "n": N} 或 {"mode": "ratio", "ratio": %, "max_n": N},
  "timing": 条件树 或 null（大盘满足才持仓：不满足时不买、已有的照卖出规则走）,
  "formula": "…"（公式模式时的公式；积木模式由积木生成）
}
条件树：{"op": "all" | "any", "items": [条件树 | {"block": id, "params": {…}, "not": false}]}，最多嵌套 4 层、40 个积木。

编译成一段公式：买入（必有）、卖出、排序、择时四条输出。积木模式生成的公式每个积木前面有一行 {#积木 …} 记号，
这段公式原样拿回来能还原成积木；自己改过公式（记号对不上）就是「公式模式」，以公式为准。
公式模式的公式要有名为「买入」的输出（也可以写 BUY），「卖出」「排序」「择时」（SELL、RANK、TIMING）可选。
"""
from __future__ import annotations

import copy
import json
import re

from ..formula import FormulaError, compile_formula
from ..formula.parser import Bin, Name, Unary, parse
from .blocks import BLOCKS, BlockError, render

FORMAT = 1
MAX_DEPTH, MAX_BLOCKS = 4, 40
SCOPES_FIXED = ("all", "main", "sh", "sz", "cyb", "public", "watch")
OUT_NAMES = {"买入": "buy", "BUY": "buy", "卖出": "sell", "SELL": "sell",
             "排序": "rank", "RANK": "rank", "排序2": "rank2", "RANK2": "rank2",
             "排序3": "rank3", "RANK3": "rank3", "排序4": "rank4", "RANK4": "rank4",
             "池排序": "pool_rank", "POOL_RANK": "pool_rank",
             "择时": "timing", "TIMING": "timing"}
HEAD = "{#策略 积木生成：改了下面的公式就成了公式模式，以公式为准}"
MARK = re.compile(r"\{#积木 (?P<name>[A-Z]\d+) (?P<block>[a-z_0-9]+)(?P<params>(?: [A-Za-z0-9_]+=\S+)*)\}")


class StrategyError(ValueError):
    pass


def _num(v, name, lo, hi, allow_none=True, integer=False):
    if v is None or v == "":
        if allow_none:
            return None
        raise StrategyError(f"{name}要填")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise StrategyError(f"{name}要是数字") from None
    if not lo <= f <= hi:
        raise StrategyError(f"{name}要在 {lo:g}～{hi:g} 之间")
    return int(round(f)) if integer else f


def _tree(t, where: str, depth=1, count=None) -> dict:
    count = count if count is not None else [0]
    if not isinstance(t, dict) or t.get("op") not in ("all", "any") or not isinstance(t.get("items"), list):
        raise StrategyError(f"{where}的条件要是「全部满足 / 任一满足」加一组积木")
    if depth > MAX_DEPTH:
        raise StrategyError(f"{where}的条件最多嵌套 {MAX_DEPTH} 层")
    items = []
    for it in t["items"]:
        if isinstance(it, dict) and "block" in it:
            b = BLOCKS.get(it["block"])
            if b is None:
                raise StrategyError(f"{where}里有不认识的积木：{it['block']}")
            if b.kind != "cond":
                raise StrategyError(f"「{b.title}」是数值积木，只能用来排序")
            count[0] += 1
            if count[0] > MAX_BLOCKS:
                raise StrategyError(f"一个策略最多 {MAX_BLOCKS} 个积木")
            from .blocks import clean_params
            try:
                items.append({"block": b.id, "params": clean_params(b, it.get("params")), "not": bool(it.get("not"))})
            except BlockError as e:
                raise StrategyError(str(e)) from None
        else:
            sub = _tree(it, where, depth + 1, count)
            if sub["op"] == t["op"]:
                items.extend(sub["items"])               # 同类嵌套拍平（全部满足里套全部满足）
            else:
                items.append(sub)
    if not items:
        raise StrategyError(f"{where}至少要有一个积木")
    return {"op": t["op"], "items": items}


def clean(d: dict) -> dict:
    """校验并规范化一个策略定义（不认识的字段丢掉）。"""
    if not isinstance(d, dict):
        raise StrategyError("策略定义要是对象")
    mode = d.get("mode", "blocks")
    if mode not in ("blocks", "formula"):
        raise StrategyError("mode 只能是 blocks（积木）或 formula（公式）")
    u = d.get("universe") or {}
    scope = u.get("scope") or ["all"]
    if not isinstance(scope, list) or not scope or any(not (s in SCOPES_FIXED or re.fullmatch(r"pool:\d+", str(s))) for s in scope):
        raise StrategyError("股票范围不正确")
    out = {"format": FORMAT, "mode": mode,
           "universe": {"scope": list(dict.fromkeys(str(s) for s in scope)), "exclude_st": u.get("exclude_st", True) is not False,
                        "exclude_new_days": _num(u.get("exclude_new_days", 60), "次新股天数", 0, 750, integer=True) or 0,
                        "exclude_bj": u.get("exclude_bj", True) is not False}}
    s = d.get("sell") or {}
    out["sell"] = {"take_profit": _num(s.get("take_profit"), "止盈（%）", 0.1, 1000),
                   "stop_loss": _num(s.get("stop_loss"), "止损（%）", 0.1, 99),
                   "max_hold": _num(s.get("max_hold"), "最长持有天数", 1, 2500, integer=True),
                   "rank_exit": _num(s.get("rank_exit"), "跌出前几名卖出", 1, 1000, integer=True)}
    p = d.get("position") or {"mode": "equal", "n": 10}
    if p.get("mode") == "ratio":
        out["position"] = {"mode": "ratio", "ratio": _num(p.get("ratio"), "单只比例（%）", 1, 100, False),
                           "max_n": _num(p.get("max_n", 10), "最多持有只数", 1, 100, False, True)}
    elif p.get("mode", "equal") == "equal":
        out["position"] = {"mode": "equal", "n": _num(p.get("n"), "持有只数", 1, 100, False, True)}
    else:
        raise StrategyError("仓位方式只能是等权（equal）或单只比例（ratio）")
    if mode == "formula":
        f = str(d.get("formula") or "")
        roles = outputs_of(f)
        if "buy" not in roles:
            raise StrategyError("公式模式要有名为「买入」的输出（例如 买入:CROSS(MA(C,5),MA(C,20));）")
        if any(k in roles for k in ("rank2", "rank3", "rank4")) and "rank" not in roles:
            raise StrategyError("公式里写了「排序2～4」时，也要有「排序」输出")
        out["formula"] = f
        rk = d.get("rank") or {}
        if "rank" in roles or "pool_rank" in roles:
            r_out = {"order": "asc" if rk.get("order") == "asc" else "desc",
                     "top": _num(rk.get("top"), "取前几只", 1, 1000, integer=True)}
            if "pool_rank" in roles:
                r_out["pool_order"] = "asc" if rk.get("pool_order") == "asc" else "desc"
                pt = _num(rk.get("pool_top"), "池取前几只", 1, 1000, integer=True)
                r_out["pool_top"] = pt if pt is not None else (r_out["top"] or 30)
            out["rank"] = r_out
        else:
            out["rank"] = None
        out["sell"]["cond"] = "sell" in roles
        out["timing"] = "timing" in roles
        if out["sell"]["rank_exit"] is not None and out["rank"] is None:
            raise StrategyError("设了「跌出前几名卖出」要先有排序（公式里的「排序」或「池排序」）")
        if not any([out["sell"]["take_profit"], out["sell"]["stop_loss"], out["sell"]["max_hold"],
                    out["sell"]["rank_exit"], out["sell"]["cond"]]):
            raise StrategyError("至少要有一条卖出规则（止盈、止损、最长持有天数、跌出前几名卖出，或公式里的「卖出」输出）")
        return out
    out["buy"] = _tree(d.get("buy"), "买入")
    sc = s.get("cond")
    out["sell"]["cond"] = _tree(sc, "卖出") if sc else None
    rk = d.get("rank")
    if rk:
        b = BLOCKS.get(rk.get("block"))
        if b is None or b.kind != "value":
            raise StrategyError("排序要选一个数值积木（例如总市值、涨跌幅）")
        from .blocks import clean_params
        try:
            params = clean_params(b, rk.get("params"))
        except BlockError as e:
            raise StrategyError(str(e)) from None
        out["rank"] = {"block": b.id, "params": params, "order": "asc" if rk.get("order") == "asc" else "desc",
                       "top": _num(rk.get("top"), "取前几只", 1, 1000, integer=True)}
    else:
        out["rank"] = None
    out["timing"] = _tree(d["timing"], "择时") if d.get("timing") else None
    if out["sell"]["rank_exit"] is not None and out["rank"] is None:
        raise StrategyError("设了「跌出前几名卖出」要先设置排序")
    if not any([out["sell"]["take_profit"], out["sell"]["stop_loss"], out["sell"]["max_hold"],
                out["sell"]["rank_exit"], out["sell"]["cond"]]):
        raise StrategyError("至少要有一条卖出规则（止盈、止损、最长持有天数、跌出前几名卖出或卖出条件）")
    if mode == "blocks":
        out["formula"] = to_formula(out)
    return out


# ---------------------------------------------------------------- 积木 → 公式
def _fmt_params(params: dict) -> str:
    # 文字参数（指数代码、自定义公式）用 JSON 写，空格转义，记号里不留空格
    return "".join(f" {k}=" + (json.dumps(v, ensure_ascii=False).replace(" ", "\\u0020") if isinstance(v, str) else str(v))
                   for k, v in params.items())


def to_formula(d: dict) -> str:
    lines, seq = [HEAD], [0]

    def block_line(it: dict) -> str:
        seq[0] += 1
        name = f"B{seq[0]}"
        pre, expr = render(it["block"], it["params"], name + "_")
        pv = {k: v for k, v in it["params"].items()}
        lines.append(f"{{#积木 {name} {it['block']}{_fmt_params(pv).replace('}', '')}}}")
        lines.extend(x + ";" for x in pre)
        lines.append(f"{name}:={expr};")
        return ("NOT(" + name + ")") if it.get("not") else name

    def tree(t: dict) -> str:
        parts = [tree(x) if "op" in x else block_line(x) for x in t["items"]]
        joined = (" AND " if t["op"] == "all" else " OR ").join(parts)
        return "(" + joined + ")" if len(parts) > 1 else joined

    buy = tree(d["buy"])
    sell = tree(d["sell"]["cond"]) if d["sell"].get("cond") else None
    timing = tree(d["timing"]) if d.get("timing") else None
    rank = None
    if d.get("rank"):
        seq[0] += 1
        name = f"V{seq[0]}"
        pre, expr = render(d["rank"]["block"], d["rank"]["params"], name + "_")
        lines.append(f"{{#积木 {name} {d['rank']['block']}{_fmt_params(d['rank']['params']).replace('}', '')}}}")
        lines.extend(x + ";" for x in pre)
        lines.append(f"{name}:={expr};")
        rank = name
    lines.append(f"买入:{_strip(buy)};")
    if sell:
        lines.append(f"卖出:{_strip(sell)};")
    if rank:
        lines.append(f"排序:{rank};")
    if timing:
        lines.append(f"择时:{_strip(timing)};")
    return "\n".join(lines)


def _strip(e: str) -> str:
    return e[1:-1] if e.startswith("(") and e.endswith(")") and _balanced(e[1:-1]) else e


def _balanced(s: str) -> bool:
    d = 0
    for ch in s:
        d += ch == "("
        d -= ch == ")"
        if d < 0:
            return False
    return d == 0


# ---------------------------------------------------------------- 公式 → 积木
def outputs_of(src: str) -> set:
    """公式里有哪几条策略输出（买入、卖出、排序、择时）；公式有错抛 StrategyError（带行列）。"""
    try:
        prog = compile_formula(src)
    except FormulaError as e:
        raise StrategyError(("第 %d 行第 %d 列：" % (e.line, e.col) if e.line else "") + e.message) from None
    return {OUT_NAMES[st.key] for st in prog.stmts if st.kind == "output" and st.key in OUT_NAMES}


def from_formula(src: str) -> dict | None:
    """积木生成的公式 → 积木（买入、卖出、排序、择时）；对不上（自己改过）返回 None。"""
    if not src.startswith(HEAD):
        return None
    marks = {}
    for m in MARK.finditer(src):
        params = {}
        for kv in m.group("params").split():
            k, v = kv.split("=", 1)
            try:
                params[k] = json.loads(v)
            except ValueError:
                return None
        marks[m.group("name")] = {"block": m.group("block"), "params": params}
    try:
        stmts = parse(src)
    except FormulaError:
        return None
    # 逐句核对：积木那几行必须和记号重新生成的一模一样
    outs = {}
    for st in stmts:
        if st.kind == "output":
            if st.key not in OUT_NAMES:
                return None
            outs[OUT_NAMES[st.key]] = st.expr
    if "buy" not in outs:
        return None

    def tree(node):
        if isinstance(node, Name) and node.name in marks:
            return {"block": marks[node.name]["block"], "params": marks[node.name]["params"], "not": False}
        if isinstance(node, Unary) and node.op == "NOT" and isinstance(node.x, Name) and node.x.name in marks:
            return {"block": marks[node.x.name]["block"], "params": marks[node.x.name]["params"], "not": True}
        if hasattr(node, "name") and getattr(node, "name", "") == "NOT" and getattr(node, "args", None):
            x = node.args[0]
            if len(node.args) == 1 and isinstance(x, Name) and x.name in marks:
                return {"block": marks[x.name]["block"], "params": marks[x.name]["params"], "not": True}
        if isinstance(node, Bin) and node.op in ("AND", "OR"):
            op = "all" if node.op == "AND" else "any"
            items = []
            for side in (node.a, node.b):
                t = tree(side)
                if t is None:
                    return None
                if "op" in t and t["op"] == op and not t.get("_paren"):
                    items.extend(t["items"])
                else:
                    items.append(t)
            return {"op": op, "items": items}
        return None

    def as_tree(node):
        t = tree(node)
        if t is None:
            return None
        return t if "op" in t else {"op": "all", "items": [t]}

    res = {"buy": as_tree(outs["buy"])}
    if res["buy"] is None:
        return None
    for k in ("sell", "timing"):
        if k in outs:
            res[k] = as_tree(outs[k])
            if res[k] is None:
                return None
    if "rank" in outs:
        n = outs["rank"]
        if not (isinstance(n, Name) and n.name in marks):
            return None
        res["rank"] = marks[n.name]
    return res


def adopt_formula(d: dict, formula: str) -> dict:
    """用户在公式视图里改了公式：还原得了积木就留在积木模式（积木以公式为准更新），还原不了就转成公式模式。"""
    back = from_formula(formula)
    nd = copy.deepcopy(d)
    if back is not None:
        nd.update(mode="blocks", buy=back["buy"], timing=back.get("timing"))
        nd["sell"] = {**nd.get("sell", {}), "cond": back.get("sell")}
        if back.get("rank"):
            nd["rank"] = {**(nd.get("rank") or {"order": "desc", "top": 10}), **back["rank"]}
        else:
            nd["rank"] = None
        c = clean(nd)
        if c["formula"] == formula:
            return c
    nd.update(mode="formula", formula=formula)
    return clean(nd)


# ---------------------------------------------------------------- 模板（10.1：小市值轮动、均线突破、缩量回踩、MACD 底背离）
def _b(block, **params):
    return {"block": block, "params": params}


TEMPLATES = [
    {"name": "小市值轮动", "desc": "流通市值最小的 10 只（排除 ST、上市不满 120 天的次新、北交所、成交额不到 500 万的），持有 5 天换一批。",
     "def": {"universe": {"scope": ["all"], "exclude_st": True, "exclude_new_days": 120, "exclude_bj": True},
             "buy": {"op": "all", "items": [_b("amount_min", X=0.05), _b("price_range", LO=1, HI=100000)]},
             "rank": {"block": "v_mcap_float", "params": {}, "order": "asc", "top": 10},
             "sell": {"max_hold": 5}, "position": {"mode": "equal", "n": 10}, "timing": None}},
    {"name": "均线突破", "desc": "收盘上穿 20 日线、20 日线向上、放量；跌破 20 日线或止损 8% 卖出。",
     "def": {"universe": {"scope": ["all"]},
             "buy": {"op": "all", "items": [_b("cross_ma", N=20), _b("ma_up", N=20, K=5), _b("vol_ratio", N=5, X=1.5)]},
             "rank": {"block": "v_amount", "params": {}, "order": "desc", "top": 20},
             "sell": {"stop_loss": 8, "max_hold": 60, "cond": {"op": "all", "items": [_b("below_ma", N=20)]}},
             "position": {"mode": "equal", "n": 10}, "timing": None}},
    {"name": "缩量回踩", "desc": "均线多头时缩量回到 10 日线附近；涨 15% 止盈、跌 6% 止损，最多拿 20 天。",
     "def": {"universe": {"scope": ["all"]},
             "buy": {"op": "all", "items": [_b("ma_bull", A=5, B=10, C2=20, D=60), _b("vol_shrink", N=5, X=0.6),
                                            _b("formula", EXPR="L<=MA(C,10)*1.01 AND C>MA(C,10)")]},
             "rank": {"block": "v_pct_change", "params": {"N": 20}, "order": "desc", "top": 10},
             "sell": {"take_profit": 15, "stop_loss": 6, "max_hold": 20}, "position": {"mode": "equal", "n": 10}, "timing": None}},
    {"name": "MACD 底背离", "desc": "收盘创 20 日新低但 DIF 没创新低，次日起持有；MACD 死叉或持有 30 天卖出，止损 8%。",
     "def": {"universe": {"scope": ["all"]},
             "buy": {"op": "all", "items": [_b("macd_bottom_div", N=20, S=12, L=26, M=9), _b("amount_min", X=1)]},
             "rank": None, "sell": {"stop_loss": 8, "max_hold": 30, "cond": {"op": "any", "items": [_b("macd_dead", S=12, L=26, M=9)]}},
             "position": {"mode": "equal", "n": 10}, "timing": None}},
]


def templates() -> list[dict]:
    return [{"name": t["name"], "desc": t["desc"], "def": clean(t["def"])} for t in TEMPLATES]
