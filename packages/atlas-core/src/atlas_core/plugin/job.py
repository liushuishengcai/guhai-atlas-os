"""插件定时任务（需求文档 7.1 `job`、7.4）：例如每天收盘后的全市场计算。

清单写法：
    provides:
      job: [{ id: build, entry: 模块:函数, schedule: "16:40", after: daily_data, trading_days_only: true, timeout: 3600,
              workers: 4 }]
平台调度进程按时（且 after 那个平台任务当天已成功）起一个低优先级子进程运行 entry(JobContext) → 摘要字典。
- ctx.market：全市场数据（只读，见 MarketData）；
- ctx.work_dir：插件自己的工作目录（缓存、推进器存档放这里，平台不动）；其中 state/ 子目录平台每天备份
  （放重算不回来的状态，例如 AI 研判结果），其余工作文件不备份；
- ctx.out_dir：这次的产出先写到这里；任务成功后平台整体换成「当前产出」（原子替换），失败的不发布；
- 其他插件（清单 products 声明、且 requires 里依赖它）计算时从 ctx.products[插件 id] 拿到当前产出的目录（只读）。

一天多个时刻（schedule 写一组 HH:MM）：每个时刻独立一轮，ctx.params["round"] 是这一轮的时刻；过了 window 分钟没跑上的不补。
定频（schedule: {every: 分钟, from, to}）：同样每个时刻一轮（一天最多 288 轮），适合「每 5 分钟看一下要不要做」的任务；
这一轮没有新结果时返回 {"unchanged": true}，平台保留现有产出（不发布这次的空目录）。
按清单声明开放的平台服务（没声明的调用抛 PermissionError）：
- ctx.audience()：任务面向的用户（audience: installed）——装了这个插件、有使用权、同意了授权的在用账号，
  每人 {user_id, options（这个用户对插件的设置）, holdings（声明了 read:holdings 才有）}；
- ctx.notify(用户, 标题, 正文行, footer=, url=, dedup=, tag=, symbol=)：发站内消息（要 notify 权限，只能发给 audience 里的用户；
  同一去重键只发一次；signal 类插件平台自动附风险提示）；tag 是 1～4 个字的类别（如「卖点」「买点」「计划」），
  今日总览「今天要处理」按它标签和排序；消息只涉及一只股票时给 symbol（如 sh600519），界面出「看个股」；
  返回消息 id，重复或超限返回 None；
- ctx.bars(代码, 周期, 根数)：前复权 K 线（周期要写在 job.inputs 里；只给已收线的）；
- ctx.column("插件 id#列 id", 代码, 参数, user=用户)：依赖插件的列（job.columns 声明），和持仓页、观察池看到的是同一份结果；
  给了 user（本轮 audience 里的）就按这个用户对那个插件的设置算，且要他有那个插件的使用权；
- audience 里每人另有 watchlist（声明了 read:watchlist：观察池的股票和买卖条件）、account（read:holdings 或 read:watchlist：总资产、现金）；
- ctx.quotes(代码列表)：实时报价（要 read:quotes 权限）：{代码: {price, prev_close, open, high, low, volume, amount, chg_pct,
  bid/ask（五档 [价, 股]）, name, phase（live/auction/break/closed）, source_at, age_seconds…} | {"error": {code, message}}}，
  一次最多 200 只；过期、取不到的给错误，不拿旧价冒充；
- ctx.storage(用户)：插件私有存储（要 storage 权限；只能是本轮 audience 里的用户）：get / put / delete / keys / usage，
  每个用户有配额；按用户的数据函数（user: true）里 ctx.storage 就是发请求的用户的；
- ctx.ai(messages, purpose=…, user=用户)：替 audience 里的某个用户调 AI（按他的密钥模式；用户点的一轮按平台规则收算力费，定时的不收）；
- 用户自己点「运行」（清单 on_demand）：平台只给这个用户跑一轮，ctx.params 里 trigger=manual、user=用户 id；
- ctx.knowledge：平台知识库（要 read:knowledge 权限，只读）：scan() 列出图谱文件和 wiki 下的 Markdown、read_text(路径) 读正文、
  read_image(路径) 读 raw/assets 或 wiki 下的图片；原始资料不开放；没配置知识库目录时 available() 为假；
- ctx.pool：平台的公共股票池（要 write:public_pool 权限，经审核）：members()、add(rows, day)（来源记为本插件的种子）、
  touch(代码列表, day)（刷新最近命中日）、remove(代码, 原因, 价格)；每次加入、移出都记进股票池日志（操作者是插件 id）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol


class MarketData(Protocol):
    """全市场日线（平台面板库）。日期是 yyyymmdd 整数。"""

    def trading_days(self, start: int = 0) -> list[int]: ...
    def symbols(self) -> list[str]: ...
    def raw_daily(self, symbol: str, start: int = 0) -> dict | None:
        """不复权日线：{'d': [日期], 'o','h','l','c'（元，到分）, 'v'（股）, 'amt'（元）}；没有返回 None。"""
    def dividend_events(self, symbol: str) -> list[tuple]:
        """除权除息：[(日期, 每 10 股派现, 配股价, 每 10 股送转, 每 10 股配股)]。"""
    def share_changes(self, symbol: str) -> list[tuple]:
        """股本变动：[(日期, 变动后流通股本, 变动后总股本)]（万股）。"""
    def st_symbols(self) -> set | None:
        """现在名称带 ST 或「退」的股票；不知道返回 None。"""
    def minute_day(self) -> int | None:
        """全市场 30 分钟线算到了哪一天（yyyymmdd）；还没有返回 None。"""
    def minute(self, symbol: str, period: str = "30m", adjust: str = "qfq", limit: int = 2000) -> dict | None:
        """全市场 30 分钟线（只有 30m）：{t（收盘时刻秒数）, open, high, low, close, volume, amount}，默认前复权。"""
    def names(self) -> dict:
        """{代码: 证券简称}（最新证券快照）；没有快照给空字典。"""
    def industries(self) -> dict:
        """{代码: 所属行业}（最新证券快照的研究行业，和行业板块同一套名称；没有的不给）。"""
    def sectors(self, day: int | None = None) -> dict | None:
        """板块（行业 881、概念 880）的目录和成分，取 day（yyyymmdd，默认最新）当天或之前最近的一份每日快照：
        {'day', 'boards': {代码: {name, kind: industry|concept|region|style}}, 'members': {代码: [股票代码]}}；没有返回 None。"""
    def valuation(self, code: str, price: float | None = None) -> dict:
        """一只股票（6 位代码）的估值事实：{facts: {pe_ttm, pb, pe_percentile_5y, pb_percentile_5y, net_profit_yoy, revenue_yoy,
        roe, dividend_yield, industry, gaps…}, text: 一行估值材料}；price 给了按现价重算。取不到的写明缺哪项。"""
    def fundamental(self, code: str, name: str = "", refresh: bool = False) -> dict:
        """一只股票（6 位代码）的公司基本面研究资料和程序定级：{collected, ready, risk（红黄灯 level、level_reasons、checks…）, sheet（体检表）}；
        资料按股票缓存 12 小时。取不到时抛 ValueError（说明原因）。一只要取几十秒，按需用。"""
    def risk_check(self, code: str, name: str = "") -> dict:
        """程序版排雷体检：{level（高/中/低或 None）, reasons, report_date, checked_day, error}；同一只当天只体检一次。"""
    def research_rows(self, dataset: str, code: str = "", params: dict | None = None, max_age: int = 3600) -> dict:
        """研究资料按需查询（白名单数据集：earnings_forecast 业绩预告、extra_company_business 主营构成、management_interactions
        互动问答、announcements 正式公告……）：{rows, fetched_at, served_from, stale}；max_age 秒内用缓存。取不到抛异常。"""
    def financials(self, code: str, max_age: int = 43200) -> dict:
        """财务三表（合并报表约 7 年各期）：{state, periods: [{report_date, publication_date, has_items, v}], ...}；按股票缓存。"""
    def news_search(self, keywords: list[str], days: int = 14, limit: int = 30) -> list[dict]:
        """近 days 天（≤14）标题或正文前 400 字提到任一关键词的快讯，新的在前：[{event_id, at, title, content, importance}]。"""
    def overseas_quote(self, market: str, code: str) -> dict:
        """美股（us，ticker）/ 港股（hk，代码）一只个股的实时报价（本币）；没取到抛 ValueError。"""
    def index_history(self, symbol: str, start: int = 0) -> dict | None:
        """常驻指数（上证指数、沪深300、创业板指等）从上市起的全部日线（不复权，键和 raw_daily 一样）；没有返回 None。"""
    def board_daily(self, code: str, start: int = 0) -> dict | None:
        """板块指数日线（最近约三年；和 raw_daily 同样的键，指数不复权）；没有返回 None。"""
    def longhu(self, day: int | None = None, exact: bool = False) -> dict | None:
        """龙虎榜每日快照（收盘后取）：day（yyyymmdd，默认最新）当天或之前最近的一份（exact 时只要当天）：
        {'day', 'fetched_at', 'detail': [来源原样的上榜明细], 'inst': [机构买卖统计]}；没有返回 None。"""


@dataclass
class JobContext:
    now: datetime
    run_date: str                                  # 这次算的是哪个交易日（YYYY-MM-DD，平台给）
    plugin_id: str
    plugin_version: str
    market: Any
    work_dir: Path
    out_dir: Path
    calendar: Any = None
    workers: int = 1
    params: dict = field(default_factory=dict)
    log: Any = None
    products: dict = field(default_factory=dict)  # 清单 job.products 声明的插件产出目录（只读）
    feeds: dict = field(default_factory=dict)     # 清单 job.feeds 声明的盘面数据项（全市场快照、涨跌停明细、板块行情……），没有的是 None
    use: Any = None                     # use(插件, 数据函数, 参数) → 依赖插件的数据函数结果（清单 uses_data 声明过的）
    ai: Any = None                      # ai(messages, purpose=…) → 模型回复（清单声明 ai:invoke 权限的插件才有）
    screen: Any = None                  # screen("插件 id#选股器 id", 参数) → {day, total, hits}（清单 job.screeners 声明过的；不含 ST）
    services: Any = None                           # 平台给的服务（见模块说明），测试里可以换成假的
    knowledge: Any = None               # 平台知识库（只读；声明 read:knowledge 才有）：available() / reason() / scan() / read_text(路径) / read_image(路径) / stat(路径)

    def _svc(self):
        if self.services is None:
            raise PermissionError("这个任务没有平台服务（清单没声明 audience / inputs / columns）")
        return self.services

    def audience(self) -> list[dict]:
        return self._svc().audience()

    def notify(self, user_id: int, title: str, lines=(), *, footer: str = "", url: str | None = None,
               dedup: str | None = None, tag: str | None = None, symbol: str | None = None):
        return self._svc().notify(user_id, title, lines, footer=footer, url=url, dedup=dedup, tag=tag, symbol=symbol)

    def bars(self, symbol: str, period: str, limit: int = 2000):
        return self._svc().bars(symbol, period, limit)

    def column(self, ref: str, symbol: str, params: dict | None = None, user: int | None = None):
        if user is None:
            return self._svc().column(ref, symbol, params or {})
        return self._svc().column(ref, symbol, params or {}, user=user)

    def quotes(self, symbols) -> dict:
        return self._svc().quotes(list(symbols))

    def storage(self, user_id: int):
        return self._svc().storage(user_id)

    @property
    def pool(self):
        return self._svc().pool()

    def info(self, msg: str) -> None:
        if self.log is not None:
            self.log.info(msg)
