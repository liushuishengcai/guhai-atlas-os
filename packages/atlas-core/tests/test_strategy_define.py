import numpy as np
import pytest

from atlas_core.formula import compile_formula
from atlas_core.strategy import BLOCKS, StrategyError, adopt_formula, catalog, clean, from_formula, templates, to_formula
from atlas_core.strategy.blocks import render



def bars(n=300, seed=1):
    r = np.random.default_rng(seed)
    c = 10 * np.exp(np.cumsum(r.normal(0, 0.02, n)))
    o = c * (1 + r.normal(0, 0.01, n))
    h = np.maximum(o, c) * (1 + np.abs(r.normal(0, 0.01, n)))
    l = np.minimum(o, c) * (1 - np.abs(r.normal(0, 0.01, n)))
    v = r.integers(1000, 100000, n).astype(float)
    return {"open": o, "high": h, "low": l, "close": c, "vol": v, "amount": v * c * 100,
            "date": np.arange(20250102, 20250102 + n, dtype=float)}


def full_bars(n=300):
    b = bars(n)
    b["capital"] = np.full(n, 5e6)
    b["totalcapital"] = np.full(n, 8e6)
    b["rawclose"] = b["close"]
    for sym in ("sh000300", "sh000852", "sh000905", "sh000001", "sz399006", "sh000016", "small10"):
        b[f"ref:{sym}:close"] = np.linspace(3000, 3300, n)
    return b


def test_every_block_compiles_and_runs():
    b = full_bars()
    for bid, blk in BLOCKS.items():
        pre, expr = render(bid, {}, "B1_")
        src = "".join(x + ";" for x in pre) + f"X:{expr};"
        out = compile_formula(src).run(b).outputs[-1].values
        assert out.shape == (300,), bid
        if blk.kind == "cond":
            v = out[~np.isnan(out)]
            assert set(np.unique(v)) <= {0.0, 1.0}, bid                     # 条件积木只出 0 / 1
    cats = catalog()["categories"]
    assert [c["name"] for c in cats] == ["行情", "均线与指标", "规模", "大盘择时", "自定义"]
    assert sum(len(c["blocks"]) for c in cats) == len(BLOCKS) and len(BLOCKS) >= 40


def _def(**kw):
    d = {"universe": {"scope": ["all"]}, "buy": {"op": "all", "items": [{"block": "ma_cross_up", "params": {"F": 5, "S": 20}},
                                                                         {"op": "any", "items": [{"block": "vol_ratio"}, {"block": "new_high", "not": True}]}]},
         "rank": {"block": "v_mcap_float", "order": "asc", "top": 10}, "sell": {"stop_loss": 8, "cond": {"op": "all", "items": [{"block": "below_ma"}]}},
         "position": {"mode": "equal", "n": 10}, "timing": {"op": "all", "items": [{"block": "index_above_ma", "params": {"IDX": "SH000852"}}]}}
    d.update(kw)
    return d


def test_blocks_to_formula_and_back():
    d = clean(_def())
    f = d["formula"]
    assert "买入:B1 AND (B2 OR NOT(B3));" in f and "排序:V6;" in f and "择时:B5;" in f and "卖出:B4;" in f
    prog = compile_formula(f)
    assert prog.needs >= {"capital", "rawclose", "ref:sh000852:close"}
    r = prog.run(full_bars())
    assert [o.name for o in r.outputs] == ["买入", "卖出", "排序", "择时"]
    back = from_formula(f)
    assert back["buy"] == d["buy"] and back["sell"] == d["sell"]["cond"] and back["timing"] == d["timing"]
    assert back["rank"]["block"] == "v_mcap_float"
    same = adopt_formula(d, f)                                         # 原样拿回来：还是积木模式
    assert same["mode"] == "blocks" and same["formula"] == f
    edited = adopt_formula(d, f.replace("买入:B1 AND", "买入:B1 AND C>10 AND"))
    assert edited["mode"] == "formula" and "C>10" in edited["formula"] and edited["sell"]["cond"] is True and edited["timing"] is True


