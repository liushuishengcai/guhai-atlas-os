"""信号式回测内核（14:30 定价、当天先卖后买）：当天买入、T+1、14:30 涨停买不进顺次看下一只、14:30 跌停卖不出顺延、
止盈止损按 14:30 的价格、最长持有、条件卖出、卖出的钱当天买、当天卖的不买回、排序取前和空位、单只比例、择时（范围）、
退市收盘卖出、随机对照可复现、没有 14:30 价格时用收盘价代替并计数；账本存取后接着推进和一次跑完一致；报告指标。"""
import numpy as np

from atlas_core.backtest.report import by_period, round_trips, summary
from atlas_core.backtest.signals import Book, Day, SignalConfig, run_signals

DATES = np.array([20260105 + i for i in range(10)])           # 只是编号，不按真实日历


def market(n_d=10, n_s=3, px=10.0):
    o = np.full((n_d, n_s), px, dtype=np.float32)
    return o.copy(), o * 1.01, o * 0.99, o.copy(), np.full((n_d, n_s), 1e8, dtype=np.float32)


def sig(n_d=10, n_s=3, at=()):
    b = np.zeros((n_d, n_s), dtype=bool)
    for t, j in at:
        b[t, j] = True
    return b


SYMS = ["sz000001", "sz000002", "sz000004"]
CFG = dict(commission=0, min_commission=0, slippage=0)


def buys(r):
    return [x for x in r.trades if x[2] == "B"]


def sells(r):
    return [x for x in r.trades if x[2] == "S"]


def test_buy_same_day_at_1430_and_t1_and_max_hold():
    o, h, l, c, a = market()
    px = c.copy()
    px[2, 0] = 9.9                                                  # 14:30 的价格和收盘不同
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, max_hold=3, **CFG), px=px)
    b, s = buys(r), sells(r)
    assert b[0][0] == DATES[2] and abs(b[0][3] - 9.9) < 1e-6 and b[0][4] == 101000   # 当天 14:30 按 14:30 的价格买，满仓
    assert s[0][0] == DATES[5] and s[0][5] == "max_hold"             # 第 3、4、5 天各过一夜，第 5 天 14:30 卖
    assert r.approx == 0                                             # 给了 14:30 价格的格子不算代替
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, max_hold=3, **CFG))
    assert r.approx == 2                                             # 不给 px：一买一卖都按收盘价代替


def test_limit_up_skips_to_next_and_limit_down_defers():
    o, h, l, c, a = market()
    rank = np.tile(np.array([3.0, 2.0, 1.0], dtype=np.float32), (10, 1))
    px = c.copy()
    px[2, 0] = 11.0                                                 # 14:30 涨停（前收 10，10%）
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (2, 1)]), SignalConfig(n=1, max_hold=50, **CFG), rank=rank, px=px)
    assert [(x[0], x[1]) for x in buys(r)] == [(DATES[2], 1)]        # 排第一的涨停买不进，顺次买第二只
    o, h, l, c, a = market()
    for t in (6, 7):                                                # 第 6、7 天 14:30 跌停
        c[t, 0] = 10 * 0.9 ** (t - 5)
    c[8:, 0] = c[7, 0]
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, **CFG), sell=sig(at=[(6, 0)]))
    s = sells(r)
    assert s[0][0] == DATES[8] and s[0][5] == "sell_signal"         # 卖出信号只在第 6 天，跌停没卖出去，顺延到能卖的那天


def test_stop_and_take_profit_at_1430_price():
    o, h, l, c, a = market()
    h[5, 0], l[5, 0] = 12.0, 8.0                                     # 盘中最高最低碰到了，但 14:30 没碰到：不卖
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, take_profit=0.1, stop_loss=0.1, **CFG))
    assert not sells(r)
    px = c.copy()
    px[5, 0] = 9.3
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, take_profit=0.1, stop_loss=0.05, **CFG), px=px)
    s = sells(r)[0]
    assert s[0] == DATES[5] and s[5] == "stop_loss" and abs(s[3] - 9.3) < 1e-6   # 按 14:30 的价格成交
    px = c.copy()
    px[2, 0] = 10.0
    px[3, 0] = 10.9
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, take_profit=0.08, **CFG), px=px)
    assert sells(r)[0][0] == DATES[3] and sells(r)[0][5] == "take_profit"


def test_sell_then_buy_same_day_with_freed_cash_and_no_rebuy():
    o, h, l, c, a = market()
    buy = sig(at=[(2, 0), (4, 0), (4, 1)])
    r = run_signals(o, h, l, c, a, DATES, SYMS, buy, SignalConfig(n=1, max_hold=50, **CFG), sell=sig(at=[(4, 0)]))
    assert [(x[0], x[1], x[2]) for x in r.trades] == [(DATES[2], 0, "B"), (DATES[4], 0, "S"), (DATES[4], 1, "B")]
    assert buys(r)[1][4] == 99900                                    # 卖出的钱（扣印花税后）当天就用来买；当天卖掉的 0 号不买回


def test_rank_slots_ratio_eligible():
    o, h, l, c, a = market()
    rank = np.tile(np.array([1.0, 3.0, 2.0], dtype=np.float32), (10, 1))
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (2, 1), (2, 2)]), SignalConfig(n=2, max_hold=50, **CFG), rank=rank)
    assert [x[1] for x in buys(r)] == [1, 2]                         # 从大到小取前 2
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (2, 1), (2, 2)]),
                    SignalConfig(n=2, rank_desc=False, rank_top=1, max_hold=50, **CFG), rank=rank)
    assert [x[1] for x in buys(r)] == [0]                            # 从小到大只取 1 只
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (2, 1)]), SignalConfig(mode="ratio", ratio=0.2, max_n=5, max_hold=50, **CFG))
    assert [x[4] for x in buys(r)] == [20000, 20000]                 # 每只 20% 总资产
    elig = np.ones((10, 3), dtype=bool)
    elig[2, 0] = False                                              # 当天不在范围（或择时不成立）
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, **CFG, max_hold=2), eligible=elig)
    assert not r.trades


