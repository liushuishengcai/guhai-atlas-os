"""腾讯行情（qt.gtimg.cn）：用户自己的电脑直接去取，不经过股海星图平台（D15）。

来源：平台 atlas_platform/sources/quotes_components.py 的 TencentQuotes 和解析辅助函数（提交 ee590f4），原样照搬。
公开网页接口，不需要账号；只发股票代码，不带任何用户信息。可以在「本机设置 → 实时行情」里关掉。
"""
from __future__ import annotations

import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError, SourceFailed

from .base import Component, Health, Quote, volume_in_shares


def _f(x) -> float | None:
    if isinstance(x, bool) or x in (None, "", "--"):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _parse14(s) -> datetime | None:
    s = str(s or "")
    if len(s) != 14 or not s.isdigit():
        return None
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=BEIJING)
    except ValueError:
        return None


def _levels(prices, vols, mult: float) -> tuple:
    out = []
    for p, v in zip(prices or (), vols or ()):
        p, v = _f(p), _f(v)
        if p and p > 0 and v is not None:
            out.append((p, v * mult))
    return tuple(out)


def _err(code: str, msg: str, source: str, **ev) -> DataError:
    return DataError(code, msg, source, ev)


@dataclass
class TencentQuotes(Component):
    """腾讯行情 qt.gtimg.cn：公开接口，GBK 文本，字段 30 是来源时钟（北京时间 YYYYMMDDHHMMSS）。"""

    name: str = "tencent"
    provides: frozenset = frozenset({"quote", "index", "orderbook"})
    max_batch: int = 60
    min_interval: float = 1.0
    url: str = "https://qt.gtimg.cn/q="
    timeout: float = 5.0
    clock: MarketClock = field(default_factory=MarketClock)

    def _get(self, symbols: list[str]) -> str:
        req = urllib.request.Request(self.url + ",".join(symbols), headers={"User-Agent": "Mozilla/5.0",
                                                                             "Referer": "https://gu.qq.com/"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode("gbk", "replace")
        except Exception as e:  # noqa: BLE001
            raise SourceFailed(f"腾讯行情请求失败：{type(e).__name__}", self.name) from None

    def fetch_quotes(self, symbols: list[str]) -> dict[str, Quote | DataError]:
        text = self._get(symbols)
        fetched = self.clock.now()
        out: dict[str, Quote | DataError] = {}
        for part in text.split(";"):
            k, sep, v = part.strip().partition("=")
            if not sep or not k.startswith("v_"):
                continue
            sym = k[2:]
            if sym in symbols:
                out[sym] = self.parse(sym, v.strip().strip('"').split("~"), fetched)
        for s in symbols:
            out.setdefault(s, _err("missing", "腾讯没有返回这只证券", self.name))
        return out

    def parse(self, sym: str, f: list[str], fetched: datetime) -> Quote | DataError:
        if len(f) < 38:
            return _err("invalid", f"腾讯报价字段数不对（{len(f)}）", self.name)
        sa = _parse14(f[30])
        if sa is None:
            return _err("unverified_clock", "腾讯报价没有来源时钟", self.name)
        nums = [_f(f[i]) for i in (3, 4, 5, 33, 34, 6)]
        if any(v is None for v in nums):
            return _err("invalid", "腾讯报价字段缺失", self.name)
        c, pc, o, h, l, vol = nums
        amt = None
        tri = f[35].split("/") if len(f) > 35 else []
        if len(tri) == 3:
            amt = _f(tri[2])                 # 元，比字段 37（万元）精确
        if amt is None:
            a37 = _f(f[37])
            amt = a37 * 10_000.0 if a37 is not None else None
        if amt is None:
            return _err("invalid", "腾讯报价缺成交额", self.name)
        vs = volume_in_shares(sym, vol, amt, l, h, 100.0)
        if vs is None:
            return _err("invalid", "成交量和成交额对不上（单位不明）", self.name)
        mult = vs[0] / vol if vol else 100.0
        return Quote(sym, c, pc, o, h, l, vs[0], amt, self.name, sa, fetched, upstream="qt.gtimg.cn",
                     bid=_levels(f[9:19:2], f[10:20:2], mult), ask=_levels(f[19:29:2], f[20:30:2], mult),
                     name=f[1], flags=("volume_unit_corrected",) if vs[1] else ())

    def health(self) -> Health:
        t0 = time.perf_counter()
        try:
            q = self.fetch_quotes(["sh000001"])["sh000001"]
        except DataError as e:
            return Health(False, None, {"error": e.code, "message": e.message})
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if isinstance(q, DataError):
            return Health(False, ms, {"error": q.code})
        return Health(True, ms, {"source_at": q.source_at.isoformat(timespec="seconds")})
