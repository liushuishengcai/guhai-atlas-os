"""公式引擎（需求文档 5.2、6.4、7.8「指标函数库」）：常用公式写法的子集 → 语法树 → numpy 向量化执行。

服务指标、选股、积木、回测；平台只解释执行，不运行用户代码。只收「只看当时及以前」的函数（防未来函数）。
"""
from .engine import DrawOut, Output, Program, Result, compile_formula, functions_doc
from .funcs import FUNCS, REFUSED
from .parser import FormulaError

__all__ = ["DrawOut", "FUNCS", "FormulaError", "Output", "Program", "REFUSED", "Result", "compile_formula", "functions_doc"]
