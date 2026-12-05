"""公式执行器：编译（静态检查）→ 向量化执行。

输入 K 线：字典，值是一维数组（一只股票，长度 T）或二维数组 [T, 股票数]。二维时每列是一只股票**自己的** K 线
（停牌日不算一根，和单只股票时一样），右对齐（最新一根在最后一行），上市前的行填 NaN——这样全市场一起算和
单只股票逐只算的结果逐位相同（每个函数都沿第 0 维、按列独立计算，上市前的行在每一步都清成无效值）。

键：open high low close vol（手）amount（元）date（YYYYMMDD 整数或浮点）；按需另给（公式用到才要，Program.needs 列出）：
- capital / totalcapital：当天的流通股本、总股本（手；按当天生效的股本，不偷看之后的变动）；
- rawclose：不复权收盘价（回测里价格是后复权，按真实价格比大小、算市值用它）；
- ref:<指数代码>:<字段>：同一天某个指数的 open/high/low/close/vol/amount（INDEXC 这类变量是上证指数，
  "SH000300$CLOSE" 这类写法引用常用指数；见 INDEX_REFS）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import numpy as np

from . import funcs as F
from .parser import Bin, Call, FormulaError, Name, Node, Num, Str, Stmt, Unary, parse

MAX_PARAMS = 16
MAX_OUTPUTS = 64
DEFAULT_TIMEOUT = 10.0

VARS = {
    "OPEN": "open", "O": "open", "HIGH": "high", "H": "high", "LOW": "low", "L": "low",
    "CLOSE": "close", "C": "close", "VOL": "vol", "V": "vol", "AMOUNT": "amount", "AMO": "amount",
    "CAPITAL": "capital", "TOTALCAPITAL": "totalcapital", "RAWCLOSE": "rawclose",
    "INDEXO": "ref:sh000001:open", "INDEXH": "ref:sh000001:high", "INDEXL": "ref:sh000001:low", "INDEXC": "ref:sh000001:close",
    "INDEXV": "ref:sh000001:vol", "INDEXA": "ref:sh000001:amount",
}
EXTRA = ("capital", "totalcapital", "rawclose")       # 不是每处都带的数据：公式用到才去取
# 可以跨品种引用的指数（"SH000300$CLOSE"；上证指数也可以写 "999999$CLOSE"；SMALL10 为面板内置小盘等权指数）
INDEX_REFS = {"SH000001": "sh000001", "999999": "sh000001", "SZ399001": "sz399001", "SZ399006": "sz399006",
              "SH000300": "sh000300", "SH000905": "sh000905", "SH000852": "sh000852", "SH000016": "sh000016",
              "SH000688": "sh000688", "SMALL10": "small10"}
INDEX_NAMES = {"sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指", "sh000300": "沪深300",
               "sh000905": "中证500", "sh000852": "中证1000", "sh000016": "上证50", "sh000688": "科创50",
               "small10": "小盘等权10%"}
REF_FIELDS = {"OPEN": "open", "O": "open", "HIGH": "high", "H": "high", "LOW": "low", "L": "low", "CLOSE": "close", "C": "close",
              "VOL": "vol", "V": "vol", "AMOUNT": "amount", "AMO": "amount"}
DERIVED = ("DATE", "YEAR", "MONTH", "DAY", "WEEKDAY", "ISUP", "ISDOWN", "ISEQUAL", "DRAWNULL")
VAR_DOCS = [
    ("OPEN / O", "开盘价"), ("HIGH / H", "最高价"), ("LOW / L", "最低价"), ("CLOSE / C", "收盘价"),
    ("VOL / V", "成交量（手）"), ("AMOUNT / AMO", "成交额（元）"),
    ("DATE", "日期，写法是 年份-1900 再接月日，例如 2026-11-25 是 1261125"), ("YEAR / MONTH / DAY", "年、月、日"),
    ("WEEKDAY", "星期几（1～5）"), ("ISUP / ISDOWN / ISEQUAL", "收阳（收盘 > 开盘）/ 收阴 / 平盘"),
    ("CAPITAL / TOTALCAPITAL", "当天的流通股本、总股本（手），按当天已生效的股本；换手率 = VOL/CAPITAL*100（日线上能用）"),
    ("RAWCLOSE", "不复权收盘价：回测里价格是按时点后复权的（均线、涨跌幅都对），按真实价格比大小、算市值用它（日线上能用）"),
    ("INDEXO / INDEXH / INDEXL / INDEXC / INDEXV / INDEXA", "同一天上证指数的开、高、低、收、量、额"),
    ("\"SH000300$CLOSE\" 这类写法", "同一天常用指数的数据（日线上能用）：SH000001 或 999999 上证指数、SZ399001 深证成指、SZ399006 创业板指、"
     "SH000300 沪深300、SH000905 中证500、SH000852 中证1000、SH000016 上证50、SH000688 科创50、SMALL10 小盘等权10%；$ 后面写 OPEN/HIGH/LOW/CLOSE/VOL/AMOUNT"),
    ("DRAWNULL", "无效值（这一根不画）"),
]
CROSS_REF = re.compile(r"^([A-Za-z0-9_]+)\$([A-Za-z]+)$")

COLORS = {
    "COLORRED": "#ff0000", "COLORGREEN": "#00ff00", "COLORBLUE": "#0000ff", "COLORYELLOW": "#ffff00",
    "COLORWHITE": "#ffffff", "COLORBLACK": "#000000", "COLORGRAY": "#808080", "COLORMAGENTA": "#ff00ff",
    "COLORCYAN": "#00ffff", "COLORLIGHTRED": "#ff8080", "COLORLIGHTGREEN": "#80ff80", "COLORLIGHTBLUE": "#8080ff",
    "COLORLIGHTGRAY": "#c0c0c0", "COLORBROWN": "#804000", "COLORLIGHTMAGENTA": "#ff80ff", "COLORLIGHTCYAN": "#80ffff",
}
SHAPES = {"STICK": "stick", "COLORSTICK": "colorstick", "VOLSTICK": "volstick", "LINESTICK": "linestick",
          "CIRCLEDOT": "dot", "POINTDOT": "dot", "CROSSDOT": "dot"}
ATTR_DOCS = [
    ("COLORRED、COLORGREEN、COLORBLUE、COLORYELLOW、COLORWHITE、COLORGRAY、COLORMAGENTA、COLORCYAN、COLORBROWN 等", "颜色"),
    ("COLOR 加 6 位十六进制", "自定义颜色，顺序是 蓝绿红（例如 COLOR0000FF 是红色）"),
    ("LINETHICK1～LINETHICK9", "线宽"), ("DOTLINE / DASHLINE", "虚线"), ("NODRAW", "只算不画（数值仍显示）"),
    ("STICK / COLORSTICK / VOLSTICK / LINESTICK", "柱线 / 红绿柱（正红负绿）/ 成交量柱 / 线加柱"),
    ("CIRCLEDOT / POINTDOT / CROSSDOT", "画点"),
]


@dataclass
class Output:
    name: str
    values: np.ndarray
    style: dict


@dataclass
class DrawOut:
    kind: str                # text icon stick number polyline
    cond: np.ndarray         # bool
    args: list               # 数组或常数（文字）
    style: dict


@dataclass
class Result:
    outputs: list[Output]
    drawings: list[DrawOut]
    seconds: float = 0.0

    def last_output(self) -> Output | None:
        return self.outputs[-1] if self.outputs else None


def _style(attrs: list) -> dict:
    st = {"type": "line", "color": None, "width": 1, "dash": False, "hidden": False}
    for a, line, col in attrs:
        if a in COLORS:
            st["color"] = COLORS[a]
        elif re.fullmatch(r"COLOR[0-9A-F]{6}", a):
            h = a[5:]
            st["color"] = "#" + h[4:6] + h[2:4] + h[0:2]          # 蓝绿红 → 红绿蓝
            st["color"] = st["color"].lower()
        elif re.fullmatch(r"LINETHICK[1-9]", a):
            st["width"] = int(a[-1])
        elif a in ("DOTLINE", "DASHLINE"):
            st["dash"] = True
        elif a == "NODRAW":
            st["hidden"] = True
        elif a in SHAPES:
            st["type"] = SHAPES[a]
        elif a in ("DRAWABOVE", "NOTEXT", "NOTITLE", "NOFRAME"):
            pass                                                   # 显示细节，平台统一处理
        else:
            raise FormulaError(f"不认识的属性「{a}」", line, col)
    return st


def clean_params(spec: list | None) -> list[dict]:
    """参数表：[{name, min, max, default}]；名称不分大小写。"""
    out, seen = [], set()
    for p in spec or []:
        name = str(p.get("name") or "").strip()
        if not re.fullmatch(r"[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]{0,15}", name):
            raise FormulaError(f"参数名「{name}」不合规（字母、数字、下划线或中文，16 个字以内）")
        key = name.upper()
        if key in seen or key in VARS or key in DERIVED or key in F.FUNCS:
            raise FormulaError(f"参数名「{name}」重复或和内置名称冲突")
        seen.add(key)
        try:
            lo, hi, d = float(p.get("min", 0)), float(p.get("max", 100)), float(p.get("default", 0))
        except (TypeError, ValueError):
            raise FormulaError(f"参数「{name}」的最小、最大、缺省要是数字") from None
        if not (lo <= d <= hi):
            raise FormulaError(f"参数「{name}」的缺省值要在最小和最大之间")
        out.append({"name": name, "key": key, "min": lo, "max": hi, "default": d})
    if len(out) > MAX_PARAMS:
        raise FormulaError(f"参数最多 {MAX_PARAMS} 个")
    return out


class Program:
    """编译好的公式。compile 时做完全部静态检查，run 只算。"""

    def __init__(self, source: str, params: list | None = None):
        self.source = source
        self.params = clean_params(params)
        self.stmts: list[Stmt] = parse(source)
        self._check()

    # ---------------------------------------------------------------- 静态检查
    def _check(self):
        self.needs: set = set()                                  # 要另外给的数据（capital、rawclose、ref:指数:字段……）
        self.index_only_stmts: set[int] = set()                  # 只依赖指数与日期的语句下标（回测时按全市场日历算，不受个股停牌干扰）
        known = {p["key"]: True for p in self.params}           # 名称 → 是否常数
        param_keys = set(known)
        idx_vars: set[str] = set()
        n_out = 0
        for idx, st in enumerate(self.stmts):
            is_const = self._check_node(st.expr, known, top=True)
            if isinstance(st.expr, Call) and F.FUNCS.get(st.expr.name) and F.FUNCS[st.expr.name].draw:
                if st.kind == "assign":
                    raise FormulaError("绘图函数不能赋给中间量", st.line, st.col)
            if st.kind in ("output", "expr"):
                n_out += 1
            if st.attrs:
                _style(st.attrs)
            if st.kind != "expr":
                if st.key in VARS or st.key in DERIVED or st.key in F.FUNCS:
                    raise FormulaError(f"「{st.name}」是内置名称，不能用作名称", st.line, st.col)
                known[st.key] = is_const
            pure, uses_ref = self._index_only_node(st.expr, idx_vars, param_keys)
            if pure and uses_ref:
                self.index_only_stmts.add(idx)
                if st.kind != "expr":
                    idx_vars.add(st.key)
            elif st.kind != "expr":
                idx_vars.discard(st.key)
        if n_out == 0:
            raise FormulaError("公式至少要有一条输出（用「名称:表达式」，选股就是最后一条）")
        if n_out > MAX_OUTPUTS:
            raise FormulaError(f"输出最多 {MAX_OUTPUTS} 条")

    def _index_only_node(self, node: Node, idx_vars: set[str], param_keys: set[str]) -> tuple[bool, bool]:
        """判断表达式是否只依赖指数行情、常数和日期，返回 (不含个股字段, 含至少一个指数引用)。"""
        if isinstance(node, Num):
            return True, False
        if isinstance(node, Str):
            return (True, True) if ref_key(node.value) is not None else (False, False)
        if isinstance(node, Name):
            if node.name in idx_vars:
                return True, True
            if node.name in param_keys or node.name in ("DATE", "YEAR", "MONTH", "DAY", "WEEKDAY", "DRAWNULL"):
                return True, False
            if node.name in VARS and VARS[node.name].startswith("ref:"):
                return True, True
            return False, False
        if isinstance(node, Unary):
            return self._index_only_node(node.x, idx_vars, param_keys)
        if isinstance(node, Bin):
            pa, ua = self._index_only_node(node.a, idx_vars, param_keys)
            pb, ub = self._index_only_node(node.b, idx_vars, param_keys)
            return pa and pb, ua or ub
        if isinstance(node, Call):
            fn = F.FUNCS.get(node.name)
            if fn is None or fn.draw:
                return False, False
            pure, used = True, False
            for a in node.args:
                p, u = self._index_only_node(a, idx_vars, param_keys)
                pure = pure and p
                used = used or u
            return pure, used
        return False, False

    def _check_node(self, node: Node, known: dict, top: bool = False) -> bool:
        """检查并返回「是不是常数」。"""
        if isinstance(node, Num):
            return True
        if isinstance(node, Str):
            key = ref_key(node.value)
            if key is None:
                if CROSS_REF.match(node.value):
                    raise FormulaError("跨品种引用只支持常用指数（例如 \"SH000300$CLOSE\"，见公式函数说明的「行情变量」）",
                                       node.line, node.col)
                raise FormulaError("文字只能用在 DRAWTEXT 里", node.line, node.col)
            self.needs.add(key)
            return False
        if isinstance(node, Name):
            if node.name in known:
                return known[node.name]
            if node.name in VARS:
                if VARS[node.name] in EXTRA or VARS[node.name].startswith("ref:"):
                    self.needs.add(VARS[node.name])
                return False
            if node.name in DERIVED:
                return False
            if node.name in F.REFUSED:
                raise FormulaError(f"{node.text}：{F.REFUSED[node.name]}", node.line, node.col)
            if node.name in F.FUNCS:
                raise FormulaError(f"{node.text} 是函数，后面要带括号和参数", node.line, node.col)
            raise FormulaError(f"不认识的名称「{node.text}」（没有定义，或者拼错了）", node.line, node.col)
        if isinstance(node, Unary):
            return self._check_node(node.x, known)
        if isinstance(node, Bin):
            a = self._check_node(node.a, known)
            b = self._check_node(node.b, known)
            return a and b
        if isinstance(node, Call):
            if node.name in F.REFUSED:
                raise FormulaError(f"{node.text}：{F.REFUSED[node.name]}", node.line, node.col)
            fn = F.FUNCS.get(node.name)
            if fn is None:
                raise FormulaError(f"不认识的函数「{node.text}」", node.line, node.col)
            lo, hi = fn.nargs
            if not (lo <= len(node.args) <= hi):
                want = f"{lo}" if lo == hi else f"{lo}～{hi}"
                raise FormulaError(f"{node.text} 要 {want} 个参数，这里给了 {len(node.args)} 个（用法：{fn.usage}）",
                                   node.line, node.col)
            if fn.draw and not top:
                raise FormulaError(f"{node.text} 是绘图函数，要单独成一句", node.line, node.col)
            for i, a in enumerate(node.args):
                if fn.draw == "text" and i == 2:
                    if not isinstance(a, Str):
                        raise FormulaError("DRAWTEXT 的第 3 个参数要是单引号括起来的文字", a.line, a.col)
                    continue
                c = self._check_node(a, known)
                if i in fn.const and not c:
                    raise FormulaError(f"{node.text} 的第 {i + 1} 个参数要是常数或参数（不能随 K 线变化）", a.line, a.col)
            return False
        raise FormulaError("公式有错")

    # ---------------------------------------------------------------- 执行
    def run_index_only(self, bars: dict, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[int, np.ndarray]:
        """只计算纯指数语句（在全市场日历 1D 帧上算一次，返回 {语句下标: 1D数组}，避免个股停牌扭曲指数均线）。"""
        if not self.index_only_stmts:
            return {}
        t0 = time.monotonic()
        ex = _Exec(bars, self._param_values(params), t0 + timeout)
        out: dict[int, np.ndarray] = {}
        for idx, st in enumerate(self.stmts):
            if idx not in self.index_only_stmts:
                continue
            v = ex.eval(st.expr)
            arr = ex.full(v)
            if st.kind != "expr":
                ex.env[st.key] = arr
            out[idx] = ex.squeeze(arr)
        return out

    def run(self, bars: dict, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT, *,
            precomputed: dict[int, np.ndarray] | None = None) -> Result:
        t0 = time.monotonic()
        ex = _Exec(bars, self._param_values(params), t0 + timeout)
        outputs, drawings = [], []
        for idx, st in enumerate(self.stmts):
            if precomputed is not None and idx in precomputed:
                p = np.asarray(precomputed[idx], dtype=np.float64)
                v = p.reshape(ex.shape) if ex.one else np.ascontiguousarray(p.T)
            else:
                v = ex.eval(st.expr)
            if isinstance(v, F.Drawing):
                if st.kind == "assign":
                    continue
                drawings.append(DrawOut(v.kind, ex.squeeze(v.cond), [ex.squeeze(a) if isinstance(a, np.ndarray) else a
                                                                      for a in v.args], _style(st.attrs)))
                continue
            if st.kind == "assign":
                ex.env[st.key] = v
                continue
            arr = ex.full(v)
            if st.kind == "output":
                ex.env[st.key] = arr
            outputs.append(Output(st.name, ex.squeeze(arr), _style(st.attrs)))
        return Result(outputs, drawings, time.monotonic() - t0)

    def _param_values(self, given: dict | None) -> dict:
        out = {}
        given = {str(k).upper(): v for k, v in (given or {}).items()}
        for p in self.params:
            v = given.get(p["key"], p["default"])
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise FormulaError(f"参数「{p['name']}」要是数字") from None
            if not (p["min"] <= v <= p["max"]):
                raise FormulaError(f"参数「{p['name']}」要在 {p['min']:g}～{p['max']:g} 之间")
            out[p["key"]] = v
        return out


class _Exec:
    def __init__(self, bars: dict, params: dict, deadline: float):
        # 内部布局 [股票, 根数]：每只股票的时间序列在内存里连续，沿时间累加快几倍
        close = np.asarray(bars["close"], dtype=np.float64)
        self.one = close.ndim == 1
        self.shape = (1, close.shape[0]) if self.one else (close.shape[1], close.shape[0])
        conv = (lambda a: a.reshape(self.shape)) if self.one else (lambda a: np.ascontiguousarray(a.T))
        self.bars = {k: conv(np.asarray(v, dtype=np.float64)) for k, v in bars.items() if k != "date"}
        self.exists = ~np.isnan(self.bars["close"])
        self.pre = ~self.exists
        self.masked = bool(self.pre.any())
        self.date = conv(np.asarray(bars["date"], dtype=np.float64)) if "date" in bars else None
        self.env: dict = dict(params)
        self.deadline = deadline
        self._derived: dict = {}

    # 形状
    def full(self, v) -> np.ndarray:
        if isinstance(v, np.ndarray):
            return v
        return self.mask(np.full(self.shape, float(v)))

    def mask(self, a: np.ndarray) -> np.ndarray:
        """上市前的行清成无效值。原地写：上市前的行在任何数组里本来就该是无效值，重复清不改变结果。"""
        if not self.masked:
            return a
        if not a.flags.writeable or a.shape != self.shape or a.dtype != np.float64:
            a = np.array(np.broadcast_to(a, self.shape), dtype=np.float64)
        np.copyto(a, np.nan, where=self.pre)
        return a

    def squeeze(self, a):
        """内部 [股票, 根数] → 对外：一只股票给一维，多只给 [根数, 股票数]。"""
        if not isinstance(a, np.ndarray) or a.ndim != 2:
            return a
        return a[0] if self.one else a.T

    def var(self, key: str, text: str, node: Node) -> np.ndarray:
        if key not in self.bars:
            raise FormulaError(f"这里没有「{text}」的数据（股本、不复权价、指数数据只有日线上有）", node.line, node.col)
        return self.bars[key]

    def derived(self, name: str, node: Node):
        if name in self._derived:
            return self._derived[name]
        b = self.bars
        if name == "DRAWNULL":
            v = np.full(self.shape, np.nan)
        elif name in ("ISUP", "ISDOWN", "ISEQUAL"):
            with np.errstate(invalid="ignore"):
                cmp = {"ISUP": np.greater, "ISDOWN": np.less, "ISEQUAL": np.equal}[name](b["close"], b["open"])
            v = self.mask(cmp.astype(np.float64))
        else:
            if self.date is None:
                raise FormulaError(f"这里没有日期数据，不能用 {name}", node.line, node.col)
            d = self.date
            y, md = np.floor(d / 10000), np.mod(d, 10000)
            if name == "DATE":
                v = d - 19000000
            elif name == "YEAR":
                v = y
            elif name == "MONTH":
                v = np.floor(md / 100)
            elif name == "DAY":
                v = np.mod(md, 100)
            else:
                ok = ~np.isnan(d)
                s = np.where(ok, d, 19700101).astype(np.int64).astype(str)
                days = np.array([np.datetime64(f"{x[:4]}-{x[4:6]}-{x[6:8]}") for x in s.ravel()]).reshape(d.shape)
                wd = (days.astype("datetime64[D]").astype(np.int64) + 3) % 7 + 1     # 1970-01-01 是周四
                v = np.where(ok, np.where(wd == 7, 0, wd), np.nan).astype(np.float64)
            v = self.mask(v)
        self._derived[name] = v
        return v

    def tick(self, node: Node):
        if time.monotonic() > self.deadline:
            raise FormulaError("计算超时（公式太复杂或数据太多）", node.line, node.col)

    def eval(self, node: Node):
        self.tick(node)
        if isinstance(node, Num):
            return node.value
        if isinstance(node, Str):
            return self.var(ref_key(node.value), node.value, node)
        if isinstance(node, Name):
            if node.name in self.env:
                return self.env[node.name]
            if node.name in VARS:
                return self.var(VARS[node.name], node.text, node)
            return self.derived(node.name, node)
        if isinstance(node, Unary):
            x = self.eval(node.x)
            if node.op == "-":
                return -x if not isinstance(x, np.ndarray) else self.mask(-x)
            if not isinstance(x, np.ndarray):
                return 0.0 if x != 0 and x == x else 1.0
            return self.mask(F.f_not(x))
        if isinstance(node, Bin):
            return self.binary(node.op, self.eval(node.a), self.eval(node.b))
        if isinstance(node, Call):
            return self.call(node)
        raise FormulaError("公式有错", node.line, node.col)

    def binary(self, op: str, a, b):
        scalar = not isinstance(a, np.ndarray) and not isinstance(b, np.ndarray)
        if scalar:
            a, b = float(a), float(b)
            if op == "+": return a + b
            if op == "-": return a - b
            if op == "*": return a * b
            if op == "/": return a / b if b != 0 else float("nan")
            if op in ("AND", "OR"):
                ta, tb = a != 0 and a == a, b != 0 and b == b
                return float(ta and tb) if op == "AND" else float(ta or tb)
            return float({">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b, "=": a == b, "<>": a != b}[op])
        with np.errstate(all="ignore"):
            if op == "+": r = np.add(a, b)
            elif op == "-": r = np.subtract(a, b)
            elif op == "*": r = np.multiply(a, b)
            elif op == "/":
                r = np.divide(a, b)
                r = np.where(np.isfinite(r), r, np.nan)
            elif op == "AND": r = F.b2f(F.truth(np.asarray(a, dtype=np.float64)) & F.truth(np.asarray(b, dtype=np.float64)))
            elif op == "OR": r = F.b2f(F.truth(np.asarray(a, dtype=np.float64)) | F.truth(np.asarray(b, dtype=np.float64)))
            else:
                r = {">": np.greater, "<": np.less, ">=": np.greater_equal, "<=": np.less_equal,
                     "=": np.equal, "<>": np.not_equal}[op](a, b).astype(np.float64)
        return self.mask(np.broadcast_to(r, self.shape).astype(np.float64, copy=False))

    def call(self, node: Call):
        fn = F.FUNCS[node.name]
        args = []
        for i, a in enumerate(node.args):
            if fn.draw == "text" and i == 2:
                args.append(a.value)
                continue
            v = self.eval(a)
            if i in fn.const:
                args.append(float(v))
            elif node.name == "REF" and i == 1 and not isinstance(v, np.ndarray):
                args.append(float(v))
            else:
                args.append(np.broadcast_to(np.asarray(v, dtype=np.float64), self.shape) if not isinstance(v, np.ndarray) else v)
        try:
            out = fn.impl(*args)
        except FormulaError:
            raise
        except ValueError as e:
            raise FormulaError(f"{node.text}：{e}", node.line, node.col) from None
        if isinstance(out, F.Drawing):
            # 随 K 线变的参数（价位、数值）是数组；图标号、柱宽、空心、文字是常数
            out.args = [self.mask(a) if isinstance(a, np.ndarray) else a for a in out.args]
            out.cond = out.cond & self.exists if self.masked else out.cond
            return out
        return self.mask(np.asarray(out, dtype=np.float64))


def ref_key(text: str) -> str | None:
    """"SH000300$CLOSE" → "ref:sh000300:close"；不认识的返回 None。"""
    m = CROSS_REF.match(text or "")
    if not m:
        return None
    sym, fld = INDEX_REFS.get(m.group(1).upper()), REF_FIELDS.get(m.group(2).upper())
    return f"ref:{sym}:{fld}" if sym and fld else None


def compile_formula(source: str, params: list | None = None) -> Program:
    return Program(source, params)


def functions_doc() -> dict:
    """文档站用：函数（按类别）、变量、属性、不收的函数。"""
    seen, cats = set(), {c: [] for c in F.CATEGORIES}
    for name, f in F.FUNCS.items():
        if f.name in seen:
            continue
        seen.add(f.name)
        cats[f.cat].append({"name": f.name, "usage": f.usage, "desc": f.desc, "example": f.example,
                            "aliases": list(f.aliases)})
    return {"categories": [{"name": c, "functions": sorted(v, key=lambda x: x["name"])} for c, v in cats.items()],
            "variables": [{"name": n, "desc": d} for n, d in VAR_DOCS],
            "attributes": [{"name": n, "desc": d} for n, d in ATTR_DOCS],
            "refused": [{"name": n, "reason": r} for n, r in sorted(F.REFUSED.items())]}
