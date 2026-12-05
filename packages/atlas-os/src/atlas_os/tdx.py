"""内置数据源「通达信本地目录」（方案第 9 节）：只读用户自己安装的通达信文件。

- 日线、分钟线：vipdoc（atlas_core.bars.vipdoc）；
- 除权除息：T0002/hq_cache/gbbq（atlas_core.bars.gbbq）；
- 证券名称：T0002/hq_cache/{sh,sz,bj}s.tnf；
- 行业：T0002/hq_cache/tdxhy.cfg（每只证券的行业代码）+ 通达信根目录 incon.dat（代码 → 名称）；
- 场内基金（ETF、LOF、REITs）日线：vipdoc 里和股票同样的 .day 文件，但价格是 ×1000 存的（见 read_fund_day）。

tnf 格式（2026-12-02 在本机通达信核对）：文件头 50 字节，之后每条 360 字节；
第 0–5 字节是 6 位代码（ASCII），第 31 字节起是名称（GBK，\\0 结尾，通达信自己会截断过长的基金名）。

tdxhy.cfg（2026-12-03 核对）：每行「市场|代码|通达信行业代码|||通达信研究行业代码」，市场 0 深、1 沪、2 北；
incon.dat 分段（#TDXNHY 通达信行业、#TDXRSHY 通达信研究行业……，###### 结束一段），每行「代码|名称」，
代码每 2 位一级（X21 食品饮料 → X2102 酿酒 → X210205 白酒）。证券表的「行业」取研究行业的一级（口径接近申万一级），
没有研究行业的用通达信行业的一级。
只读，不改通达信的任何文件。
"""
from __future__ import annotations

import re
from datetime import datetime, time
from pathlib import Path

import numpy as np

from atlas_core.bars.vipdoc import DAY_DTYPE, VipdocReader, is_a_share
from atlas_core.clock import BEIJING
from atlas_core.errors import DataError, NotFound, SourceFailed
from atlas_core.plugin.contract import Bars

SOURCE = "tdx-local"
HY_MARKET = {"0": "sz", "1": "sh", "2": "bj"}
# 场内基金：沪 50–58 开头（LOF、REITs、ETF），深 15–18 开头（ETF、LOF、REITs）
_FUND = {"sh": re.compile(r"^5[0-8]\d{4}$"), "sz": re.compile(r"^1[5-8]\d{4}$")}
FUND_PRICE_SCALE = 1000.0       # 基金日线价格 ×1000 存（2026-12-03 核对：510300 存 4151 = 4.151 元，成交额÷成交量 = 4.1515）
CLOSE_AT = time(15, 0)


def is_fund(symbol: str) -> bool:
    pat = _FUND.get(symbol[:2])
    return bool(pat and len(symbol) == 8 and pat.match(symbol[2:]))


