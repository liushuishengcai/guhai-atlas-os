"""公式的词法和语法（常用公式写法的子集，需求文档 5.2）。

语句（分号分隔，最后一句可以不写分号）：
- `名称:=表达式;`          中间量，不画（兼容通达信习惯：后面带颜色、线型等属性时允许并忽略）
- `名称:表达式,属性…;`     输出线（画出来；选股取最后一条输出线）
- `表达式,属性…;`          没有名字的输出（多用于 DRAWTEXT、STICKLINE 这类绘图函数）
注释：`{ … }`（可以跨行）和 `// …`（到行尾）。名称不分大小写（英文部分），可以用中文。
运算：+ - * /、> < >= <= = <> !=、AND OR NOT（也认 && ||），括号；字符串用单引号（DRAWTEXT 的文字）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_SOURCE = 20_000      # 公式最长多少字
MAX_STATEMENTS = 200
MAX_DEPTH = 64           # 表达式嵌套层数


class FormulaError(ValueError):
    """公式有错：带行号、列号（从 1 起），给用户看的中文说明。"""

    def __init__(self, message: str, line: int = 0, col: int = 0):
        self.message, self.line, self.col = message, line, col
        super().__init__(f"第 {line} 行第 {col} 列：{message}" if line else message)

    def to_dict(self) -> dict:
        return {"message": self.message, "line": self.line, "col": self.col}


# ------------------------------------------------------------------ 词法
@dataclass
class Tok:
    kind: str        # num str name op end
    text: str
    line: int
    col: int
    value: object = None


_NAME = re.compile(r"[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*")
_NUM = re.compile(r"(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")      # 也认 1E8 这种写法
_OPS = (":=", ">=", "<=", "<>", "!=", "&&", "||", ":", ";", ",", "(", ")", "+", "-", "*", "/", ">", "<", "=")


def tokenize(src: str) -> list[Tok]:
    if len(src) > MAX_SOURCE:
        raise FormulaError(f"公式太长（最多 {MAX_SOURCE} 字）")
    out: list[Tok] = []
    i, line, col = 0, 1, 1
    n = len(src)

    def adv(k: int):
        nonlocal i, line, col
        for ch in src[i:i + k]:
            if ch == "\n":
                line, col = line + 1, 1
            else:
                col += 1
        i += k

    while i < n:
        ch = src[i]
        if ch in " \t\r\n　":
            adv(1)
            continue
        if ch == "{":
            j = src.find("}", i)
            if j < 0:
                raise FormulaError("注释的 { 没有配对的 }", line, col)
            adv(j - i + 1)
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            adv((j if j >= 0 else n) - i)
            continue
        if ch in "'\"":
            j = src.find(ch, i + 1)
            if j < 0 or "\n" in src[i:j]:
                raise FormulaError("字符串没有结束的引号", line, col)
            out.append(Tok("str", src[i:j + 1], line, col, src[i + 1:j]))
            adv(j - i + 1)
            continue
        m = _NUM.match(src, i)
        if m:
            out.append(Tok("num", m.group(), line, col, float(m.group())))
            adv(m.end() - i)
            continue
        m = _NAME.match(src, i)
        if m:
            out.append(Tok("name", m.group(), line, col, m.group().upper()))
            adv(m.end() - i)
            continue
        for op in _OPS:
            if src.startswith(op, i):
                out.append(Tok("op", op, line, col))
                adv(len(op))
                break
        else:
            raise FormulaError(f"不认识的字符「{ch}」", line, col)
    out.append(Tok("end", "", line, col))
    return out


# ------------------------------------------------------------------ 语法树
@dataclass
class Node:
    line: int
    col: int


@dataclass
class Num(Node):
    value: float


@dataclass
class Str(Node):
    value: str


@dataclass
class Name(Node):
    name: str            # 大写后的名称
    text: str            # 原文


@dataclass
class Call(Node):
    name: str
    text: str
    args: list


@dataclass
class Unary(Node):
    op: str              # - NOT
    x: Node


@dataclass
class Bin(Node):
    op: str              # + - * / > < >= <= = <> AND OR
    a: Node
    b: Node


@dataclass
class Stmt:
    kind: str            # assign output expr
    name: str            # 原文名称（输出线显示用）；expr 为空
    key: str             # 大写后的名称
    expr: Node
    attrs: list = field(default_factory=list)    # [(大写属性名, 行, 列)]
    line: int = 0
    col: int = 0


class _Parser:
    def __init__(self, toks: list[Tok]):
        self.t, self.i, self.depth = toks, 0, 0

    @property
    def cur(self) -> Tok:
        return self.t[self.i]

    def take(self) -> Tok:
        tok = self.t[self.i]
        self.i += 1
        return tok

    def is_op(self, *ops) -> bool:
        return self.cur.kind == "op" and self.cur.text in ops

    def is_word(self, *words) -> bool:
        return self.cur.kind == "name" and self.cur.value in words

    def expect(self, op: str, what: str):
        if not self.is_op(op):
            raise FormulaError(f"这里应该是 {what}" + (f"，却是「{self.cur.text}」" if self.cur.text else "，公式却结束了"),
                               self.cur.line, self.cur.col)
        return self.take()

    def program(self) -> list[Stmt]:
        stmts: list[Stmt] = []
        while self.cur.kind != "end":
            if self.is_op(";"):
                self.take()
                continue
            stmts.append(self.statement())
            if len(stmts) > MAX_STATEMENTS:
                raise FormulaError(f"语句太多（最多 {MAX_STATEMENTS} 句）", self.cur.line, self.cur.col)
            if self.cur.kind != "end":
                self.expect(";", "分号 ;（每句话结尾）")
        if not stmts:
            raise FormulaError("公式是空的")
        return stmts

    def statement(self) -> Stmt:
        tok = self.cur
        nxt = self.t[self.i + 1]
        if tok.kind == "name" and nxt.kind == "op" and nxt.text in (":=", ":"):
            self.take()
            self.take()
            kind = "assign" if nxt.text == ":=" else "output"
            expr = self.expr()
            attrs = self.attrs()
            return Stmt(kind, tok.text, tok.value, expr, attrs, tok.line, tok.col)
        expr = self.expr()
        return Stmt("expr", "", "", expr, self.attrs(), tok.line, tok.col)

    def attrs(self) -> list:
        out = []
        while self.is_op(","):
            self.take()
            tok = self.cur
            if tok.kind != "name":
                raise FormulaError("逗号后面应该是颜色、线型这类属性（例如 COLORRED、LINETHICK2）", tok.line, tok.col)
            self.take()
            out.append((tok.value, tok.line, tok.col))
        return out

    def expr(self) -> Node:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"表达式嵌套太深（最多 {MAX_DEPTH} 层）", self.cur.line, self.cur.col)
        try:
            return self.or_()
        finally:
            self.depth -= 1

    def or_(self) -> Node:
        a = self.and_()
        while self.is_word("OR") or self.is_op("||"):
            tok = self.take()
            a = Bin(tok.line, tok.col, "OR", a, self.and_())
        return a

    def and_(self) -> Node:
        a = self.cmp()
        while self.is_word("AND") or self.is_op("&&"):
            tok = self.take()
            a = Bin(tok.line, tok.col, "AND", a, self.cmp())
        return a

    def cmp(self) -> Node:
        a = self.add()
        while self.is_op(">", "<", ">=", "<=", "=", "<>", "!="):
            tok = self.take()
            op = "<>" if tok.text == "!=" else tok.text
            a = Bin(tok.line, tok.col, op, a, self.add())
        return a

    def add(self) -> Node:
        a = self.mul()
        while self.is_op("+", "-"):
            tok = self.take()
            a = Bin(tok.line, tok.col, tok.text, a, self.mul())
        return a

    def mul(self) -> Node:
        a = self.unary()
        while self.is_op("*", "/"):
            tok = self.take()
            a = Bin(tok.line, tok.col, tok.text, a, self.unary())
        return a

    def unary(self) -> Node:
        if self.is_op("-", "+"):
            tok = self.take()
            x = self.unary()
            return x if tok.text == "+" else Unary(tok.line, tok.col, "-", x)
        if self.is_word("NOT") and not (self.t[self.i + 1].kind == "op" and self.t[self.i + 1].text == "("):
            tok = self.take()
            return Unary(tok.line, tok.col, "NOT", self.unary())
        return self.primary()

    def primary(self) -> Node:
        tok = self.cur
        if tok.kind == "num":
            self.take()
            return Num(tok.line, tok.col, tok.value)
        if tok.kind == "str":
            self.take()
            return Str(tok.line, tok.col, tok.value)
        if tok.kind == "name":
            self.take()
            if self.is_op("("):
                self.take()
                args = []
                if not self.is_op(")"):
                    args.append(self.expr())
                    while self.is_op(","):
                        self.take()
                        args.append(self.expr())
                self.expect(")", "右括号 )")
                return Call(tok.line, tok.col, tok.value, tok.text, args)
            return Name(tok.line, tok.col, tok.value, tok.text)
        if self.is_op("("):
            self.take()
            x = self.expr()
            self.expect(")", "右括号 )")
            return x
        raise FormulaError("这里应该是数字、名称或括号" + (f"，却是「{tok.text}」" if tok.text else "，公式却结束了"),
                           tok.line, tok.col)


def parse(src: str) -> list[Stmt]:
    return _Parser(tokenize(src)).program()
