// 开源版加的（O4 第 2 批）：拷自平台 pages/book-view.jsx；接口改成本地网关转发的 /api/v1/signals/works/{id}/book、…/sub（股海星图市场 /signals/v1）。
// 策略账本（需求文档 10.9；2026-11-29 用户定）：每个交易日 14:30 按固定价格先卖后买、当天成交，100 万虚拟资金。
// BookView：一本账（开账以来收益、当天 14:30 的调仓、持仓、最近成交）；WorkBook：作品页上的统一账本 + 盘中推送订阅。
import { useEffect, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { pts } from '../lib/billing.js'
import { StockLink } from '../lib/stock-panel.jsx'
import { Card, ErrorState, Skeleton, Sparkline, Tag } from '../ui/index.jsx'
import { SubControl } from './sub-switch.jsx'

const REASON = { sell_signal: '卖出条件', max_hold: '持有到期', stop_loss: '止损', take_profit: '止盈', rank_exit: '跌出前名', delisted: '退市', signal: '买入条件' }
export const ymd = (d) => (d ? String(d).slice(0, 4) + '-' + String(d).slice(4, 6) + '-' + String(d).slice(6, 8) : '--')
const pct = (v) => (v == null || v !== v ? '--' : (v > 0 ? '+' : '') + (v * 100).toFixed(1) + '%')
const tone = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : '')
const nm = (x) => (x.name ? x.name + ' ' : '') + x.symbol.slice(2)
const money = (v) => (v == null ? '--' : Math.round(v).toLocaleString('zh-CN'))
export const RULE = '每个交易日 14:30 按当时的价格模拟：先看持仓要不要卖（止盈、止损、持有到期、卖出条件），卖完再看有没有能买的，当天成交；'
  + '14:30 涨停的买不进、顺次买下一只，跌停或停牌的卖不出、第二天 14:30 接着卖。100 万虚拟资金、含佣金印花税和滑点，不连券商，不构成投资建议。'

// 仓位：占 14:30 总资产的比例（2026-12-02 用户要：买入写金额和仓位，持仓表加市值、仓位）
const share = (v, eq) => (v == null || !eq ? '--' : (v / eq * 100).toFixed(1) + '%')

function Trades({ list, eq, hold }) {
  const mv = {}                                           // 仓位按 14:30 市值（成交价含滑点，金额写实际成交额）
  for (const h of hold || []) if (h.price != null) mv[h.symbol] = h.price * h.shares
  const sells = list.filter((t) => t.side === 'S'), buys = list.filter((t) => t.side === 'B')
  if (!sells.length && !buys.length) return <div class="small muted">今天不调仓</div>
  return (
    <div class="grid cols-2" data-book-trades>
      <div><b class="small">卖出</b>{sells.length ? <div class="small">{sells.map((t) => <div><StockLink s={t.symbol} n={nm(t)} /> {t.price.toFixed(2)} × {t.shares} ＝ {money(t.price * t.shares)}（{REASON[t.reason] || t.reason}）</div>)}</div> : <div class="small muted">没有</div>}</div>
      <div><b class="small">买入</b>{buys.length ? <div class="small">{buys.map((t) => <div data-book-buy><StockLink s={t.symbol} n={nm(t)} /> {t.price.toFixed(2)} × {t.shares} ＝ {money(t.price * t.shares)}{eq ? '（仓位 ' + share(mv[t.symbol] != null ? mv[t.symbol] : t.price * t.shares, eq) + '）' : ''}</div>)}</div> : <div class="small muted">没有</div>}</div>
    </div>
  )
}

