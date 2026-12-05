"""信号式回测内核（需求文档 10.1、10.3）：每个交易日 14:30 按固定价格决定，当天成交（2026-11-29 用户定，取代「收盘出信号、次日开盘成交」）。

每天的顺序（回测和实盘的策略账本是同一套 Book.step，结果一致）：
0. 开盘前：除权除息——持有到前一天收盘的仓位收到税前现金分红和送转股，成本同比例调整；
1. 14:30 卖：按 14:30 的价格判断持仓（T+1：当天买的不卖），依次看止损、止盈（都按 14:30 的价格，不看盘中最高最低）、
   持有满 max_hold 个交易日、「卖出」条件成立；14:30 跌停或停牌卖不出的，记下来第二天 14:30 接着卖；
2. 14:30 买：卖完再看空位，「买入」成立、在股票范围里（范围、ST、次新、北交所按当天判断）、择时成立、没持有、当天没卖过的，
   按「排序」取前 top 只（没设排序按当天成交额从大到小），14:30 涨停或停牌的跳过、顺次看下一只，直到空位填满；
   没有能买的就空着，等下一个交易日；卖出的钱当天就能买；
3. 收盘：退市的按收盘价卖出（报告里注明）；按收盘价记净值。
- 仓位：equal 等权 n 只（每笔用 剩余资金 ÷ 空位数）；ratio 每只占 14:30 总资产的 ratio，最多 max_n 只；
- 100 股整数倍；佣金（最低 5 元）、印花税（按日期取当时税率）、滑点；涨跌停价按除权参考价算；历史 ST 按 ±5%。
- 成交价 px：14:30 那根 30 分钟线的收盘价（不复权）。调用方没有 14:30 价格的格子（更早的历史没有 30 分钟线）用当天收盘价代替，
  Book.approx 记下用收盘价代替的成交笔数，报告里注明。
随机对照（random_seed）：同样的范围、同样的卖出规则，每天在「范围内且择时成立」的股票里随机买，
买的只数和策略当天的候选数一样多（不超过空位）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .kernel import _ffill, limit_ratio, stamp_tax_rate

STATE_VERSION = 1


@dataclass
class SignalConfig:
    mode: str = "equal"                   # equal | ratio
    n: int = 10                           # equal：持有只数
    ratio: float = 0.1                    # ratio：每只占总资产
    max_n: int = 10                       # ratio：最多只数
    rank_top: int | None = None           # 每天最多从多少只候选里买（排序取前）
    rank_desc: bool = True
    take_profit: float | None = None      # 比例，0.2 = 20%
    stop_loss: float | None = None
    max_hold: int | None = None           # 交易日
    commission: float = 0.00025
    min_commission: float = 5.0
    slippage: float = 0.001
    initial_cash: float = 1_000_000.0
    lot: int = 100

    @property
    def slots(self) -> int:
        return self.n if self.mode == "equal" else self.max_n


@dataclass
class SignalResult:
    dates: np.ndarray
    equity: np.ndarray
    trades: list = field(default_factory=list)       # (日期, 列号, B/S/X, 价格, 股数, 原因)
    seconds: float = 0.0
    positions: dict = field(default_factory=dict)    # 最后一天收盘后的持仓 {列号: [股数, 成本价, 已持有交易日数]}
    blocked: dict = field(default_factory=dict)      # 最后一天想卖、跌停或停牌没卖出去的 {列号: 原因}（下一个交易日 14:30 接着卖）
    cash: float = 0.0
    approx: int = 0                                  # 用收盘价代替 14:30 价格成交的笔数


@dataclass
class Day:
    """一个交易日的输入（都是 [股票] 一行）。px：14:30 的价格（NaN = 停牌）；close：收盘价（实盘 14:40 时就是 px）。"""
    date: int
    px: np.ndarray
    close: np.ndarray
    up: np.ndarray                     # 涨停价
    down: np.ndarray                   # 跌停价
    buy: np.ndarray                    # 布尔
    sell: np.ndarray | None = None
    rank: np.ndarray | None = None
    eligible: np.ndarray | None = None
    amount: np.ndarray | None = None   # 没设排序时按成交额
    cash_div: np.ndarray | None = None
    share_mult: np.ndarray | None = None
    ratio: np.ndarray | None = None    # 除权参考价 ÷ 前收（成本同比例调整）
    delisted: np.ndarray | None = None # 布尔：今天是最后一个交易日（收盘按收盘价卖出）
    approx: np.ndarray | None = None   # 布尔：px 是用收盘价代替的
    rank_exit: np.ndarray | None = None  # 布尔：今天跌出排序/池排序前 K 名（触发 rank_exit 卖出）


class Book:
    """一本模拟账：现金、持仓 {列号: [股数, 成本价, 已持有交易日数]}、卖不出去顺延的卖单。
    回测（run_signals）和实盘的策略账本（每天 14:40 推进一天，存进数据库）都用它，规则只有这一份。"""

    def __init__(self, cfg: SignalConfig, cash: float | None = None):
        self.cfg = cfg
        self.cash = float(cfg.initial_cash if cash is None else cash)
        self.pos: dict[int, list] = {}
        self.blocked: dict[int, str] = {}
        self.trades: list[tuple] = []
        self.approx = 0

    # ---------------------------------------------------------------- 存取（实盘账本按代码存，列号随面板版本会变）
    def dump(self, symbols: list[str]) -> dict:
        return {"v": STATE_VERSION, "cash": self.cash,
                "pos": {symbols[j]: [int(sh), float(cost), int(held)] for j, (sh, cost, held) in self.pos.items()},
                "blocked": {symbols[j]: why for j, why in self.blocked.items()}}

    @classmethod
    def load(cls, cfg: SignalConfig, state: dict | None, col_of: dict[str, int]) -> "Book":
        b = cls(cfg)
        if not state:
            return b
        b.cash = float(state["cash"])
        missing = [s for s in list(state.get("pos") or {}) if s not in col_of]
        if missing:
            raise KeyError(f"持仓里的股票不在面板库里：{'、'.join(missing[:5])}")
        b.pos = {col_of[s]: [int(v[0]), float(v[1]), int(v[2])] for s, v in (state.get("pos") or {}).items()}
        b.blocked = {col_of[s]: why for s, why in (state.get("blocked") or {}).items() if s in col_of}
        return b

    # ---------------------------------------------------------------- 一天
    def _fee(self, amt: float, side: str, d: int) -> float:
        return max(amt * self.cfg.commission, self.cfg.min_commission) + amt * stamp_tax_rate(d, side)

    def _sell(self, j: int, px: float, why: str, d: int) -> None:
        sh, _, _ = self.pos.pop(j)
        self.blocked.pop(j, None)
        px *= (1 - self.cfg.slippage)
        amt = sh * px
        self.cash += amt - self._fee(amt, "S", d)
        self.trades.append((d, j, "S", px, sh, why))

    def corporate(self, day: Day) -> None:
        """开盘前：除权除息。"""
        if day.cash_div is None or not self.pos:
            return
        for j in list(self.pos):
            div, mult = float(day.cash_div[j]), float(day.share_mult[j])
            if div == 0 and mult == 1:
                continue
            sh, cost, held = self.pos[j]
            self.cash += sh * div
            new_sh = int(sh * mult + 1e-6)
            r = float(day.ratio[j]) if day.ratio is not None and np.isfinite(day.ratio[j]) else 1.0
            self.pos[j] = [new_sh, cost * r, held]
            self.trades.append((day.date, j, "X", div, new_sh - sh, "corporate_action"))

    def at_1430(self, day: Day, rng=None) -> None:
        """14:30：先卖后买。"""
        cfg, d, px = self.cfg, day.date, day.px
        for j in self.pos:                                                   # 又过了一个交易日
            self.pos[j][2] += 1
        sold_today: set[int] = set()
        for j in list(self.pos):
            sh, cost, held = self.pos[j]                                     # 当天买的这时还没买（T+1 自然满足）
            p = float(px[j])
            why = self.blocked.get(j)
            if why is None and np.isfinite(p):
                if cfg.stop_loss is not None and p <= cost * (1 - cfg.stop_loss):
                    why = "stop_loss"
                elif cfg.take_profit is not None and p >= cost * (1 + cfg.take_profit):
                    why = "take_profit"
                elif cfg.max_hold and held >= cfg.max_hold:
                    why = "max_hold"
                elif day.sell is not None and day.sell[j]:
                    why = "sell_signal"
                elif day.rank_exit is not None and day.rank_exit[j]:
                    why = "rank_exit"
            if why is None:
                continue
            if not np.isfinite(p) or p <= day.down[j]:
                self.blocked[j] = why                                        # 停牌、跌停：明天 14:30 接着卖
                continue
            self._sell(j, p, why, d)
            sold_today.add(j)
            if day.approx is not None and day.approx[j]:
                self.approx += 1

        free = cfg.slots - len(self.pos)
        if free <= 0:
            return
        live = np.isfinite(px)
        ok = live & (day.eligible if day.eligible is not None else True)
        held_mask = np.zeros(px.shape[0], dtype=bool)
        if self.pos:
            held_mask[list(self.pos)] = True
        if sold_today:
            held_mask[list(sold_today)] = True                               # 当天卖掉的当天不再买回
        cand_mask = ok & day.buy & ~held_mask
        if day.rank is not None:
            cand_mask &= np.isfinite(day.rank)
        cand = np.nonzero(cand_mask)[0]
        if rng is not None:                                                  # 随机对照：同样多，从范围里随机挑
            k = min(cand.size if cfg.rank_top is None else min(cand.size, cfg.rank_top), free)
            pool = np.nonzero(ok & ~held_mask)[0]
            cand = rng.choice(pool, size=min(k, pool.size), replace=False) if k and pool.size else np.array([], dtype=np.int64)
        elif cand.size:
            if day.rank is not None:
                key, desc = day.rank[cand], cfg.rank_desc
            else:
                key = day.amount[cand] if day.amount is not None else np.zeros(cand.size)
                desc = True
            order = np.lexsort((cand, -key if desc else key))                # 同值按列号，结果确定
            cand = cand[order]
            if cfg.rank_top:
                cand = cand[:cfg.rank_top]
        if not len(cand):
            return
        eq = self.cash + sum(sh * (float(px[j]) if np.isfinite(px[j]) else cost) for j, (sh, cost, _) in self.pos.items())
        for j in cand:
            j = int(j)
            free = cfg.slots - len(self.pos)
            if free <= 0:
                break
            p = float(px[j])
            if not np.isfinite(p) or p >= day.up[j]:
                continue                                                     # 停牌、涨停：买不进，看下一只
            p *= (1 + cfg.slippage)
            budget = self.cash / free if cfg.mode == "equal" else min(self.cash, eq * cfg.ratio)
            sh = int(budget / p / cfg.lot) * cfg.lot
            while sh > 0 and sh * p + self._fee(sh * p, "B", d) > self.cash:
                sh -= cfg.lot
            if sh <= 0:
                continue
            amt = sh * p
            self.cash -= amt + self._fee(amt, "B", d)
            self.pos[j] = [sh, p, 0]
            self.trades.append((d, j, "B", p, sh, "signal"))
            if day.approx is not None and day.approx[j]:
                self.approx += 1

    def at_close(self, day: Day, last_px: np.ndarray) -> float:
        """收盘：退市的按收盘价卖出；按收盘价（停牌沿用最近的价）记净值。"""
        if day.delisted is not None:
            for j in [j for j in self.pos if day.delisted[j] and self.pos[j][2] >= 1 and np.isfinite(day.close[j])]:
                self._sell(j, float(day.close[j]), "delisted", day.date)
        return self.equity(last_px)

    def equity(self, last_px: np.ndarray) -> float:
        return self.cash + sum(sh * (float(last_px[j]) if np.isfinite(last_px[j]) else cost) for j, (sh, cost, _) in self.pos.items())


def run_signals(o, h, l, c, amount, dates, symbols, buy, cfg: SignalConfig, *, sell=None, rank=None, eligible=None,
                rank_exit=None, start: int = 0, end: int | None = None, corp: dict | None = None, last_valid=None,
                random_seed: int | None = None, px=None) -> SignalResult:
    """价格是不复权的真实价 [交易日, 股票]；buy/sell/eligible/rank_exit 是布尔 [交易日, 股票]；rank 是数 [交易日, 股票]（NaN 不参与）。
    px：14:30 的价格 [交易日, 股票]（NaN 的格子用收盘价代替）；不给时全部用收盘价。o、h、l 只为接口兼容，不参与成交。
    last_valid：每只股票最后一个有成交的交易日下标（退市处理）；corp 同 kernel.run_backtest。"""
    t0 = time.perf_counter()
    end = dates.size if end is None else end
    sl = slice(start, end)
    c, amount = (np.asarray(x[sl]) for x in (c, amount))
    dates = dates[sl]
    buy = np.asarray(buy[sl])
    sell = None if sell is None else np.asarray(sell[sl])
    rank = None if rank is None else np.asarray(rank[sl])
    eligible = None if eligible is None else np.asarray(eligible[sl])
    rank_exit = None if rank_exit is None else np.asarray(rank_exit[sl])
    p14 = None if px is None else np.asarray(px[sl])
    n_d = dates.size
    prev_raw = np.vstack([np.full((1, c.shape[1]), np.nan, dtype=np.float32), _ffill(c)[:-1]])
    if corp is not None:
        ex_ref = np.round(np.asarray(corp["ex_ref"][sl], dtype=np.float64), 2)
        cash_div = np.asarray(corp["cash_div"][sl])
        share_mult = np.asarray(corp["share_mult"][sl])
        st = corp.get("st")
        st = None if st is None else np.asarray(st[sl])
        prev_close = np.where(np.isnan(ex_ref), prev_raw, ex_ref)
    else:
        prev_close, cash_div, share_mult, st = prev_raw, None, None, None
    lim = limit_ratio(symbols, dates, st)
    up_px = np.round(prev_close * (1 + lim), 2)
    dn_px = np.round(prev_close * (1 - lim), 2)
    lv = None if last_valid is None else np.asarray(last_valid) - start
    rng = np.random.default_rng(random_seed) if random_seed is not None else None

    book = Book(cfg)
    equity = np.empty(n_d, dtype=np.float64)
    last_px = np.full(c.shape[1], np.nan)
    for t in range(n_d):
        ct = np.asarray(c[t], dtype=np.float64)
        live = ~np.isnan(ct)
        if p14 is not None:
            pt = np.asarray(p14[t], dtype=np.float64)
            appr = live & ~np.isfinite(pt)
            pt = np.where(appr, ct, np.where(live, pt, np.nan))
        else:
            pt, appr = ct, live
        with np.errstate(invalid="ignore", divide="ignore"):
            ratio = None if corp is None else prev_close[t] / prev_raw[t]
        day = Day(int(dates[t]), pt, ct, up_px[t], dn_px[t], buy[t],
                  sell=None if sell is None else sell[t], rank=None if rank is None else rank[t],
                  eligible=None if eligible is None else eligible[t], amount=amount[t],
                  cash_div=None if cash_div is None else cash_div[t], share_mult=None if share_mult is None else share_mult[t],
                  ratio=ratio, delisted=None if lv is None else (lv == t), approx=appr,
                  rank_exit=None if rank_exit is None else rank_exit[t])
        book.corporate(day)
        book.at_1430(day, rng)
        last_px[live] = ct[live]
        equity[t] = book.at_close(day, last_px)
    return SignalResult(dates, equity, book.trades, time.perf_counter() - t0, positions={j: list(v) for j, v in book.pos.items()},
                        blocked=dict(book.blocked), cash=book.cash, approx=book.approx)
