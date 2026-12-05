// 开源版加的（O4 第 2 批）：拷自平台 pages/record-view.jsx；接口改成本地网关转发的 /api/v1/signals/works/{id}/record。
// 策略战绩（需求文档 10.9；2026-11-29 用户定）：从回测起点到今天不断档的交易记录——
// 回测段（开账那一版，跑到开账前一天）+ 上架后的实盘账本（每天 14:30 的实际调仓），写清上架后的收益。每天 19:30 整理。
import { useEffect, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { StockLink } from '../lib/stock-panel.jsx'
import { Card, ErrorState, Skeleton, Sparkline, Table, Tabs, Tag } from '../ui/index.jsx'
import { ymd } from './book-view.jsx'

const REASON = { sell_signal: '卖出条件', max_hold: '持有到期', stop_loss: '止损', take_profit: '止盈', rank_exit: '跌出前名', delisted: '退市', signal: '买入条件' }
const pct = (v) => (v == null || v !== v ? '--' : (v > 0 ? '+' : '') + (v * 100).toFixed(1) + '%')
const tone = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : '')
const px = (v) => (v == null ? '--' : Number(v).toFixed(2))
const nm = (x) => (x.name ? x.name + ' ' : '') + x.symbol.slice(2)

function cols(holdLabel) {
  return [
    { key: 'symbol', title: '股票', width: 120, render: (t) => <StockLink s={t.symbol} n={nm(t)} /> },
    { key: 'buy_date', title: '买入', render: (t) => <span class="tnum">{ymd(t.buy_date)}</span> },
    { key: 'buy_px', title: '买入价', num: true, render: (t) => px(t.buy_px) },
    { key: 'sell_date', title: '卖出', sortValue: (t) => t.sell_date || 99999999, render: (t) => (t.sell_date ? <span class="tnum">{ymd(t.sell_date)}</span> : <Tag outline>{holdLabel}</Tag>) },
    { key: 'sell_px', title: '卖出价', num: true, render: (t) => px(t.sell_px) },
    { key: 'shares', title: '股数', num: true },
    { key: 'buy_amount', title: '买入金额', num: true, render: (t) => money(t.buy_amount != null ? t.buy_amount : t.buy_px == null ? null : t.buy_px * t.shares) },
    { key: 'sell_amount', title: '卖出金额', num: true, sortValue: (t) => (t.sell_amount == null ? -1 : t.sell_amount), render: (t) => money(t.sell_amount) },
    { key: 'pnl_amount', title: '盈亏', num: true, sortValue: (t) => (t.pnl_amount != null ? t.pnl_amount : t.float_amount != null ? t.float_amount : t.pnl_pct == null ? -1e15 : t.pnl_pct),
      render: (t) => (t.pnl_pct == null && t.float_pct != null ? <Float t={t} />
        : <span class={tone(t.pnl_pct)}>{t.pnl_amount != null ? signMoney(t.pnl_amount) + ' ' : ''}{t.pnl_pct == null ? '--' : '(' + (t.pnl_pct > 0 ? '+' : '') + t.pnl_pct + '%)'}</span>) },
    { key: 'equity_after', title: '卖出后总资产', num: true, sortValue: (t) => (t.equity_after == null ? -1 : t.equity_after), render: (t) => money(t.equity_after) },
    { key: 'hold_days', title: '持有', num: true, render: (t) => (t.hold_days == null ? '--' : t.hold_days + ' 天') },
    { key: 'reason', title: '卖出原因', sortable: false, render: (t) => (t.reason === 'holding' ? '' : REASON[t.reason] || t.reason) },
  ]
}

// 还拿着的：按最新价（收盘后是收盘价）算的浮动盈亏，没卖出不算进胜率（2026-12-02 用户要）
const Float = ({ t }) => <span class={tone(t.float_pct)} title={'按 ' + px(t.last_px) + ' 算的浮动盈亏，卖出后才算这一笔的盈亏'} data-record-float>
  浮动 {signMoney(t.float_amount)} ({(t.float_pct > 0 ? '+' : '') + t.float_pct}%)</span>

