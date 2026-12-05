"""策略（需求文档第 10 节）：积木（blocks）、策略定义与积木 ↔ 公式转换（define）。回测内核在 atlas_core/backtest。"""
from .blocks import BLOCKS, BlockError, catalog, render
from .define import StrategyError, adopt_formula, clean, from_formula, outputs_of, templates, to_formula

__all__ = ["BLOCKS", "BlockError", "StrategyError", "adopt_formula", "catalog", "clean", "from_formula", "outputs_of", "render",
           "templates", "to_formula"]