export function BookView({ book, slots, maxHold }) {
  const [mine, setMine] = useState(false)                 // 最近成交：只看我订阅以后的
  if (!book) return <div class="small muted">还没有开账。</div>
  const t = book.today
  const curve = (book.curve || []).map((x) => x.equity)
  const history = book.level === 'history'                 // 会员（没订阅）：只有已经卖出的历史，当前持仓订阅后才能看（2026-11-30）
  const pre = t && t.holdings ? t.holdings.filter((x) => x.before_sub) : []
  const trades = (book.trades || []).filter((x) => !mine || !book.since || x.day >= book.since)
  return (
    <div class="vs-3" data-book={book.id}>
      <div class="row wrap hs-3" style={{ alignItems: 'center' }}>
        <span class="small">开账 {ymd(book.started_on)} · 已推进 {book.days} 个交易日 · 开账以来 <b class={tone(book['return'])}>{pct(book['return'])}</b></span>
        {curve.length > 1 && <Sparkline data={curve} width={160} height={32} area />}
        {!book.active && <Tag>已停账</Tag>}
      </div>
      {book.error && <div class="notice warning small">{book.error}</div>}
      {book.hidden_today && <div class="small muted">今天的卖出 15:00 以后可以看；订阅了盘中推送的 14:40 前就能收到全部调仓。</div>}
      {pre.length > 0 && <div class="notice small" data-book-align>对齐持仓：你 {ymd(book.since)} 开始订阅，账本里有 {pre.length} 只是订阅前买入的（下表标「订阅前买入」）。
        可以按现价补上；也可以不补，只跟之后的新买入——这几只卖出后{maxHold ? '（最长持有 ' + maxHold + ' 个交易日）' : ''}你的持仓就和账本一致。它们卖出时，推送里会注明「订阅前买入，没跟可以忽略」。</div>}
      {t === undefined ? null : !t ? <div class="small muted">还没有调仓记录：开账日起每个交易日 14:40 推进一次（14:30 以后开启的从下一个交易日起）。</div> : (
        <div class="vs-2">
          <div class="row wrap hs-2" style={{ alignItems: 'center' }}><b>{ymd(t.day)} 14:30 调仓</b>
            <Tag outline>{t.source === 'intraday' ? '盘中 14:40 推进' : '收盘后补算'}</Tag>
            <span class="small muted">现金 {money(t.cash)}{t.equity_1430 && !history ? ' · 总仓位 ' + share(t.equity_1430 - t.cash, t.equity_1430) : ''} · 14:30 净值 {money(t.equity_1430)}{t.equity_close != null ? ' · 收盘净值 ' + money(t.equity_close) : ''} · 当天买入条件成立 {t.candidates} 只</span></div>
          {t.note && <div class="small muted">{t.note}</div>}
          <Trades list={t.trades || []} eq={t.equity_1430} hold={t.holdings} />
          {history ? <div class="notice small" data-book-history>{t.hidden_buys ? '今天买入 ' + t.hidden_buys + ' 只、' : ''}当前持仓 {book.open_count} 只{slots ? '（最多 ' + slots + ' 只）' : ''}：订阅盘中推送后可以看（会员也要订阅）。会员能看的是已经卖出的历史交易。</div>
          : <div class="tbl-wrap"><table class="tbl" data-book-holdings><thead><tr><th>持仓（{(t.holdings || []).length}{slots ? ' / ' + slots : ''}）</th><th class="num">股数</th><th class="num">成本</th><th class="num">14:30 价</th><th class="num">市值</th><th class="num">仓位</th><th class="num">盈亏</th><th class="num">持有</th></tr></thead>
            <tbody>{(t.holdings || []).map((x) => <tr><td><StockLink s={x.symbol} n={nm(x)} />{x.blocked ? <Tag tone="warning">明天 14:30 接着卖</Tag> : null}{x.before_sub ? <Tag outline>订阅前买入</Tag> : book.since && x.bought_on ? <Tag tone="success">订阅后买入</Tag> : null}</td>
              <td class="num">{x.shares}</td><td class="num">{x.cost.toFixed(2)}</td><td class="num">{x.price == null ? '--' : x.price.toFixed(2)}</td><td class="num">{x.price == null ? '--' : money(x.price * x.shares)}</td>
              <td class="num">{x.price == null ? '--' : share(x.price * x.shares, t.equity_1430)}</td>
              <td class={'num ' + tone(x.pnl_pct)}>{x.pnl_pct == null ? '--' : (x.pnl_pct > 0 ? '+' : '') + x.pnl_pct + '%'}</td><td class="num">{x.days} 天</td></tr>)}</tbody></table></div>}
        </div>)}
      {(book.trades || []).length > 0 && <details><summary class="small">{history ? '已经卖出的历史成交' : '最近的成交'}（{book.trades.length} 笔）</summary>
        {book.since && !history ? <label class="small" style={{ display: 'inline-flex', gap: 4, margin: '6px 0' }}><input type="checkbox" checked={mine} onChange={(e) => setMine(e.currentTarget.checked)} data-book-mine />只看我订阅以后（{ymd(book.since)} 起）</label> : null}
        <div class="tbl-wrap" style={{ maxHeight: 320, overflow: 'auto' }}><table class="tbl" data-book-history><thead><tr><th>日期</th><th>股票</th><th>方向</th><th class="num">价格</th><th class="num">股数</th><th>原因</th></tr></thead>
          <tbody>{trades.map((x) => <tr><td class="tnum small">{ymd(x.day)}</td><td><StockLink s={x.symbol} n={nm(x)} /></td><td>{x.side === 'B' ? '买' : '卖'}</td>
            <td class="num">{x.price.toFixed(2)}</td><td class="num">{x.shares}</td><td class="small">{REASON[x.reason] || x.reason}</td></tr>)}</tbody></table></div></details>}
      <div class="small muted">{RULE}</div>
    </div>
  )
}