def read_fund_day(path: Path, symbol: str) -> Bars:
    """场内基金日线（不复权；价格 ÷1000、额是元；量换成份）。

    2026-12-03 用本机通达信核对：
    - 成交量是**无符号** 32 位整数（510300、159915 有的日子超过 21 亿份，按有符号读成负数）；
    - 超过 42.9 亿份装不下时，通达信改按「手」存（159915 从 2026-10-15 起），同一个文件里两种单位都有。
    所以逐日判断单位：「成交额 ÷ 成交量」按份、按手两种解释，取更接近当天最高最低价中点的那个（两者差 100 倍，不会混）；
    再核对最近 60 个交易日：九成以上要落在当天最低到最高价之间（容差 2%），否则报 invalid（文件格式和预想的不一样），不猜。"""
    if not path.exists():
        raise NotFound(f"通达信里没有 {symbol} 的日线（先在通达信里下载盘后数据）", SOURCE, path=str(path))
    try:
        raw = np.fromfile(path, dtype=DAY_DTYPE)
    except OSError as e:
        raise SourceFailed(f"读日线文件失败：{e}", SOURCE, path=str(path)) from e
    d = raw["date"].astype(np.int64)
    o, h, l, c = (raw[k].astype(np.float64) / FUND_PRICE_SCALE for k in ("open", "high", "low", "close"))
    ok = (d >= 19900101) & (d <= 21001231) & (o > 0) & (h > 0) & (l > 0) & (c > 0) & (h >= l)
    d, o, h, l, c = d[ok], o[ok], h[ok], l[ok], c[ok]
    vol = (raw["volume"][ok].astype(np.int64) & 0xFFFFFFFF).astype(np.float64)   # 无符号
    amt = raw["amount"][ok].astype(np.float64)
    order = np.argsort(d, kind="stable")
    d, o, h, l, c, vol, amt = (a[order] for a in (d, o, h, l, c, vol, amt))
    if d.size:
        last = np.ones(d.size, dtype=bool)
        last[:-1] = d[1:] != d[:-1]
        d, o, h, l, c, vol, amt = (a[last] for a in (d, o, h, l, c, vol, amt))
    if not d.size:
        raise NotFound(f"{symbol} 没有日线", SOURCE, path=str(path))
    traded = vol > 0
    mid = (h + l) / 2
    with np.errstate(divide="ignore", invalid="ignore"):
        as_shares = np.abs(np.log(amt / np.where(traded, vol, np.nan) / mid))
        as_lots = np.abs(np.log(amt / np.where(traded, vol * 100, np.nan) / mid))
    vol = np.where(traded & (as_lots < as_shares), vol * 100, vol)
    tail = slice(max(0, d.size - 60), d.size)
    t_ok = traded[tail]
    if t_ok.any():
        vw = amt[tail][t_ok] / vol[tail][t_ok]
        fit = float(((vw >= l[tail][t_ok] * 0.98) & (vw <= h[tail][t_ok] * 1.02)).mean())
        if fit < 0.9:
            raise DataError("invalid", f"{symbol} 的日线单位核对不上（成交额÷成交量不在最高最低价之间），不显示",
                            SOURCE, {"path": str(path), "fit": round(fit, 3)})
    t = np.array([datetime.combine(datetime.strptime(str(x), "%Y%m%d").date(), CLOSE_AT, BEIJING).timestamp()
                  for x in d], dtype=np.int64)
    return Bars(symbol, "1d", t, np.round(o, 3), np.round(h, 3), np.round(l, 3), np.round(c, 3), vol, amt)


def read_incon(path: Path) -> dict[str, dict[str, str]]:
    """incon.dat → {段名: {代码: 名称}}。"""
    out: dict[str, dict[str, str]] = {}
    sec = None
    for ln in path.read_bytes().decode("gbk", "replace").splitlines():
        ln = ln.strip()
        if ln.startswith("#"):
            sec = None if ln.startswith("######") else ln[1:]
            continue
        if sec and "|" in ln:
            k, v = ln.split("|", 1)
            out.setdefault(sec, {})[k.strip()] = v.strip()
    return out
TNF_HEADER, TNF_RECORD, TNF_NAME_AT, TNF_NAME_LEN = 50, 360, 31, 48
MARKETS = ("sh", "sz", "bj")
# 常驻指数（和平台 portfolio/schema.py 的 INDEX_NAMES 一致）
INDEX_NAMES = {"sh000001": "上证指数", "sz399001": "深证成指", "sh000300": "沪深300", "sh000905": "中证500",
               "sh000852": "中证1000", "sz399006": "创业板指", "sh000016": "上证50", "sh000688": "科创50"}


