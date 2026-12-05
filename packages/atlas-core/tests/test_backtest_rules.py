"""回测成交规则（需求文档 10.3）。"""

import numpy as np

from atlas_core.backtest import BacktestConfig, run_backtest
from atlas_core.backtest.kernel import stamp_tax_rate

NAN = np.nan


def _run(o, h, l, c, score, **kw):
    o, h, l, c, score = (np.array(x, dtype=np.float32).reshape(-1, 1) for x in (o, h, l, c, score))
    dates = np.arange(20240102, 20240102 + o.shape[0], dtype=np.int32)
    base = dict(top_n=1, rebalance_days=1, stop_loss=None, slippage=0.0, commission=0.0, min_commission=0.0)
    cfg = BacktestConfig(**{**base, **kw})
    return run_backtest(o, h, l, c, dates, ["sh600000"], score, cfg)


def kinds(res):
    return [(t[2], t[5]) for t in res.trades]


def test_signal_at_close_fills_next_open():
    r = _run(o=[10, 10.5, 12], h=[10, 10.5, 12], l=[10, 10.5, 12], c=[10, 10.5, 12], score=[1, NAN, NAN])
    assert r.trades[0][0] == 20240103 and abs(r.trades[0][3] - 10.5) < 1e-6


def test_limit_up_open_cannot_buy():
    # 第 0 天收 10，第 1 天开盘 11（=涨停价）买不进
    r = _run(o=[10, 11, 11], h=[10, 11, 11], l=[10, 11, 11], c=[10, 11, 11], score=[1, NAN, NAN])
    assert r.trades == []


def test_suspended_day_cannot_trade():
    r = _run(o=[10, NAN, 10.2, 10.3], h=[10, NAN, 10.2, 10.3], l=[10, NAN, 10.2, 10.3], c=[10, NAN, 10.2, 10.3],
             score=[1, NAN, 1, NAN])
    assert [t[0] for t in r.trades if t[2] == 'B'] == [20240105]


def test_t_plus_1_and_stop_loss_same_day_not_sold():
    # 第 1 天开盘买入后当天跌破止损，T+1 不能卖；第 2 天碰到止损才卖
    r = _run(o=[10, 10, 9], h=[10, 10, 9], l=[10, 8, 8.5], c=[10, 8.5, 8.6],
             score=[1, 1, 1], stop_loss=0.08)
    assert kinds(r) == [("B", "signal"), ("S", "stop_loss")]
    assert r.trades[1][0] == 20240104
    assert abs(r.trades[1][3] - 9.0) < 1e-6   # 开盘已低于止损价，按开盘价成交


def test_stop_loss_wins_when_both_hit():
    r = _run(o=[10, 10, 10], h=[10, 10, 12], l=[10, 10, 9], c=[10, 10, 10],
             score=[1, 1, 1], stop_loss=0.05, take_profit=0.1)
    assert kinds(r)[-1] == ("S", "stop_loss")


def test_one_word_limit_down_cannot_sell():
    # 买入后第二天信号消失要卖，但一字跌停卖不出，顺延一天
    r = _run(o=[10, 10, 9, 9.5], h=[10, 10, 9, 9.5], l=[10, 10, 9, 9.5], c=[10, 10, 9, 9.5],
             score=[1, NAN, NAN, NAN])
    sells = [t for t in r.trades if t[2] == "S"]
    assert sells and sells[0][0] == 20240105


def test_stamp_tax_by_date():
    assert stamp_tax_rate(20070101, "B") == 0.003
    assert stamp_tax_rate(20100101, "B") == 0.0
    assert stamp_tax_rate(20100101, "S") == 0.001
    assert stamp_tax_rate(20240101, "S") == 0.0005


# ---------------------------------------------------------------- M1：除权除息、历史 ST
def _run_corp(o, h, l, c, score, ex_ref=None, cash_div=None, share_mult=None, st=None, **kw):
    n = len(o)
    col = lambda x, fill: np.array(x if x is not None else [fill] * n, dtype=np.float32).reshape(-1, 1)
    prev = [NAN] + list(c[:-1])
    corp = {"ex_ref": col(ex_ref if ex_ref is not None else prev, NAN), "cash_div": col(cash_div, 0.0),
            "share_mult": col(share_mult, 1.0)}
    if st is not None:
        corp["st"] = np.array(st, dtype=np.uint8).reshape(-1, 1)
    o, h, l, c, score = (np.array(x, dtype=np.float32).reshape(-1, 1) for x in (o, h, l, c, score))
    dates = np.arange(20240102, 20240102 + n, dtype=np.int32)
    base = dict(top_n=1, rebalance_days=1, stop_loss=None, slippage=0.0, commission=0.0, min_commission=0.0,
                initial_cash=10_000.0)
    return run_backtest(o, h, l, c, dates, ["sh600000"], score, BacktestConfig(**{**base, **kw}), corp=corp)


def test_cash_dividend_is_not_a_loss():
    # 第 1 天 10 元买入 1000 股；第 2 天每股派 1 元除息，参考价 9，收 9 → 净值不变（1000×9 + 1000 现金）
    r = _run_corp(o=[10, 10, 9], h=[10, 10, 9], l=[10, 10, 9], c=[10, 10, 9], score=[1, 1, 1],
                  ex_ref=[NAN, 10, 9], cash_div=[0, 0, 1])
    assert abs(r.equity[-1] - r.equity[1]) < 1e-6
    assert ("X", "corporate_action") in kinds(r)


def test_bonus_shares_and_ex_ref_limit():
    # 10 送 10：参考价 5；第 2 天开盘 5.5 = 参考价涨停（按原始前收 10 算会误判成跌停）
    r = _run_corp(o=[10, 10, 5.5, 5.5], h=[10, 10, 5.5, 5.5], l=[10, 10, 5.5, 5.5], c=[10, 10, 5.5, 5.5],
                  score=[1, 1, 1, 1], ex_ref=[NAN, 10, 5, 5.5], share_mult=[1, 1, 2, 1])
    x = [t for t in r.trades if t[2] == "X"][0]
    assert x[4] == 1000                                   # 1000 股 → 2000 股
    assert abs(r.equity[2] - (10_000 + 1000 * (11 - 10))) < 1e-6   # 2000 × 5.5 = 11000


def test_stop_loss_adjusted_by_ex_right():
    # 10 元买入、止损 8%（9.2）；10 送 10 后止损价变 4.6，价格 5 不应触发止损
    r = _run_corp(o=[10, 10, 5, 5], h=[10, 10, 5, 5], l=[10, 10, 4.9, 4.9], c=[10, 10, 5, 5],
                  score=[1, 1, 1, 1], ex_ref=[NAN, 10, 5, 5], share_mult=[1, 1, 2, 1], stop_loss=0.08)
    assert not [t for t in r.trades if t[5] == "stop_loss"]


def test_st_limit_is_5_percent():
    # 推断为 ST：前收 10，开盘 10.5 = ST 涨停，买不进；非 ST 时能买
    args = dict(o=[10, 10.5, 10.6], h=[10, 10.5, 10.6], l=[10, 10.5, 10.6], c=[10, 10.5, 10.6], score=[1, NAN, NAN])
    assert _run_corp(**args, st=[1, 1, 1]).trades == []
    assert [t[2] for t in _run_corp(**args, st=[0, 0, 0]).trades][:1] == ["B"]
