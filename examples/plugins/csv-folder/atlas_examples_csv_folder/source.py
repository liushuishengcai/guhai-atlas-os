"""CSV 文件夹（示例数据源）：从用户指定的文件夹读 CSV。

文件夹里的文件（UTF-8，Excel 存的带 BOM 也行；第一行是表头）：
- 日线：<代码>.csv，例如 sh600519.csv、sh000001.csv：date,open,high,low,close,volume,amount
  date 写 2025-01-02 或 20250102；volume 按股、amount 按元；不复权；按日期升序。要有上证指数 sh000001（建库时交易日历按它）；
- 5 分钟线（可选）：5m/<代码>.csv：time,open,high,low,close,volume,amount，time 写「2025-01-02 09:35」（收线时刻，北京时间）；
- 证券表（可选）：securities.csv：symbol,name,kind,industry,list_date（kind 写 stock / index / fund，可以空着让框架按代码判断）。

数据源约定（ctx.params["what"]）：universe / daily / minute / securities，见插件开发者文档「数据源」一节。
有问题的行不跳过、不补零：这只整只报错（{"error": 原因}），框架不用它，原因记在同步结果里。
"""
from __future__ import annotations

import csv
from pathlib import Path

DAILY_COLS = ("date", "open", "high", "low", "close", "volume", "amount")
MINUTE_COLS = ("time", "open", "high", "low", "close", "volume", "amount")


class BadFile(Exception):
    pass


def folder(ctx) -> Path:
    raw = str(ctx.settings.get("dir") or "").strip().strip('"')
    if not raw:
        raise RuntimeError("还没填 CSV 所在文件夹：到「本机设置 · 数据源插件」里填")
    d = Path(raw)
    if not d.is_dir():
        raise RuntimeError(f"文件夹不存在：{raw}")
    return d


def read_table(path: Path, cols: tuple[str, ...]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        head = [h.strip().lower() for h in rd.fieldnames or []]
        miss = [c for c in cols if c not in head]
        if miss:
            raise BadFile(f"{path.name} 缺列：{'、'.join(miss)}")
        rows = []
        for n, r in enumerate(rd, start=2):
            r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
            if any(r.get(c, "") == "" for c in cols):
                raise BadFile(f"{path.name} 第 {n} 行有空值（缺的那天整行删掉，不要留空）")
            rows.append(r)
    return rows


def _num(v: str, path: Path) -> float:
    try:
        return float(v.replace(",", ""))
    except ValueError:
        raise BadFile(f"{path.name} 里有不是数字的值：{v}") from None


def _day(v: str) -> int:
    return int(v.replace("-", "").replace("/", "")[:8])


def daily(path: Path, start: int) -> dict:
    out: dict = {c: [] for c in DAILY_COLS}
    for r in read_table(path, DAILY_COLS):
        d = _day(r["date"])
        if d < start:
            continue
        out["date"].append(d)
        for c in DAILY_COLS[1:]:
            out[c].append(_num(r[c], path))
    return out


def minute(path: Path, count: int) -> dict:
    rows = read_table(path, MINUTE_COLS)[-count:]
    out: dict = {c: [] for c in MINUTE_COLS}
    for r in rows:
        out["time"].append(r["time"])
        for c in MINUTE_COLS[1:]:
            out[c].append(_num(r[c], path))
    return out


def securities(d: Path) -> list[dict]:
    f = d / "securities.csv"
    if f.is_file():
        out = []
        for r in read_table(f, ("symbol", "name")):
            it = {"symbol": r["symbol"].lower(), "name": r["name"]}
            if r.get("kind"):
                it["kind"] = r["kind"]
            if r.get("industry"):
                it["industry"] = r["industry"]
            if r.get("list_date"):
                it["list_date"] = _day(r["list_date"])
            out.append(it)
        return out
    # 没有证券表：只给代码，名称先用代码（框架会如实显示）
    return [{"symbol": s, "name": s.upper()} for s in universe(d)]


def universe(d: Path) -> list[str]:
    return sorted(p.stem.lower() for p in d.glob("*.csv") if p.stem.lower() != "securities")


def fetch(ctx):
    what = ctx.params["what"]
    d = folder(ctx)
    if what == "universe":
        return universe(d)
    if what == "daily":
        start = int(ctx.params.get("start") or 0)
        out = {}
        for s in ctx.params["symbols"]:
            f = d / f"{s}.csv"
            if not f.is_file():
                continue                                  # 没有这只：不给
            try:
                out[s] = daily(f, start)
            except BadFile as e:
                out[s] = {"error": str(e)}
        return out
    if what == "minute":
        f = d / "5m" / f"{ctx.params['symbol']}.csv"
        if not f.is_file():
            raise RuntimeError(f"没有 {ctx.params['symbol']} 的 5 分钟线（5m 子文件夹里放 {ctx.params['symbol']}.csv）")
        try:
            return minute(f, int(ctx.params.get("count") or 2000))
        except BadFile as e:
            raise RuntimeError(str(e)) from None
    if what == "securities":
        try:
            return securities(d)
        except BadFile as e:
            raise RuntimeError(str(e)) from None
    raise RuntimeError(f"这个数据源不提供 {what}")