def test_custom_formula_block_with_spaces_roundtrip():
    d = clean(_def(buy={"op": "all", "items": [{"block": "formula", "params": {"EXPR": 'C>MA(C,10) AND "SH000300$CLOSE">0'}}]}))
    back = from_formula(d["formula"])
    assert back["buy"]["items"][0]["params"]["EXPR"] == 'C>MA(C,10) AND "SH000300$CLOSE">0'
    assert adopt_formula(d, d["formula"])["mode"] == "blocks"


def test_nested_same_op_is_flattened():
    d = clean(_def(buy={"op": "all", "items": [{"block": "gap_up"}, {"op": "all", "items": [{"block": "up_days"}, {"block": "above_ma"}]}]}))
    assert len(d["buy"]["items"]) == 3 and adopt_formula(d, d["formula"])["mode"] == "blocks"


@pytest.mark.parametrize("bad,word", [
    ({"buy": {"op": "all", "items": []}}, "至少要有一个积木"),
    ({"buy": {"op": "all", "items": [{"block": "nope"}]}}, "不认识的积木"),
    ({"buy": {"op": "all", "items": [{"block": "v_price"}]}}, "数值积木"),
    ({"buy": {"op": "all", "items": [{"block": "ma_cross_up", "params": {"F": 0}}]}}, "要在"),
    ({"rank": {"block": "gap_up"}}, "数值积木"),
    ({"sell": {}}, "至少要有一条卖出规则"),
    ({"sell": {"stop_loss": 200}}, "止损"),
    ({"position": {"mode": "equal", "n": 0}}, "持有只数"),
    ({"universe": {"scope": ["pool:x"]}}, "股票范围"),
    ({"mode": "formula", "formula": "X:C;"}, "买入"),
    ({"mode": "formula", "formula": "买入:C>;"}, "第 1 行"),
    ({"buy": {"op": "all", "items": [{"block": "formula", "params": {"EXPR": "C>1;X:2"}}]}}, "分号"),
])
def test_invalid(bad, word):
    with pytest.raises(StrategyError) as e:
        clean(_def(**bad))
    assert word in str(e.value), str(e.value)


def test_formula_mode_and_templates():
    d = clean({"mode": "formula", "formula": "买入:CROSS(MA(C,5),MA(C,20));\n排序:-AMOUNT;", "sell": {"max_hold": 10},
               "rank": {"order": "desc", "top": 5}})
    assert d["mode"] == "formula" and d["rank"]["top"] == 5 and d["sell"]["cond"] is False and d["timing"] is False
    ts = templates()
    assert [t["name"] for t in ts] == ["小市值轮动", "均线突破", "缩量回踩", "MACD 底背离"]
    for t in ts:
        compile_formula(t["def"]["formula"]).run(full_bars())
        assert adopt_formula(t["def"], t["def"]["formula"])["mode"] == "blocks", t["name"]
    assert to_formula(ts[0]["def"]) == ts[0]["def"]["formula"]


def test_main_small10_rank_exit_and_two_stage_pool():
    # 沪深主板 + SMALL10 指数 + 跌出前 K 名卖出 + 两阶段池排序 + 多因子排序2
    f = '买入:C>0;\n池排序:RAWCLOSE*TOTALCAPITAL;\n排序:RAWCLOSE;\n排序2:AMOUNT;\n择时:"SMALL10$CLOSE">MA("SMALL10$CLOSE",20);'
    d = clean({"mode": "formula", "universe": {"scope": ["main"]}, "formula": f,
               "rank": {"pool_order": "asc", "pool_top": 30, "order": "asc", "top": 30},
               "sell": {"rank_exit": 30}, "position": {"mode": "equal", "n": 3}})
    assert d["universe"]["scope"] == ["main"]
    assert d["sell"]["rank_exit"] == 30
    assert d["rank"] == {"order": "asc", "top": 30, "pool_order": "asc", "pool_top": 30}
    prog = compile_formula(d["formula"])
    assert "ref:small10:close" in prog.needs
    prog.run(full_bars())
    # 设了 rank_exit 但没排序：报错
    with pytest.raises(StrategyError, match="排序"):
        clean({"mode": "formula", "formula": "买入:C>0;", "sell": {"rank_exit": 20}})
    # 写了 排序2 但没有 排序：报错
    with pytest.raises(StrategyError, match="排序"):
        clean({"mode": "formula", "formula": "买入:C>0;\n排序2:C;", "sell": {"max_hold": 5}})