const money = (v) => (v == null || v !== v ? '--' : Math.round(v).toLocaleString('zh-CN'))
const signMoney = (v) => (v == null || v !== v ? '--' : (v > 0 ? '+' : '') + Math.round(v).toLocaleString('zh-CN'))

const Tiles = ({ items }) => <div class="grid cols-4 bt-tiles">{items.map((t) => <div class="bt-tile"><div class="label">{t[0]}</div><div class={'value tnum ' + (t[2] || '')}>{t[1]}</div></div>)}</div>

function LiveHead({ lv }) {
  const hs = lv.bench_return || {}
  const tiles = [['上架后收益', pct(lv['return']), tone(lv['return'])], ['同期沪深300', pct(hs['沪深300']), tone(hs['沪深300'])],
    ['超额（对沪深300）', pct(lv.excess), tone(lv.excess)], ['最大回撤', pct(lv.max_drawdown), 'fall'],
    ['同期中证1000', pct(hs['中证1000']), tone(hs['中证1000'])], ['已平仓', lv.closed + ' 笔'],
    ['胜率', lv.win_rate == null ? '--' : (lv.win_rate * 100).toFixed(1) + '%'], ['推进交易日', lv.days + ' 天']]
  return (
    <div class="vs-2" data-record-live>
      <div class="small">上架后（实盘账本）：{ymd(lv.started_on)} 开账、100 万虚拟资金，截至 {ymd(lv.through)}{lv.final ? '收盘' : ' 14:30'}，
        净值 <b class="tnum">{Math.round(lv.equity).toLocaleString('zh-CN')}</b>，开账以来 <b class={tone(lv['return'])}>{pct(lv['return'])}</b>
        {lv.versions && lv.versions.length > 1 ? '（用过第 ' + lv.versions.join('、') + ' 版）' : ''}</div>
      <Tiles items={tiles} />
      <div class="small muted">同期指数从开账前一个交易日（{ymd(lv.base_day)}）收盘起算；{lv.close_filled ? lv.close_filled + ' 天是盘中没算成、收盘后按 14:30 的数据补算的；' : ''}盈亏不含佣金印花税，净值含。</div>
    </div>
  )
}

function BacktestHead({ bt }) {
  const s = bt.summary || {}
  return (
    <div class="small" data-record-backtest>回测段（上架前，第 {bt.version} 版，按平台标准回测口径）：{ymd(bt.start)} ～ {ymd(bt.end)}，
      总收益 <b class={tone(s.total_return)}>{pct(s.total_return)}</b> · 年化 <span class={tone(s.annual_return)}>{pct(s.annual_return)}</span> ·
      最大回撤 <span class="fall">{pct(s.max_drawdown)}</span> · {bt.trades_total} 笔</div>
  )
}

