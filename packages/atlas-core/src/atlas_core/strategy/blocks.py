"""策略积木（需求文档 10.1、10.2）：每个积木是一段带参数的公式模板，编译成公式中间量——积木、公式选股、回测用同一个引擎，
「只看当时及以前」由引擎保证（会改写过去的函数引擎不收）。

积木：id、标题、类别、种类（cond 条件 / value 数值，数值积木用来排序）、参数表、公式模板。
模板里 {参数名} 换成参数值；{p} 换成这个积木在策略里的编号前缀（例如 B3_），让积木自己的中间量不和别的积木撞名；
pre 是积木要先算的中间量（每行一句，不带分号）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

INDEXES = [("SH000300", "沪深300"), ("SH000852", "中证1000"), ("SH000905", "中证500"), ("SH000001", "上证指数"),
           ("SZ399006", "创业板指"), ("SH000016", "上证50"), ("SMALL10", "小盘等权10%")]
CATS = ("行情", "均线与指标", "规模", "大盘择时", "自定义")


@dataclass
class Block:
    id: str
    title: str
    cat: str
    kind: str                         # cond | value
    params: list
    expr: str
    pre: list = field(default_factory=list)
    desc: str = ""


def P(name, label, default, lo, hi, step=1, kind="num"):
    return {"name": name, "label": label, "default": default, "min": lo, "max": hi, "step": step, "type": kind}


IDX = {"name": "IDX", "label": "指数", "default": "SH000300", "type": "select", "options": [{"value": v, "label": n} for v, n in INDEXES]}
EXPR = {"name": "EXPR", "label": "公式", "default": "C>MA(C,20)", "type": "formula"}
N = lambda d=20, lo=1, hi=500: P("N", "天数", d, lo, hi)
RANGE = lambda lo_d, hi_d, lo=-1e9, hi=1e9, step=0.1, unit="": [P("LO", "最低" + unit, lo_d, lo, hi, step), P("HI", "最高" + unit, hi_d, lo, hi, step)]

MACD_PRE = ["{p}DIF:=EMA(C,{S})-EMA(C,{L})", "{p}DEA:=EMA({p}DIF,{M})"]
MACD_P = [P("S", "快线", 12, 2, 100), P("L", "慢线", 26, 3, 200), P("M", "信号线", 9, 2, 100)]
KDJ_PRE = ["{p}RSV:=(C-LLV(L,{N}))/(HHV(H,{N})-LLV(L,{N}))*100", "{p}K:=SMA({p}RSV,3,1)", "{p}D:=SMA({p}K,3,1)"]
RSI_PRE = ["{p}LC:=REF(C,1)", "{p}RSI:=SMA(MAX(C-{p}LC,0),{N},1)/SMA(ABS(C-{p}LC),{N},1)*100"]
ATR_PRE = ["{p}TR:=MAX(MAX(H-L,ABS(REF(C,1)-H)),ABS(REF(C,1)-L))", "{p}ATR:=MA({p}TR,{N})"]
MCAP_T = "RAWCLOSE*TOTALCAPITAL*100/100000000"
MCAP_F = "RAWCLOSE*CAPITAL*100/100000000"

BLOCKS: dict[str, Block] = {}


def _b(*a, **k):
    b = Block(*a, **k)
    BLOCKS[b.id] = b


# ---------------------------------------------------------------- 行情
_b("pct_change", "N 日涨跌幅在区间", "行情", "cond", [N(5)] + RANGE(0, 10, -100, 1000, unit="（%）"),
   "BETWEEN((C/REF(C,{N})-1)*100,{LO},{HI})", desc="最近 N 个交易日的涨跌幅（%）在最低和最高之间")
_b("new_high", "创 N 日新高", "行情", "cond", [N(20, 2)], "C>=HHV(C,{N})", desc="收盘价是最近 N 天的最高收盘价")
_b("new_low", "创 N 日新低", "行情", "cond", [N(20, 2)], "C<=LLV(C,{N})", desc="收盘价是最近 N 天的最低收盘价")
_b("gap_up", "向上跳空", "行情", "cond", [], "L>REF(H,1)", desc="今天最低价高于昨天最高价（留下向上缺口）")
_b("gap_down", "向下跳空", "行情", "cond", [], "H<REF(L,1)", desc="今天最高价低于昨天最低价")
_b("up_days", "连涨 N 天", "行情", "cond", [N(3, 1, 30)], "EVERY(C>REF(C,1),{N})")
_b("down_days", "连跌 N 天", "行情", "cond", [N(3, 1, 30)], "EVERY(C<REF(C,1),{N})")
_b("vol_ratio", "放量（量比大于）", "行情", "cond", [N(5, 1, 60), P("X", "倍数", 1.5, 0.1, 100, 0.1)],
   "V>MA(REF(V,1),{N})*{X}", desc="今天成交量是前 N 天平均的 X 倍以上")
_b("vol_shrink", "缩量（量比小于）", "行情", "cond", [N(5, 1, 60), P("X", "倍数", 0.6, 0.01, 10, 0.05)],
   "V<MA(REF(V,1),{N})*{X}", desc="今天成交量不到前 N 天平均的 X 倍")
_b("turnover", "换手率在区间", "行情", "cond", RANGE(1, 10, 0, 100, unit="（%）"), "BETWEEN(V/CAPITAL*100,{LO},{HI})",
   desc="当天成交量 ÷ 当天流通股本")
_b("amount_min", "成交额大于", "行情", "cond", [P("X", "亿元", 1, 0, 10000, 0.1)], "AMOUNT>{X}*100000000")
# ---------------------------------------------------------------- 均线与指标
_b("ma_cross_up", "均线金叉", "均线与指标", "cond", [P("F", "短期", 5, 1, 250), P("S", "长期", 20, 2, 500)],
   "CROSS(MA(C,{F}),MA(C,{S}))", desc="短期均线上穿长期均线")
_b("ma_cross_down", "均线死叉", "均线与指标", "cond", [P("F", "短期", 5, 1, 250), P("S", "长期", 20, 2, 500)],
   "CROSS(MA(C,{S}),MA(C,{F}))", desc="短期均线下穿长期均线")
_b("above_ma", "收盘在均线上方", "均线与指标", "cond", [N(20, 1)], "C>MA(C,{N})")
_b("below_ma", "收盘在均线下方", "均线与指标", "cond", [N(20, 1)], "C<MA(C,{N})")
_b("cross_ma", "收盘上穿均线", "均线与指标", "cond", [N(20, 1)], "CROSS(C,MA(C,{N}))")
_b("ma_bull", "均线多头排列", "均线与指标", "cond", [P("A", "均线1", 5, 1, 250), P("B", "均线2", 10, 1, 250),
                                                   P("C2", "均线3", 20, 1, 250), P("D", "均线4", 60, 1, 500)],
   "MA(C,{A})>MA(C,{B}) AND MA(C,{B})>MA(C,{C2}) AND MA(C,{C2})>MA(C,{D})")
_b("ma_up", "均线向上", "均线与指标", "cond", [N(20, 1), P("K", "比几天前", 5, 1, 60)], "MA(C,{N})>REF(MA(C,{N}),{K})")
_b("macd_golden", "MACD 金叉", "均线与指标", "cond", MACD_P, "CROSS({p}DIF,{p}DEA)", pre=MACD_PRE)
_b("macd_golden_low", "MACD 零轴下金叉", "均线与指标", "cond", MACD_P, "CROSS({p}DIF,{p}DEA) AND {p}DIF<0", pre=MACD_PRE)
_b("macd_dead", "MACD 死叉", "均线与指标", "cond", MACD_P, "CROSS({p}DEA,{p}DIF)", pre=MACD_PRE)
_b("macd_bottom_div", "MACD 底背离", "均线与指标", "cond", [N(20, 5, 250)] + MACD_P,
   "C<=LLV(C,{N}) AND {p}DIF>LLV({p}DIF,{N}) AND {p}DIF<0", pre=MACD_PRE,
   desc="收盘创 N 日新低，但 DIF 没有跟着创新低（零轴下方）")
_b("kdj_golden", "KDJ 低位金叉", "均线与指标", "cond", [P("N", "周期", 9, 2, 100), P("X", "K 值低于", 30, 0, 100)],
   "CROSS({p}K,{p}D) AND {p}K<{X}", pre=KDJ_PRE)
_b("kdj_j_low", "KDJ 的 J 值低于", "均线与指标", "cond", [P("N", "周期", 9, 2, 100), P("X", "J 值", 0, -100, 100)],
   "3*{p}K-2*{p}D<{X}", pre=KDJ_PRE)
_b("rsi_range", "RSI 在区间", "均线与指标", "cond", [P("N", "周期", 6, 2, 100)] + RANGE(0, 20, 0, 100), "BETWEEN({p}RSI,{LO},{HI})",
   pre=RSI_PRE)
_b("boll_up", "突破布林上轨", "均线与指标", "cond", [N(20, 2), P("W", "倍数", 2, 0.5, 5, 0.1)], "C>MA(C,{N})+{W}*STD(C,{N})")
_b("boll_low", "触及布林下轨", "均线与指标", "cond", [N(20, 2), P("W", "倍数", 2, 0.5, 5, 0.1)], "L<=MA(C,{N})-{W}*STD(C,{N})")
_b("atr_range", "波动率在区间", "均线与指标", "cond", [N(14, 2)] + RANGE(1, 5, 0, 100, unit="（%）"),
   "BETWEEN({p}ATR/C*100,{LO},{HI})", pre=ATR_PRE, desc="平均真实波幅（ATR）÷ 收盘价，%")
# ---------------------------------------------------------------- 规模
_b("mcap_total", "总市值在区间", "规模", "cond", RANGE(0, 100000, 0, 1e6, 1, "（亿元）"), f"BETWEEN({MCAP_T},{{LO}},{{HI}})",
   desc="不复权收盘价 × 当天总股本")
_b("mcap_float", "流通市值在区间", "规模", "cond", RANGE(0, 100000, 0, 1e6, 1, "（亿元）"), f"BETWEEN({MCAP_F},{{LO}},{{HI}})")
_b("price_range", "股价在区间", "规模", "cond", RANGE(2, 100, 0, 100000, 0.01, "（元）"), "BETWEEN(RAWCLOSE,{LO},{HI})",
   desc="不复权的收盘价")
# ---------------------------------------------------------------- 大盘择时
_b("index_above_ma", "指数站上均线", "大盘择时", "cond", [IDX, N(20, 1)], '"{IDX}$CLOSE">MA("{IDX}$CLOSE",{N})')
_b("index_below_ma", "指数跌破均线", "大盘择时", "cond", [IDX, N(20, 1)], '"{IDX}$CLOSE"<MA("{IDX}$CLOSE",{N})')
_b("index_pct", "指数 N 日涨跌幅在区间", "大盘择时", "cond", [IDX, N(5)] + RANGE(-3, 100, -100, 1000, unit="（%）"),
   'BETWEEN(("{IDX}$CLOSE"/REF("{IDX}$CLOSE",{N})-1)*100,{LO},{HI})')
# ---------------------------------------------------------------- 自定义
_b("formula", "自定义条件", "自定义", "cond", [EXPR], "({EXPR})", desc="直接写一句公式条件，例如 C>MA(C,20) AND V>REF(V,1)")
# ---------------------------------------------------------------- 数值（排序）
_b("v_mcap_total", "总市值（亿元）", "规模", "value", [], MCAP_T)
_b("v_mcap_float", "流通市值（亿元）", "规模", "value", [], MCAP_F)
_b("v_mcap_gm", "双市值均值（亿元）", "规模", "value", [], f"SQRT(({MCAP_T})*({MCAP_F}))",
   desc="总市值与流通市值的几何均值")
_b("v_pct_change", "N 日涨跌幅（%）", "行情", "value", [N(20)], "(C/REF(C,{N})-1)*100")
_b("v_turnover", "换手率（%）", "行情", "value", [], "V/CAPITAL*100")
_b("v_amount", "成交额（亿元）", "行情", "value", [], "AMOUNT/100000000")
_b("v_vol_ratio", "量比", "行情", "value", [N(5, 1, 60)], "V/MA(REF(V,1),{N})")
_b("v_rsi", "RSI", "均线与指标", "value", [P("N", "周期", 6, 2, 100)], "{p}RSI", pre=RSI_PRE)
_b("v_price", "股价（元，不复权）", "规模", "value", [], "RAWCLOSE")
_b("v_formula", "自定义数值", "自定义", "value", [dict(EXPR, default="C/MA(C,20)")], "({EXPR})", desc="直接写一个公式算出的数")


class BlockError(ValueError):
    pass


def clean_params(b: Block, given: dict | None) -> dict:
    given = given if isinstance(given, dict) else {}
    out = {}
    for p in b.params:
        v = given.get(p["name"], p["default"])
        if p["type"] == "select":
            if v not in [o["value"] for o in p["options"]]:
                raise BlockError(f"「{b.title}」的{p['label']}不在可选范围里")
        elif p["type"] == "formula":
            v = str(v or "").strip()
            if not v or len(v) > 2000 or ";" in v or "{" in v or "}" in v:
                raise BlockError(f"「{b.title}」的公式要是一句表达式（不能有分号、花括号，2000 字以内）")
        else:
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise BlockError(f"「{b.title}」的{p['label']}要是数字") from None
            if not (p["min"] <= v <= p["max"]):
                raise BlockError(f"「{b.title}」的{p['label']}要在 {p['min']:g}～{p['max']:g} 之间")
            if p["step"] >= 1:
                v = int(round(v))
        out[p["name"]] = v
    return out


def fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:g}" if abs(v) < 1e15 else repr(v)
    return str(v)


def render(block_id: str, params: dict | None, prefix: str) -> tuple[list[str], str]:
    """一个积木 → (中间量各句, 表达式)。"""
    b = BLOCKS.get(block_id)
    if b is None:
        raise BlockError(f"没有这个积木：{block_id}")
    vals = clean_params(b, params)
    sub = {k: fmt(v) for k, v in vals.items()}
    sub["p"] = prefix
    return [line.format(**sub) for line in b.pre], b.expr.format(**sub)


def catalog() -> dict:
    """积木列表（编辑器用）。"""
    out = {c: [] for c in CATS}
    for b in BLOCKS.values():
        out[b.cat].append({"id": b.id, "title": b.title, "kind": b.kind, "params": b.params, "desc": b.desc})
    return {"categories": [{"name": c, "blocks": v} for c, v in out.items() if v]}
