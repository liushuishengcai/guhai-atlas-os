import numpy as np
import pytest

from atlas_core.formula import FUNCS, FormulaError, compile_formula, functions_doc
from atlas_core.indicators import standard as S

RNG = np.random.default_rng(7)


def bars(n=300, seed=1, start=20250102):
    r = np.random.default_rng(seed)
    c = 10 * np.exp(np.cumsum(r.normal(0, 0.02, n)))
    o = c * (1 + r.normal(0, 0.01, n))
    h = np.maximum(o, c) * (1 + np.abs(r.normal(0, 0.01, n)))
    l = np.minimum(o, c) * (1 - np.abs(r.normal(0, 0.01, n)))
    v = r.integers(1000, 100000, n).astype(float)
    days = np.arange(np.datetime64("2025-01-02"), np.datetime64("2025-01-02") + n * 2)
    days = days[np.is_busday(days)][:n]
    date = np.array([int(str(d).replace("-", "")) for d in days], dtype=float)
    return {"open": o, "high": h, "low": l, "close": c, "vol": v, "amount": v * c * 100, "date": date}


def run1(src, b=None, **kw):
    return compile_formula(src, kw.pop("params", None)).run(b or bars(), **kw)


def out(src, b=None, i=-1, **kw):
    return run1(src, b, **kw).outputs[i].values


def same(a, b):
    return np.array_equal(np.asarray(a), np.asarray(b), equal_nan=True)


# ------------------------------------------------------------------ 语法
def test_parse_comments_chinese_attrs_and_colors():
    src = """{多行
    注释} // 行尾注释
    短:=MA(CLOSE,5); 长线:MA(C,10),COLOR75A822,LINETHICK2;
    差:短-长线,COLORSTICK;
    DRAWTEXT(CROSS(短,长线),L*0.98,'金叉'),COLORRED"""
    r = run1(src)
    assert [o.name for o in r.outputs] == ["长线", "差"]
    assert r.outputs[0].style == {"type": "line", "color": "#22a875", "width": 2, "dash": False, "hidden": False}  # 蓝绿红
    assert r.outputs[1].style["type"] == "colorstick"
    d = r.drawings[0]
    assert d.kind == "text" and d.args[1] == "金叉" and d.style["color"] == "#ff0000" and d.cond.dtype == bool
    assert same(r.outputs[0].values, S.ma(bars()["close"], 10))


def test_assign_allows_and_ignores_style_attrs():
    """通达信常见把输出线改成 := 隐藏但保留后面的颜色/线型属性，允许且不画出。"""
    src = """SHORT:=12;
LONG:=26;
MID:=9;
DIF:=EMA(CLOSE,SHORT)-EMA(CLOSE,LONG);
DEA:=EMA(DIF,MID);
MACD:=(DIF-DEA)*2,COLORSTICK;
STICKLINE(DIF>DEA,0,VOL,0.1,0),COLORRED;
STICKLINE(DIF<DEA,0,VOL,0.1,0),COLORYELLOW;
N:=9;
M1:=3;
M2:=3;
RSV:=(CLOSE-LLV(LOW,N))/(HHV(HIGH,N)-LLV(LOW,N))*100;
K:=SMA(RSV,M1,1);
D:=SMA(K,M2,1);
J:=3*K-2*D;
STICKLINE(J>D,VOL/2,VOL,0.1,0),COLORRED;
STICKLINE(J<D,VOL/2,VOL,0.1,0),COLORYELLOW;
BC:=(IF(C>(H+L+C)/3,(H*0.618+L*0.382)*0.382,(H*0.382+L*0.618)*0.382)+(O*0.382+C*0.618)*0.618);
市价:=AMOUNT/(VOL*100);
DEM3:=EMA(DMA(BC,(VOL/(SUM(AMOUNT,3)/(市价*100)))),1),COLORWHITE;
DEM7:=EMA(DMA(BC,(VOL/(SUM(AMOUNT,7)/(市价*100)))),1),COLORYELLOW;
DEM13:=EMA(DMA(BC,(VOL/(SUM(AMOUNT,13)/(市价*100)))),1),COLOR6600FF;
CB:=EMA(DMA(BC,(VOL/(SUM(AMOUNT,38)/(市价*100)))),1),COLOR00BB00,LINETHICK2;
GLC:=((BC/DEM3-1)*100+(BC/DEM7-1)*100+(BC/DEM13-1)*100+(BC/CB-1)*100)/4,COLORRED;
GL3:=((DEM3/DEM7-1)*100+(DEM3/DEM13-1)*100+(DEM3/REF(DEM3,1)-1)*100)/3;
GL7:=((DEM7/DEM13-1)*100+(DEM7/REF(DEM7,1)-1)*100)/2;
GL13:=(DEM13/REF(DEM13,1)-1)*100;
GL21:=((DEM3/CB-1)*100+(DEM7/CB-1)*100+(DEM13/CB-1)*100+(CB/REF(CB,1)-1)*100)/4;
乖:=(GL3+GL7+GL13);
合:=(GLC+GL3+GL7+GL13+GL21)/5;
离:=((EMA(合,12)+EMA(合,14))/2+EMA(合,13))/2,COLORGREEN;"""
    r = run1(src)
    assert r.outputs == []
    assert len(r.drawings) == 4
    assert [d.kind for d in r.drawings] == ["stick"] * 4
    assert [d.style["color"] for d in r.drawings] == ["#ff0000", "#ffff00", "#ff0000", "#ffff00"]