class TdxLocal:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    @property
    def vipdoc(self) -> Path:
        return self.root / "vipdoc"

    @property
    def hq_cache(self) -> Path:
        return self.root / "T0002" / "hq_cache"

    def check(self) -> dict:
        """首次启动向导用：这个目录能不能用、缺什么。"""
        lday = self.vipdoc / "sh" / "lday" / "sh000001.day"
        out = {"root": str(self.root), "vipdoc": lday.exists(), "gbbq": (self.hq_cache / "gbbq").exists(),
               "names": all((self.hq_cache / f"{m}s.tnf").exists() for m in ("sh", "sz")),
               "minute5": (self.vipdoc / "sh" / "fzline").is_dir()}
        if out["vipdoc"]:
            d = VipdocReader(self.vipdoc).daily("sh000001").date
            out["last_day"] = int(d[-1]) if d.size else None
        out["ok"] = bool(out["vipdoc"])
        return out

    def names(self) -> dict[str, str]:
        """{sh600519: 贵州茅台}；没有 tnf 文件的市场跳过；一个都读不到报错。"""
        out: dict[str, str] = {}
        for m in MARKETS:
            p = self.hq_cache / f"{m}s.tnf"
            if not p.exists():
                continue
            try:
                raw = p.read_bytes()
            except OSError as e:
                raise SourceFailed(f"读证券名称文件失败：{e}", SOURCE, path=str(p)) from e
            n = (len(raw) - TNF_HEADER) // TNF_RECORD
            for k in range(n):
                rec = raw[TNF_HEADER + k * TNF_RECORD: TNF_HEADER + (k + 1) * TNF_RECORD]
                code = rec[:6]
                if not code.isdigit():
                    continue
                # 通达信截断过长的名称时可能切在半个汉字上：去掉末尾解不出的半个字
                name = rec[TNF_NAME_AT:TNF_NAME_AT + TNF_NAME_LEN].split(b"\0", 1)[0].decode("gbk", "replace").rstrip("�").strip()
                if name:
                    out[m + code.decode("ascii")] = name
        if not out:
            raise NotFound("通达信目录里没有证券名称文件（T0002/hq_cache/shs.tnf 等）", SOURCE, path=str(self.hq_cache))
        return out

    def industries(self) -> dict[str, str]:
        """{sh600519: 食品饮料}；没有行业文件返回空（行业只是展示用，缺了不影响别的）。"""
        hy, inc = self.hq_cache / "tdxhy.cfg", self.root / "incon.dat"
        if not (hy.exists() and inc.exists()):
            return {}
        try:
            sections = read_incon(inc)
            lines = hy.read_bytes().decode("gbk", "replace").splitlines()
        except OSError:
            return {}
        rs, nh = sections.get("TDXRSHY", {}), sections.get("TDXNHY", {})
        out: dict[str, str] = {}
        for ln in lines:
            f = ln.split("|")
            if len(f) < 3 or f[0] not in HY_MARKET or not f[1].isdigit():
                continue
            x, t = (f[5].strip() if len(f) > 5 else ""), f[2].strip()
            name = rs.get(x[:3]) if x else None
            name = name or (nh.get(t[:3]) if t else None)
            if name:
                out[HY_MARKET[f[0]] + f[1]] = name
        return out

    def securities(self) -> list[dict]:
        """证券表：A 股（按代码规则）+ 场内基金（ETF、LOF、REITs）+ 8 个常驻指数。名称里带 ST 的标 is_st。"""
        names = self.names()
        ind = self.industries()
        rows = []
        for sym, name in names.items():
            if is_a_share(sym):
                rows.append({"symbol": sym, "code": sym[2:], "name": name, "kind": "stock",
                             "is_st": int("ST" in name.upper()), "industry": ind.get(sym, "")})
            elif is_fund(sym) and (self.vipdoc / sym[:2] / "lday" / f"{sym}.day").exists():   # 认购款、场外份额没有日线，不收
                rows.append({"symbol": sym, "code": sym[2:], "name": name, "kind": "fund", "is_st": 0, "industry": "基金"})
        for sym, name in INDEX_NAMES.items():
            rows.append({"symbol": sym, "code": sym[2:], "name": names.get(sym, name), "kind": "index", "is_st": 0})
        return rows
