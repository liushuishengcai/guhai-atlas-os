"""直读通达信本地日线文件（vipdoc/*/lday/*.day），只读。

格式（旧系统 2026-07-23 现场核验，新系统 2026-11-21 复核）：
每条 32 字节 <IIIIIfiI = 日期 yyyymmdd、开、高、低、收（价×100 的整数）、
成交额（float，元）、成交量（int；个股是「股」，指数和板块指数是「手」）、保留。
vipdoc 是**不复权**原始价，复权要另用 gbbq（M1 做）。

指数的量（2026-11-27 用面板数据核对：上证指数 额÷量≈1350 元，个股≈股价）：这里原样读出，不换算；
面板库的指数文件（index_daily / index_history / board_daily.npz）也原样存「手」，**读取时**乘 INDEX_LOT
换成股（index_day_volume_mult），和个股、盘中报价（都是股）一致，与旧系统做法相同。

成交量字段是**无符号** 32 位（2026-12-03 扫本机通达信全部日线核对）：以前按有符号读，单日超过约 21.5 亿股的
变成负数（京东方A 77 天、包钢股份 69 天、中国银行 25 天等，共 60 个文件）；按无符号读后这 291 天的额÷量都落在
当天价格附近。超过约 42.9 亿股（无符号也存不下）的那天通达信改存「手」（包钢股份 2025-10-14、中国银行 2015-06-09 等）：
A 股某天按「股」算的额÷量不在当天最低 ×0.98 到最高 ×1.02 之间、按「手」算在，就把那天的量 ×100（_fix_lot_days）。
指数、板块指数本来就存「手」，不做这个判断。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..errors import NotFound, SourceFailed

DAY_DTYPE = np.dtype([
    ("date", "<u4"), ("open", "<u4"), ("high", "<u4"), ("low", "<u4"), ("close", "<u4"),
    ("amount", "<f4"), ("volume", "<u4"), ("reserved", "<u4"),
])

SOURCE = "vipdoc"
LOT = 100.0

# A 股代码规则：沪 60/68，深 00/30，北 43/83/87/88/92
_A_SHARE = {
    "sh": re.compile(r"^(60|68)\d{4}$"),
    "sz": re.compile(r"^(00|30)\d{4}$"),
    "bj": re.compile(r"^(43|83|87|88|92)\d{4}$"),
}


@dataclass(frozen=True)
class DailyBars:
    symbol: str            # 例如 "sh600000"
    date: np.ndarray       # int32 yyyymmdd，升序、不重复
    open: np.ndarray       # float64 元
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray     # float64 个股是股；指数、板块指数是手（原样，见文件头）
    amount: np.ndarray     # float64 元

    def __len__(self) -> int:
        return int(self.date.shape[0])


INDEX_LOT = 100.0          # 指数日线的量：1 手 = 100 股


def index_day_volume_mult(store) -> float:
    """面板库指数日线文件（index_daily / index_history / board_daily.npz 读成的字典）里成交量换成股要乘的倍数。

    这几个文件原样存 vipdoc 的「手」，读取时 ×100（不用重建数据，旧版本目录也对）。以后若改成写入时就换成股，
    在文件里写 volume_unit="shares"，这里就返回 1，不会重复换算。
    """
    u = store.get("volume_unit") if hasattr(store, "get") else None
    return 1.0 if u is not None and str(u) == "shares" else INDEX_LOT


def read_day_file(path: str | os.PathLike, symbol: str = "") -> DailyBars:
    p = Path(path)
    if not p.exists():
        raise NotFound(f"日线文件不存在：{p}", SOURCE, path=str(p))
    try:
        raw = np.fromfile(p, dtype=DAY_DTYPE)
    except OSError as e:
        raise SourceFailed(f"读日线文件失败：{e}", SOURCE, path=str(p)) from e
    d = raw["date"].astype(np.int64)
    o, h, l, c = (raw[k].astype(np.float64) / 100.0 for k in ("open", "high", "low", "close"))
    y, m, dd = d // 10000, (d // 100) % 100, d % 100
    ok = (y >= 1990) & (y <= 2100) & (m >= 1) & (m <= 12) & (dd >= 1) & (dd <= 31)
    ok &= (o > 0) & (h > 0) & (l > 0) & (c > 0) & (h >= l)
    # 未写完的全零尾记录、坏记录剔除；同一日期只保留最后一条
    d, o, h, l, c = d[ok], o[ok], h[ok], l[ok], c[ok]
    vol = raw["volume"][ok].astype(np.float64)
    amt = raw["amount"][ok].astype(np.float64)
    order = np.argsort(d, kind="stable")
    d, o, h, l, c, vol, amt = (a[order] for a in (d, o, h, l, c, vol, amt))
    if d.size:
        last = np.ones(d.size, dtype=bool)
        last[:-1] = d[1:] != d[:-1]
        d, o, h, l, c, vol, amt = (a[last] for a in (d, o, h, l, c, vol, amt))
    sym = symbol or p.stem
    if is_a_share(sym):
        vol = _fix_lot_days(vol, amt, h, l)
    return DailyBars(sym, d.astype(np.int32), o, h, l, c, vol, amt)


def _fix_lot_days(vol: np.ndarray, amt: np.ndarray, h: np.ndarray, l: np.ndarray) -> np.ndarray:
    """A 股日线里存成「手」的天（单日超过 uint32 能存的股数）换成股：按股算的均价对不上当天价格、按手算对得上才换。"""
    with np.errstate(divide="ignore", invalid="ignore"):
        px = amt / vol
    lo, hi = l * 0.98, h * 1.02
    lots = (vol > 0) & (amt > 0) & ((px < lo) | (px > hi)) & (px / LOT >= lo) & (px / LOT <= hi)
    if not lots.any():
        return vol
    out = vol.copy()
    out[lots] *= LOT
    return out


class VipdocReader:
    """vipdoc 目录读取器。只读，不写任何通达信文件。"""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        if not (self.root / "sh" / "lday").is_dir():
            raise NotFound(f"不是 vipdoc 目录：{self.root}", SOURCE, root=str(self.root))

    def path_of(self, symbol: str) -> Path:
        return self.root / symbol[:2] / "lday" / f"{symbol}.day"

    def daily(self, symbol: str) -> DailyBars:
        return read_day_file(self.path_of(symbol), symbol)

    def a_share_symbols(self) -> list[str]:
        out: list[str] = []
        for market, pat in _A_SHARE.items():
            d = self.root / market / "lday"
            if not d.is_dir():
                continue
            for fn in os.listdir(d):
                if fn.endswith(".day") and fn.startswith(market) and pat.match(fn[2:8]):
                    out.append(fn[:-4])
        return sorted(out)


def is_a_share(symbol: str) -> bool:
    pat = _A_SHARE.get(symbol[:2])
    return bool(pat and pat.match(symbol[2:8]) and len(symbol) == 8)


class SupplementedReader:
    """vipdoc 的历史 + vipdoc 还没有的交易日（2026-12-02 用户定：通达信盘后数据第二天早上才到，当天先用 TDXAPI 已存的日线）。

    接口和 VipdocReader 一样（root、daily、a_share_symbols），面板库构建不用区分来源。
    - supplement {交易日 YYYYMMDD: {代码: [开, 高, 低, 收, 量, 额]}}：单位和 vipdoc 一样（价元、额元；量个股是股、指数是手）；
    - 只接在 vipdoc 日历（上证指数日线）最后一天之后；vipdoc 已经有的日子一律用 vipdoc，补充的不用；
    - vipdoc 里个别文件比上证指数多出来的日子（客户端写到一半）丢掉，用补充的，免得同一天两种来源混着；
    - 补充里没有的代码（例如板块指数）就只到 vipdoc 的最后一天，不拿别的数据凑；
    - vipdoc_until：当作 vipdoc 只到这一天（核对、测试用）。
    """

    def __init__(self, base: VipdocReader, supplement: dict | None = None, vipdoc_until: int | None = None):
        self.base = base
        self.root = base.root
        last = int(base.daily("sh000001").date[-1])
        self.vipdoc_last = min(last, int(vipdoc_until)) if vipdoc_until else last
        self.cut = vipdoc_until is not None
        sup = supplement or {}
        self.days = sorted(int(d) for d in sup if int(d) > self.vipdoc_last)
        self.supplement = {d: sup[d] if d in sup else sup[str(d)] for d in self.days}

    def path_of(self, symbol: str) -> Path:
        return self.base.path_of(symbol)

    def daily(self, symbol: str) -> DailyBars:
        try:
            b = self.base.daily(symbol)
        except NotFound:
            b = None
        add = [(d, self.supplement[d][symbol]) for d in self.days if symbol in self.supplement[d]]
        if b is None and not add:
            raise NotFound(f"日线文件不存在，补充数据里也没有：{symbol}", SOURCE, symbol=symbol)
        if b is not None and (self.cut or self.days):
            keep = b.date <= self.vipdoc_last
            if not keep.all():
                b = DailyBars(b.symbol, b.date[keep], b.open[keep], b.high[keep], b.low[keep], b.close[keep],
                              b.volume[keep], b.amount[keep])
        if not add:
            return b
        x = np.array([v for _, v in add], dtype=np.float64).reshape(len(add), 6)
        d = np.array([d for d, _ in add], dtype=np.int32)
        if b is None:
            return DailyBars(symbol, d, x[:, 0], x[:, 1], x[:, 2], x[:, 3], x[:, 4], x[:, 5])
        cat = lambda a, k: np.concatenate([a, x[:, k]])
        return DailyBars(symbol, np.concatenate([b.date, d]).astype(np.int32), cat(b.open, 0), cat(b.high, 1), cat(b.low, 2),
                         cat(b.close, 3), cat(b.volume, 4), cat(b.amount, 5))

    def a_share_symbols(self) -> list[str]:
        out = set(self.base.a_share_symbols())
        for d in self.days:
            out.update(s for s in self.supplement[d] if is_a_share(s))
        return sorted(out)


# --------------------------------------------------------------------------- #
# 分钟线（fzline/*.lc5、minline/*.lc1），只读
# 每条 32 字节 <HHfffffII：日期 (年-2004)*2048+月*100+日、分钟数（时*60+分，K 线结束时刻）、
# 开高低收（浮点，元，不复权）、成交额（float，元）、成交量（个股是股；指数不是股数，是「成交额÷100」，
# 2026-11-27 核对 sh000001.lc5，TDXAPI 分钟线也一样；旧系统不动它，这里也原样给）、保留。
# --------------------------------------------------------------------------- #
MIN_DTYPE = np.dtype([
    ("date", "<u2"), ("minute", "<u2"),
    ("open", "<f4"), ("high", "<f4"), ("low", "<f4"), ("close", "<f4"),
    ("amount", "<f4"), ("volume", "<u4"), ("reserved", "<u4"),
])


def read_min_file(path: str | os.PathLike, symbol: str = "", period: str = "5m"):
    """返回 atlas_core.plugin.Bars；t 为北京时间 K 线结束时刻（Unix 秒）。"""
    from ..plugin.contract import Bars

    p = Path(path)
    if not p.exists():
        raise NotFound(f"分钟线文件不存在：{p}", SOURCE, path=str(p))
    try:
        raw = np.fromfile(p, dtype=MIN_DTYPE)
    except OSError as e:
        raise SourceFailed(f"读分钟线文件失败：{e}", SOURCE, path=str(p)) from e
    di = raw["date"].astype(np.int64)
    y, rem = di // 2048 + 2004, di % 2048
    m, d = rem // 100, rem % 100
    mins = raw["minute"].astype(np.int64)
    o, h, l, c = (raw[k].astype(np.float64) for k in ("open", "high", "low", "close"))
    ok = (m >= 1) & (m <= 12) & (d >= 1) & (d <= 31) & (mins > 0) & (mins < 24 * 60)
    ok &= (o > 0) & (h > 0) & (l > 0) & (c > 0) & (h >= l)
    # 北京时间 → Unix 秒：用 numpy datetime64 按日期算天数，再减 8 小时
    days = (np.array([f"{a:04d}-{b:02d}-{e:02d}" for a, b, e in zip(y[ok], m[ok], d[ok])],
                     dtype="datetime64[D]").astype(np.int64))
    t = days * 86400 + mins[ok] * 60 - 8 * 3600
    vol = raw["volume"][ok].astype(np.float64)
    amt = raw["amount"][ok].astype(np.float64)
    o, h, l, c = o[ok], h[ok], l[ok], c[ok]
    order = np.argsort(t, kind="stable")
    t, o, h, l, c, vol, amt = (a[order] for a in (t, o, h, l, c, vol, amt))
    if t.size:
        last = np.ones(t.size, dtype=bool)
        last[:-1] = t[1:] != t[:-1]
        t, o, h, l, c, vol, amt = (a[last] for a in (t, o, h, l, c, vol, amt))
    return Bars(symbol or p.stem, period, t, o, h, l, c, vol, amt)
