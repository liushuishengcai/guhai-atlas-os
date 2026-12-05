"""回测内核（需求文档 10.3 的成交规则）。"""

from .kernel import BacktestConfig, BacktestResult, run_backtest

__all__ = ["BacktestConfig", "BacktestResult", "run_backtest"]
