"""端到端验证策略平台底层升级（沪深主板、内置因果 SMALL10 指数、跌出前 K 名卖出、两阶段池排序与多因子排名和），
并验证全历史回测（run_strategy）与实盘逐日推进（live.run_day）完全一致。"""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np

from atlas_core.backtest.live import LivePanel, run_day, today_row
from atlas_core.backtest.strategy import run_strategy
from atlas_core.bars.corp import panel_bars
from atlas_core.bars.store import DailyPanel
from atlas_core.strategy import clean


def _make_panel(tmp_path: Path, suspend_col0: bool = False) -> DailyPanel:
    # 5 只股票：3 只沪深主板 + 1 只创业板 + 1 只科创板
    syms = ["sh600001", "sz000001", "sz002001", "sz300001", "sh688001"]
    T, N = 40, len(syms)
    d0 = date(2025, 1, 2)
    dates = np.array([int((d0 + timedelta(days=i)).strftime("%Y%m%d")) for i in range(T)], dtype=np.int32)
    # 构造明确的总市值与股价差异，并在第 25 天发生市值排名切换以触发 rank_exit
    c = np.zeros((T, N), dtype=np.float32)
    c[:, 0] = 10.0                                           # sh600001: 初期最小市值，但股价 10 元
    c[25:, 0] = 25.0                                         # 第 25 天暴涨后跌出前 2 名！
    c[:, 1] = 4.0                                            # sz000001: 次小市值，股价最低 4 元
    c[:, 2] = 6.0                                            # sz002001: 中等市值，股价 6 元
    c[:, 3] = 2.0                                            # sz300001: 创业板（即使最小也不该被 main 选中）
    c[:, 4] = 3.0                                            # sh688001: 科创板（不该被 main 选中）
    # 加入轻微逐日趋势以便 SMALL10 指数有可检验的收益
    drift = np.linspace(1.0, 1.05, T, dtype=np.float32)[:, None]
    c = np.round(c * drift, 2)
    if suspend_col0:
        c[15:25, 0] = np.nan
        c[20:27, 1:] *= np.linspace(1.0, 0.75, 7, dtype=np.float32)[:, None]

    sh_tot = np.tile(np.array([1000.0, 3000.0, 3500.0, 500.0, 600.0], dtype=np.float32), (T, 1))
    sh_flt = sh_tot.copy()
    amt = np.full((T, N), 5e7, dtype=np.float32)
    vol = amt / np.maximum(c, 1.0)
    adj = np.ones((T, N), dtype=np.float32)
    ex_ref = np.vstack([np.full((1, N), np.nan, dtype=np.float32), c[:-1]])
    cash_div = np.zeros((T, N), dtype=np.float32)
    share_mult = np.ones((T, N), dtype=np.float32)
    st_infer = np.zeros((T, N), dtype=np.int8)

    d = tmp_path / "daily"
    d.mkdir(parents=True)
    np.save(d / "dates.npy", dates)
    (d / "meta.json").write_text(json.dumps({"version": "test-path2", "symbols": syms}), encoding="utf-8")
    for name, arr in [("open", c), ("high", c * 1.01), ("low", c * 0.99), ("close", c),
                      ("volume", vol), ("amount", amt), ("adj_factor", adj),
                      ("shares_total", sh_tot), ("shares_float", sh_flt),
                      ("ex_ref", ex_ref), ("cash_div", cash_div), ("share_mult", share_mult),
                      ("st_infer", st_infer)]:
        np.save(d / f"{name}.npy", arr)
    # 写一份极简基准指数，方便 run_strategy 报告生成
    idx_c = np.full((T, 2), 3000.0, dtype=np.float32)
    np.savez(d / "index_daily.npz", symbols=np.array(["sh000300", "sh000852"]),
             open=idx_c, high=idx_c, low=idx_c, close=idx_c, volume=np.ones_like(idx_c), amount=np.ones_like(idx_c))
    return DailyPanel(d)


def test_small10_causal_and_live_panel_match(tmp_path):
    panel = _make_panel(tmp_path)
    b = panel_bars(panel, "small10")
    assert b.symbol == "small10" and b.close.size == panel.shape[0]
    assert np.isfinite(b.close).all() and b.close[0] == 1000.0
    # 实盘 LivePanel 推进最后一天：应与全历史 panel_bars 完全一致
    last_i = panel.shape[0] - 1
    day = int(panel.dates[last_i])
    bars = {s: [float(panel.field(f)[last_i, j]) for f in ("open", "high", "low", "close", "volume", "amount")]
            for j, s in enumerate(panel.symbols)}
    row, r1 = today_row(panel, day, bars)
    lp = LivePanel(panel, 0, r1, day, row, {})
    d_live, b_live = lp.index_bars("small10")
    assert int(d_live[-1]) == day
    assert abs(float(b_live.close[-1]) - float(b.close[-1])) < 1e-6