@pytest.mark.parametrize("src,line,col,word", [
    ("A:=MA(C,5)\nB:A+;", 2, 1, "分号"),                 # 指向缺分号之后的那个词
    ("X:MA(C,5);\nY:FOO(C);", 2, 3, "不认识的函数"),
    ("X:MA(C);", 1, 3, "要 2 个参数"),
    ("X:MA(C,C);", 1, 8, "常数"),
    ("X:ZIG(C,5);", 1, 3, "未来函数"),
    ("X:C+BAD;", 1, 5, "不认识的名称"),
    ("X:REFX(C,1);", 1, 3, "未来函数"),
    ("X:C,COLORPINK;", 1, 5, "属性"),
    ("A:=C,COLORPINK;", 1, 6, "属性"),
    ("X:\"600000$CLOSE\";", 1, 3, "常用指数"),
    ("X:DRAWTEXT(C>O,L,'a')+1;", 1, 3, "单独成一句"),
    ("{没有结束", 1, 1, "注释"),
    ("A:=1;", 0, 0, "至少要有一条输出"),
])
def test_errors_have_positions(src, line, col, word):
    with pytest.raises(FormulaError) as e:
        run1(src)
    assert word in e.value.message and (e.value.line, e.value.col) == (line, col), e.value


def test_params_and_constant_names():
    p = [{"name": "N", "min": 1, "max": 100, "default": 5}]
    assert same(out("M:=N*2; X:MA(C,M);", params=p), S.ma(bars()["close"], 10))
    assert same(out("X:MA(C,N);", params=p, ), S.ma(bars()["close"], 5))
    r = compile_formula("X:MA(C,N);", p).run(bars(), {"n": 20})
    assert same(r.outputs[0].values, S.ma(bars()["close"], 20))
    with pytest.raises(FormulaError):
        compile_formula("X:MA(C,N);", p).run(bars(), {"N": 500})
    with pytest.raises(FormulaError):
        compile_formula("X:C;", [{"name": "C", "min": 0, "max": 1, "default": 0}])