export function WorkRecord({ wid }) {
  const [d, setD] = useState(null)
  const [error, setError] = useState(null)
  const [tab, setTab] = useState('live')
  const [bt, setBt] = useState(null)
  const [btErr, setBtErr] = useState(null)
  const load = () => authApi.get('/api/v1/signals/works/' + wid + '/record').then((o) => { setD(o); setError(null) }).catch(setError)
  useEffect(load, [wid])
  const loadBt = () => authApi.get('/api/v1/signals/works/' + wid + '/record?seg=backtest').then((o) => { setBt(o.backtest ? o.backtest.trades || [] : []); setBtErr(null) }).catch(setBtErr)
  useEffect(() => { if (tab === 'backtest' && bt == null && d && d.can_view) loadBt() }, [tab, d])
  const sub = '上线即列出回测以来的交易记录，之后每天 19:30 按实盘调仓补上'
  if (error) return <Card title="策略战绩" sub={sub}><ErrorState error={error} onRetry={load} /></Card>
  if (!d) return <Card title="策略战绩" sub={sub}><Skeleton height={120} /></Card>
  if (!d.ready) return <Card title="策略战绩" sub={sub} data-work-record={wid}><div class="small muted">审核通过后马上开始整理从回测起点到今天的交易记录，通常几分钟内完成，稍后刷新；之后每天 19:30 按策略账本的实际调仓补上。</div></Card>
  const lv = d.live, b = d.backtest
  const curve = lv && lv.curve ? lv.curve.map((x) => x.equity) : []
  return (
    <Card title="策略战绩" sub={sub} data-work-record={wid}>
      <div class="vs-3">
        {lv ? <LiveHead lv={lv} /> : <div class="small muted">还没开账：上架后的第一个交易日 14:30 开账，之后这里写上架后的收益。</div>}
        {curve.length > 1 && <div class="row hs-2" style={{ alignItems: 'center' }}><span class="small muted">上架后净值</span><Sparkline data={curve} width={240} height={40} area /></div>}
        {b && <BacktestHead bt={b} />}
        {d.error && <div class="notice warning small">{d.error}</div>}
        {!d.can_view ? <div class="notice small" data-record-locked>历史交易记录（已经卖出的，含金额）：会员免费看。当前持仓、最新调仓和 14:40 前的盘中推送：要在上面「策略账本」里订阅盘中推送，会员也要订阅；非会员订阅后历史记录也能看。</div> : (
          <div class="vs-2">
            <Tabs value={tab} onChange={setTab} items={[{ value: 'live', label: '上架后（实盘）' + (lv ? ' ' + lv.trips.length + ' 笔' : '') },
              { value: 'backtest', label: '回测期' + (b ? ' ' + b.trades_total + ' 笔' : '') }]} />
            {tab === 'live' ? (!lv ? <div class="small muted">还没开账。</div> : (
              <div class="vs-2">
                {!d.live_access && <div class="notice small" data-record-history>会员看的是历史交易（已经卖出的）{lv.open_hidden ? '；当前还拿着的 ' + lv.open_hidden + ' 只' : '；当前持仓'}和最新调仓，订阅盘中推送后才能看（会员也要订阅）。</div>}
                {lv.holdings && lv.holdings.length > 0 && <div class="small">当前持仓 {lv.holdings.length} 只：{lv.holdings.map((h) => nm(h) + (h.pnl_pct == null ? '' : '（' + (h.pnl_pct > 0 ? '+' : '') + h.pnl_pct + '%' + (h.weight_pct == null ? '' : '，仓位 ' + h.weight_pct + '%') + '）')).join('、')}；现金 {Math.round(lv.cash || 0).toLocaleString('zh-CN')}</div>}
                {lv.trips.length ? <Table columns={cols('持有中')} rows={lv.trips} height={420} /> : <div class="small muted">开账以来还没有成交。</div>}
              </div>))
              : btErr ? <ErrorState error={btErr} onRetry={loadBt} /> : bt == null ? <Skeleton height={120} /> : (
                <div class="vs-2">
                  {b && b.trades_total > b.listed && <div class="small muted">共 {b.trades_total} 笔，列出最近的 {b.listed} 笔。</div>}
                  {!d.live_access && b && b.open_hidden ? <div class="small muted">回测段最后还拿着的 {b.open_hidden} 只没有列出：订阅盘中推送后可以看。</div> : null}
                  <Table columns={cols('上架时持有')} rows={bt} height={420} />
                  <div class="small muted">「上架时持有」是回测段到开账前一天还拿着的，没有带进实盘账本（实盘从空仓 100 万开账）。</div>
                </div>)}
          </div>)}
        <div class="small muted">盈亏是这一笔的买卖差价（含分红送转，不含佣金印花税）；实盘还拿着的写「浮动」，按截至那天的价格（收盘后是收盘价）算，卖出后才计入已平仓和胜率；卖出后总资产是卖出那天收盘后整个账户（现金 + 持仓）的资产，含费用。回测段用当天的全天日线出信号，实盘用 14:30 定格的日线，尾盘半小时的变化会让两段有差别；{b && b.exec && b.exec.px_from ? ymd(b.exec.px_from) + ' 以前的回测成交价用收盘价代替；' : ''}虚拟资金模拟，不连券商，不构成投资建议。</div>
      </div>
    </Card>
  )
}