// 作品页：统一账本（所有人同一份）+ 订阅开关（盘中推送，单独按天付积分，会员也要付；积分全部给作者；2026-12-01 改成一个开关，见 sub-switch.jsx）
export function WorkBook({ wid, name, slots, mine }) {
  const [d, setD] = useState(null)
  const [error, setError] = useState(null)
  const [st, setSt] = useState(null)
  const [stErr, setStErr] = useState('')
  const load = () => authApi.get('/api/v1/signals/works/' + wid + '/book').then((o) => { setD(o); setError(null) }).catch(setError)
  const loadSt = () => authApi.get('/api/v1/signals/works/' + wid + '/sub').then((o) => { setSt(o); setStErr('') }).catch((e) => { setSt(null); setStErr(e.message) })
  useEffect(() => { load(); loadSt() }, [wid])
  if (error) return <Card title="策略账本"><ErrorState error={error} onRetry={load} /></Card>
  if (!d) return <Card title="策略账本"><Skeleton height={120} /></Card>
  const it = d.intraday || {}
  return (
    <Card title="策略账本" sub="所有人看到的是同一本模拟账" data-work-book={wid}>
      <div class="vs-3">
        <div class="sub-box" data-intraday>
          <div class="row wrap hs-2" style={{ alignItems: 'center' }}><b>订阅盘中推送</b>
            {st ? <SubControl st={st} onChanged={(r) => { setSt(r); load() }} /> : <span class="small muted">{stErr || '…'}</span>}
            {st && !st.author && !st.until && st.price && st.price.per_day.length ? <span class="small muted">{st.price.per_day.map((o) => o.days + ' 天 ' + pts(o.points) + ' 积分').join('、')}</span> : null}</div>
          <div class="small muted" data-intraday-note>{mine ? '你自己上架的策略：打开后每个交易日 14:40 前推给你，不收费。'
            : '打开后每个交易日 14:40 前把当天 14:30 的调仓推给你，赶得上收盘前跟着操作；当前持仓、最新调仓也只有订阅后能看。会员也要单独订阅（会员权益不含），会员不订阅能免费看已经卖出的历史交易。'}</div>
        </div>
        {d.book && (d.can_view || it.live) ? <BookView book={d.book} slots={slots} maxHold={d.max_hold} />
          : d.book ? <div class="small">开账 {ymd(d.book.started_on)} · 已推进 {d.book.days} 个交易日 · 开账以来 <b class={tone(d.book['return'])}>{pct(d.book['return'])}</b>
            <div class="small muted">历史交易：会员免费看；当前持仓和最新调仓：订阅盘中推送后可以看（会员也要订阅）。</div></div>
            : <div class="small muted">上架后的第一个交易日 14:30 开账。</div>}
      </div>
    </Card>
  )
}