# ------------------------------------------------------------------ 和平台常规指标逐位一致
def test_matches_platform_indicators_bitwise():
    b = bars(500)
    c, h, l = b["close"], b["high"], b["low"]
    assert same(out("X:EMA(C,12);", b), S.ema(c, 12))
    assert same(out("X:SMA(C,3,1);", b), S.sma(c, 3, 1))
    macd = S.macd(c)
    r = run1("DIF:EMA(C,12)-EMA(C,26); DEA:EMA(DIF,9); MACD:2*(DIF-DEA);", b)
    assert same(r.outputs[0].values, macd["dif"]) and same(r.outputs[2].values, macd["macd"])
    boll = S.boll(c)
    up = out("MID:=MA(C,20); UP:MID+2*STD(C,20);", b)
    assert np.allclose(up, boll["upper"], equal_nan=True, rtol=0, atol=1e-9)
    kdj = S.kdj(h, l, c)
    k = out("RSV:=(C-LLV(L,9))/(HHV(H,9)-LLV(L,9))*100; K:SMA(RSV,3,1);", b)
    assert np.allclose(k[20:], kdj["k"][20:], rtol=0, atol=1e-9)


# ------------------------------------------------------------------ 逐函数口径
def test_reference_functions():
    x = {"open": np.array([1, 2, 3, 4, 5, 4, 3, 2, 6, 1.0]), "close": np.array([1, 3, 2, 5, 4, 4, 6, 1, 2, 7.0])}
    x.update(high=x["close"] + 1, low=x["close"] - 1, vol=np.ones(10), amount=np.ones(10))
    nan = np.nan
    assert same(out("X:REF(C,2);", x), [nan, nan, 1, 3, 2, 5, 4, 4, 6, 1])
    assert same(out("X:HHV(C,3);", x), [nan, nan, 3, 5, 5, 5, 6, 6, 6, 7])
    assert same(out("X:LLV(C,0);", x), [1, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    assert same(out("X:HHVBARS(C,4);", x), [nan, nan, nan, 0, 1, 2, 0, 1, 2, 0])
    assert same(out("X:SUM(C,0);", x), np.cumsum(x["close"]))
    assert same(out("X:COUNT(C>O,3);", x), [nan, nan, 1, 2, 1, 1, 1, 1, 1, 1])
    assert same(out("X:BARSLAST(C>O);", x), [nan, 0, 1, 0, 1, 2, 0, 1, 2, 0])
    assert same(out("X:BARSSINCE(C>O);", x), [nan, 0, 1, 2, 3, 4, 5, 6, 7, 8])
    assert same(out("X:BARSCOUNT(C);", x), np.arange(1, 11))
    assert same(out("X:CROSS(C,O);", x), [0, 1, 0, 1, 0, 0, 1, 0, 0, 1])
    assert same(out("X:VALUEWHEN(C>O,C);", x), [nan, 3, 3, 5, 5, 5, 6, 6, 6, 7])
    assert same(out("X:FILTER(C>=O,2);", x), [1, 0, 0, 1, 0, 0, 1, 0, 0, 1])
    assert same(out("X:EVERY(C>=O,2);", x), [nan, 1, 0, 0, 0, 0, 1, 0, 0, 0])
    assert same(out("X:EXIST(C>O,2);", x), [nan, 1, 1, 1, 1, 0, 1, 1, 0, 1])
    assert same(out("X:REF(C,BARSLAST(C>O));", x), [nan, 3, 3, 5, 5, 5, 6, 6, 6, 7])
    assert same(out("X:IF(C>O,C,-O);", x), [-1, 3, -3, 5, -5, -4, 6, -2, -6, 7])
    assert same(out("X:LAST(C>=O,3,1);", x), [nan, nan, nan, 0, 0, 0, 0, 0, 0, 0])
    assert same(out("X:LAST(C>=O,1,0);", x), [nan, 1, 0, 0, 0, 0, 1, 0, 0, 0])     # 前 1 根到当根（共 2 根）


def test_variable_count_matches_loop():
    b = bars(200)
    got = out("N:=BARSLAST(C>REF(C,1)*1.02)+1; X:COUNT(C>O,N);", b)
    c, o = b["close"], b["open"]
    up = np.r_[False, c[1:] > c[:-1] * 1.02]
    for t in range(200):
        last = [k for k in range(t + 1) if up[k]]
        if not last:
            assert np.isnan(got[t])
            continue
        n = t - last[-1] + 1
        assert got[t] == sum(c[t - n + 1:t + 1] > o[t - n + 1:t + 1])


def test_statistics_against_numpy():
    b = bars(120)
    c = b["close"]
    sd, ad, sl = out("X:STD(C,10);", b), out("X:AVEDEV(C,10);", b), out("X:SLOPE(C,10);", b)
    fc = out("X:FORCAST(C,10);", b)
    for t in range(9, 120):
        w = c[t - 9:t + 1]
        assert abs(sd[t] - np.std(w, ddof=1)) < 1e-9
        assert abs(ad[t] - np.mean(np.abs(w - w.mean()))) < 1e-9
        k, a0 = np.polyfit(np.arange(10), w, 1)
        assert abs(sl[t] - k) < 1e-9 and abs(fc[t] - (a0 + 9 * k)) < 1e-9
    assert np.isnan(sd[:9]).all()


def test_math_division_and_dates():
    b = bars(10)
    assert np.isnan(out("X:C/0;", b)).all()                                     # 除数为 0 无效
    assert out("X:1E3+2.5e-1+C*0;", b)[0] == 1000.25                             # 科学计数法
    assert same(out("X:MOD(-7,3)+C*0;", b), np.full(10, -1.0))
    assert same(out("X:ROUND(2.5)+ROUND(-2.5)+INTPART(-1.7)+C*0;", b), np.full(10, 3 - 3 - 1.0))
    assert out("X:DATE;", b)[0] == 1250102 and out("X:YEAR*10000+MONTH*100+DAY;", b)[0] == 20250102
    assert out("X:WEEKDAY;", b)[0] == 4                                         # 2025-01-02 周四
    assert same(out("X:C>O AND NOT(C<O) OR 0;", b), (b["close"] > b["open"]).astype(float))


def test_index_variables_and_cross_ref():
    b = bars(30)
    b["ref:sh000001:close"] = np.linspace(3000, 3100, 30)
    b["ref:sh000300:vol"] = np.linspace(1, 30, 30)
    assert same(out('X:"999999$CLOSE";', b), b["ref:sh000001:close"])
    assert same(out("X:INDEXC/REF(INDEXC,1);", b)[1:], b["ref:sh000001:close"][1:] / b["ref:sh000001:close"][:-1])
    assert same(out('X:"sh000300$v";', b), b["ref:sh000300:vol"])
    p = compile_formula('A:"SH000300$CLOSE"+INDEXC; B:VOL/CAPITAL*100; M:RAWCLOSE*TOTALCAPITAL;')
    assert p.needs == {"ref:sh000300:close", "ref:sh000001:close", "capital", "rawclose", "totalcapital"}
    assert compile_formula("X:MA(C,5);").needs == set()
    with pytest.raises(FormulaError) as e:
        out("X:INDEXC;", bars(30))
    assert "没有" in e.value.message
    with pytest.raises(FormulaError) as e:
        compile_formula('X:"SH600519$CLOSE";')
    assert "常用指数" in e.value.message
    b["capital"] = np.full(30, 1e6)
    assert same(out("X:VOL/CAPITAL*100;", b), b["vol"] / 1e6 * 100)


# ------------------------------------------------------------------ 全市场和单只逐位一致、逐根截断对比
EVERYTHING = """
A:=MA(C,5); B:=EMA(C,12); D:=SMA(C,6,2); E:=DMA(C,0.2); F:=WMA(C,7);
G:=HHV(H,10)+LLV(L,0)+HHVBARS(H,8)+LLVBARS(L,8); K:=SUM(V,5)+SUM(V,0)/1000;
M:=COUNT(C>O,5)+EVERY(C>A,3)+EXIST(CROSS(A,B),10)+LAST(C>O,4,1);
N1:=BARSLAST(CROSS(C,A)); N2:=BARSSINCE(C>B)+BARSCOUNT(C); P:=VALUEWHEN(CROSS(C,A),C)+FILTER(C>REF(C,1),3);
Q:=STD(C,10)+STDP(C,10)+VAR(C,5)+VARP(C,5)+AVEDEV(C,10)+SLOPE(C,10)+FORCAST(C,10);
R:=IF(C>O,1,0)+IFN(C>O,1,0)+BETWEEN(C,A,B)+RANGE(C,9,11)+LONGCROSS(A,B,3)+NOT(C>O);
S:=ABS(C-O)+MAX(C,O)+MIN(C,O)+SQRT(V)+POW(C,2)+LN(C)+LOG(C)+EXP(C/100)+CEILING(C)+FLOOR(C)+INTPART(C)+SIGN(C-O)
  +MOD(V,7)+ROUND(C)+ROUND2(C,1)+REVERSE(C);
T:=REF(C,N1)+COUNT(C>O,N1+1);
X1:A+B+D+E+F; X2:G+K+M; X3:N1+N2+P+Q; X4:R+S+T+WEEKDAY+DATE/1000000+ISUP;
DRAWTEXT(CROSS(A,B),L,'叉'); DRAWICON(C>O,H,1); STICKLINE(C>O,C,O,6,0); DRAWNUMBER(C>REF(C,1)*1.05,H,C); POLYLINE(H>=HHV(H,20),H);
"""


def test_every_function_covered_by_consistency_formula():
    used = {f.name for f in FUNCS.values()}
    missing = [n for n in used if n not in EVERYTHING]
    assert missing == [], missing


def test_panel_equals_single_bitwise():
    prog = compile_formula(EVERYTHING)
    lens = [300, 120, 37, 5, 260]
    singles = [bars(n, seed=i) for i, n in enumerate(lens)]
    t = max(lens)
    panel = {k: np.full((t, len(lens)), np.nan) for k in singles[0]}
    for j, s in enumerate(singles):                 # 右对齐：最新一根在最后一行
        for k, v in s.items():
            panel[k][t - len(v):, j] = v
    rp = prog.run(panel)
    for j, s in enumerate(singles):
        r1 = prog.run(s)
        for o1, op in zip(r1.outputs, rp.outputs):
            assert same(o1.values, op.values[t - lens[j]:, j]), (o1.name, j)
            assert np.isnan(op.values[:t - lens[j], j]).all()
        for d1, dp in zip(r1.drawings, rp.drawings):
            assert same(d1.cond, dp.cond[t - lens[j]:, j]) and not dp.cond[:t - lens[j], j].any()
            for a1, ap in zip(d1.args, dp.args):
                if isinstance(a1, np.ndarray):
                    assert same(a1, ap[t - lens[j]:, j])


def test_truncation_never_changes_the_past():
    """防未来函数：截断到任一根重算，之前各根的结果完全不变。"""
    prog = compile_formula(EVERYTHING)
    b = bars(260, seed=3)
    full = prog.run(b)
    for cut in (1, 2, 9, 40, 121, 259):
        part = prog.run({k: v[:cut] for k, v in b.items()})
        for of, op in zip(full.outputs, part.outputs):
            assert same(of.values[:cut], op.values), (of.name, cut)
        for df, dp in zip(full.drawings, part.drawings):
            assert same(df.cond[:cut], dp.cond), (df.kind, cut)


def test_timeout_and_limits():
    with pytest.raises(FormulaError) as e:
        compile_formula("X:" + "+".join(["MA(C,5)"] * 50) + ";").run(bars(300), timeout=-1)
    assert "超时" in e.value.message
    with pytest.raises(FormulaError):
        compile_formula("X:C;" * 300)
    with pytest.raises(FormulaError):
        compile_formula("X:" + "(" * 70 + "C" + ")" * 70 + ";")


def test_functions_doc_lists_everything():
    doc = functions_doc()
    names = {f["name"] for c in doc["categories"] for f in c["functions"]}
    assert {"MA", "REF", "CROSS", "DRAWTEXT", "STICKLINE"} <= names
    assert all(f["usage"] and f["desc"] for c in doc["categories"] for f in c["functions"])
    assert "ZIG" in {r["name"] for r in doc["refused"]}