def test_delisted_sold_at_close_and_random_reproducible():
    o, h, l, c, a = market()
    for x in (o, h, l, c):
        x[7:, 0] = np.nan
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, **CFG), last_valid=np.array([6, 9, 9]))
    s = sells(r)[0]
    assert s[0] == DATES[6] and s[5] == "delisted"
    o, h, l, c, a = market(n_s=3)
    buy = sig(at=[(t, 0) for t in range(10)])
    r1 = run_signals(o, h, l, c, a, DATES, SYMS, buy, SignalConfig(n=1, max_hold=1, **CFG), random_seed=7)
    r2 = run_signals(o, h, l, c, a, DATES, SYMS, buy, SignalConfig(n=1, max_hold=1, **CFG), random_seed=7)
    assert r1.trades == r2.trades and len(buys(r1)) >= 3


def test_corporate_action_adjusts_shares_and_cost():
    o, h, l, c, a = market()
    c[5:, 0] = 5.0                                                  # 第 5 天 10 送 10
    corp = {"ex_ref": np.full((10, 3), np.nan, dtype=np.float32), "cash_div": np.zeros((10, 3), dtype=np.float32),
            "share_mult": np.ones((10, 3), dtype=np.float32)}
    corp["ex_ref"][5, 0], corp["share_mult"][5, 0] = 5.0, 2.0
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, max_hold=50, **CFG), corp=corp)
    sh, cost, _ = r.positions[0]
    assert sh == 200000 and abs(cost - 5.0) < 1e-6 and abs(r.equity[-1] - 1_000_000) < 1e-3


def test_book_dump_load_step_matches_one_run():
    """实盘账本：每天存盘、第二天读回接着推进，和一次跑完的成交一样。"""
    o, h, l, c, a = market()
    c[:, 1] = np.linspace(10, 12, 10)
    buy = sig(at=[(1, 0), (3, 1), (6, 2)])
    sell = sig(at=[(5, 0)])
    cfg = SignalConfig(n=2, max_hold=4, **CFG)
    full = run_signals(o, h, l, c, a, DATES, SYMS, buy, cfg, sell=sell)
    state, trades = None, []
    col_of = {s: j for j, s in enumerate(SYMS)}
    for t in range(10):
        b = Book.load(cfg, state, col_of)
        prev = c[t - 1].astype(np.float64) if t else np.full(3, np.nan)
        day = Day(int(DATES[t]), c[t].astype(np.float64), c[t].astype(np.float64), np.round(prev * 1.1, 2), np.round(prev * 0.9, 2),
                  buy[t], sell=sell[t], amount=a[t])
        b.at_1430(day)
        b.at_close(day, c[t].astype(np.float64))
        trades += b.trades
        state = b.dump(SYMS)
    assert [x[:3] for x in trades] == [x[:3] for x in full.trades]
    assert abs(Book.load(cfg, state, col_of).cash - full.cash) < 1e-6


def test_report():
    o, h, l, c, a = market()
    c[4:, 0] = 11.0
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0)]), SignalConfig(n=1, max_hold=3, **CFG))
    trips, amt = round_trips(r.trades, {int(d): i for i, d in enumerate(DATES)}, SYMS)
    assert trips[0]["pnl_pct"] == 10.0 and trips[0]["hold_days"] == 3 and amt == 1_000_000
    s = summary(DATES, r.equity, trips, amt)
    assert abs(s["total_return"] - (0.1 - 1.1 * 0.0005)) < 1e-9 and s["win_rate"] == 1 and s["trades"] == 1   # 卖出印花税 0.05%
    p = by_period(np.array([20250102, 20250630, 20260105, 20260630]), np.array([1.0, 1.1, 1.21, 1.21]))
    assert [round(x["return"], 4) for x in p["yearly"]] == [0.1, 0.1]


def test_positions_and_blocked_at_end():
    """最后一天收盘后的持仓、卖不出去顺延的卖单交给调用方。"""
    o, h, l, c, a = market()
    c[9, 0] = 9.0                                                   # 最后一天 14:30 跌停，到期卖不出去
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (9, 1)]), SignalConfig(n=2, max_hold=7, **CFG))
    assert sorted(r.positions) == [0, 1] and r.blocked == {0: "max_hold"} and r.positions[1][2] == 0
    assert r.cash >= 0


def test_rank_exit_sell_reason():
    o, h, l, c, a = market()
    rx = sig(at=[(4, 0)])
    r = run_signals(o, h, l, c, a, DATES, SYMS, sig(at=[(2, 0), (4, 1)]), SignalConfig(n=1, **CFG), rank_exit=rx)
    assert [(x[0], x[1], x[2], x[5]) for x in r.trades] == [
        (DATES[2], 0, "B", "signal"), (DATES[4], 0, "S", "rank_exit"), (DATES[4], 1, "B", "signal"),
    ]


def test_avg_year_drawdown():
    # 2025 年从 100 跌到 80（回撤 20%）；2026 年从上一年最后的 90 起算，跌到 81（回撤 10%）→ 年均 15%；整体最大回撤 20%
    d = np.array([20250102, 20250301, 20250601, 20251231, 20260105, 20260601, 20261230])
    eq = np.array([100.0, 80.0, 95.0, 90.0, 81.0, 99.0, 100.0])
    s = summary(d, eq, [], 0.0)
    assert abs(s["avg_year_drawdown"] - (-0.15)) < 1e-12 and abs(s["max_drawdown"] - (-0.2)) < 1e-12