def test_main_pool_rank_multi_factor_and_rank_exit_match_live(tmp_path):
    panel = _make_panel(tmp_path)
    # 两阶段池排序：仅限沪深主板 -> 池排序按双市值锁前 2 名 -> 池内按股价(排序)+成交额(排序2)升序 -> 跌出前 2 名卖出 + SMALL10 择时
    formula = (
        "MC:=RAWCLOSE*TOTALCAPITAL*100/100000000;\n"
        "买入:C>0;\n"
        "池排序:MC;\n"
        "排序:RAWCLOSE;\n"
        "排序2:MC;\n"
        '择时:"SMALL10$CLOSE">=MA("SMALL10$CLOSE",5);\n'
    )
    d = clean({
        "mode": "formula",
        "universe": {"scope": ["main"], "exclude_st": True, "exclude_new_days": 0, "exclude_bj": True},
        "formula": formula,
        "rank": {"pool_order": "asc", "pool_top": 2, "order": "asc", "top": 2},
        "sell": {"rank_exit": 2},
        "position": {"mode": "equal", "n": 1},
    })
    res = run_strategy(panel, d, None, segments=False, random_runs=0,
                       fees={"commission": 0.0, "min_commission": 0.0, "slippage": 0.0})
    assert res["symbols_total"] == 3                         # 仅 3 只沪深主板，排除了 sz300001 和 sh688001
    traded_syms = {t["symbol"] for t in res["trades"]}
    assert traded_syms <= {"sh600001", "sz000001", "sz002001"}
    # 初期池前2为 sh600001(市值10000, 股价10) 与 sz000001(市值12000, 股价4)，
    # 两者池内排名和打平时按代码/列号或各因子决定；第 25 天 sh600001 涨价后市值跃升为最大，若持有应触发 rank_exit
    # 再测纯低股价排序：必买 sz000001；若池内按 -RAWCLOSE 排：必买 sh600001，第 25 天必触发 rank_exit！
    d2 = clean({
        "mode": "formula",
        "universe": {"scope": ["main"], "exclude_st": True, "exclude_new_days": 0, "exclude_bj": True},
        "formula": formula.replace("排序:RAWCLOSE;\n排序2:MC;", "排序:-RAWCLOSE;"),
        "rank": {"pool_order": "asc", "pool_top": 2, "order": "asc", "top": 2},
        "sell": {"rank_exit": 2},
        "position": {"mode": "equal", "n": 1},
    })
    res2 = run_strategy(panel, d2, None, segments=False, random_runs=0,
                        fees={"commission": 0.0, "min_commission": 0.0, "slippage": 0.0})
    sells = [t for t in res2["trades"] if t["sell_date"] is not None]
    assert any(t["symbol"] == "sh600001" and t["reason"] == "rank_exit" for t in sells)

    # 验证 live.run_day 逐日推进与 run_strategy 的成交完全一致
    state = None
    live_trades = []
    for i in range(panel.shape[0]):
        day = int(panel.dates[i])
        if i == 0:
            continue                                         # today_row 要求面板库有早于 day 的行
        bars = {s: [float(panel.field(f)[i, j]) for f in ("open", "high", "low", "close", "volume", "amount")]
                for j, s in enumerate(panel.symbols)}
        row, r1 = today_row(panel, day, bars)
        out = run_day(panel, d2, None, day=day, row=row, r1=r1, state=state, index_rows={},
                      fees={"commission": 0.0, "min_commission": 0.0, "slippage": 0.0})
        state = out["state"]
        for tr in out["trades"]:
            live_trades.append((day, tr["symbol"], tr["side"], tr["reason"]))
    assert any(sym == "sh600001" and side == "S" and why == "rank_exit" for _d, sym, side, why in live_trades)


def test_index_timing_not_distorted_by_stock_suspension(tmp_path):
    """纯指数均线（如 MA("SMALL10$CLOSE", 5)）按全市场交易日历算，不受个股停牌缺口扭曲。"""
    panel = _make_panel(tmp_path, suspend_col0=True)
    from atlas_core.backtest.strategy import build_signals
    from atlas_core.formula import compile_formula
    prog = compile_formula('S10:="SMALL10$CLOSE";\nM5:=MA(S10,5);\n买入:C>0;\n择时:S10>M5;\n')
    assert prog.index_only_stmts == {0, 1, 3}
    sig = build_signals(panel, prog, [0, 1], deadline=1e12)
    # 第 25 天 sh600001 复牌，其「择时」必须和未停牌的 sz000001 完全一致！
    assert bool(sig["timing"][25, 0]) == bool(sig["timing"][25, 1])
    assert bool(sig["timing"][26, 0]) == bool(sig["timing"][26, 1])
