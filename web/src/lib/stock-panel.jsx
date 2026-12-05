// 个股全景（界面改版 11-26，设计稿方案一）：任何地方点股票名，右侧滑出同一个面板，不离开当前页面就能往下看——
// 行情和近 60 日 K 线、关键数、我的持仓 / 观察状态、已装插件对这只的结论（持仓表、观察池的列）、AI 消息面要点。
// 用法：<StockLink s="sh600519" n="贵州茅台" />，或 openStock(symbol, name)。面板挂在外壳里，全站只有一个。
import { useEffect, useState } from 'preact/hooks'
import { authApi } from './auth.js'
import { loadData } from './billing.js'
import { fresh, useQuotes } from './quotes.js'
import { tdxJump } from './tdx.js'
import { ColumnGrid, ColumnNotice, usePluginColumns } from '../pages/plugin-columns.jsx'
import { Button, Empty, Skeleton, Tag, toast } from '../ui/index.jsx'

export function openStock(symbol, name) {
  window.dispatchEvent(new CustomEvent('atlas:stock', { detail: { symbol: symbol, name: name || '' } }))
}

// 股票名：点开个股全景（在行情软件内嵌页里同时切过去）
export function StockLink({ s, n, children }) {
  return <button type="button" class="stock-link" title={'看「' + (n || s) + '」的全景'}
    onClick={(e) => { e.preventDefault(); e.stopPropagation(); tdxJump(s); openStock(s, n) }}>{children || n || s}</button>
}

const n2 = (v, d) => (v == null || v !== v ? '--' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d }))
const pct = (v) => (v == null || v !== v ? '--' : (v > 0 ? '+' : '') + v.toFixed(2) + '%')
const tone = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : '')
const day = (t) => { const d = new Date(t * 1000 + 8 * 3600e3); return d.toISOString().slice(0, 10) }

// 近 60 日 K 线（只读小图）+ 20 日线
function MiniKline({ b }) {
  const n = b.close.length
  if (n < 2) return <Empty title="没有日线" />
  const W = 436, H = 170, step = W / n, bw = Math.max(2, step * 0.62)
  const hi = Math.max.apply(null, b.high), lo = Math.min.apply(null, b.low), r = (hi - lo) || 1
  const Y = (v) => 6 + (hi - v) / r * (H - 12)
  const ma = []
  for (let i = 0; i < n; i++) {
    if (i < 19) continue
    let s = 0
    for (let k = i - 19; k <= i; k++) s += b.close[k]
    ma.push((i * step + step / 2).toFixed(1) + ',' + Y(s / 20).toFixed(1))
  }
  return (
    <svg class="sp-kline" viewBox={'0 0 ' + W + ' ' + H} preserveAspectRatio="none" role="img" aria-label={'近 ' + n + ' 个交易日 K 线'}>
      {b.close.map((c, i) => {
        const o = b.open[i], up = c >= o, x = i * step + (step - bw) / 2
        const col = up ? 'var(--rise)' : 'var(--fall)'          // SVG 属性里不认 CSS 变量：颜色走 style
        return [<line x1={x + bw / 2} x2={x + bw / 2} y1={Y(b.high[i])} y2={Y(b.low[i])} style={{ stroke: col }} stroke-width="1" />,
          <rect x={x} y={Y(Math.max(o, c))} width={bw} height={Math.max(1, Math.abs(Y(o) - Y(c)))} style={{ fill: col }} />]
      })}
      {ma.length > 1 && <polyline points={ma.join(' ')} fill="none" style={{ stroke: 'var(--ma-1)' }} stroke-width="1.4" />}
    </svg>
  )
}

function Conclusions({ place, symbol, price }) {
  const pc = usePluginColumns(place, [symbol])
  if (!pc.ready) return <Skeleton height={80} />
  if (!pc.cols.length) return <Empty title="还没有给出结论的插件">装了给持仓、观察池加列的插件（买点诊断、缠论买卖点等），这里会显示它们对这只的结论。</Empty>
  return <div class="vs-2"><ColumnNotice cols={pc.cols} onConfirm={pc.confirm} setOption={pc.setOption} />
    <ColumnGrid cols={pc.cols} rows={pc.rows} symbol={symbol} price={price} /></div>
}

function News({ code }) {
  const [d, setD] = useState(null)
  useEffect(() => {
    setD(null)
    loadData('guhai-lab/news-ai', 'points', { codes: code, limit: 8 }).then((o) => setD(o ? { items: o.value.points || [] } : { items: [], cancelled: true }))
      .catch((e) => setD({ items: [], error: e }))
  }, [code])
  if (!d) return <Skeleton height={120} />
  if (d.error) return <Empty title={d.error.code === 'not_installed' || d.error.status === 404 ? '没装「实时要闻」' : '要点暂时取不到'}>{d.error.code === 'not_installed' || d.error.status === 404 ? '在插件市场装上「实时要闻」，这里会显示和这只股票有关的消息面要点。' : (d.error.message || '')}</Empty>
  if (!d.items.length) return <Empty title="近期没有和这只有关的要点">消息面要点由「实时要闻」的 AI 研判生成，点名这只股票的才显示在这里。</Empty>
  return <div class="sp-news">{d.items.map((p) => <div class="sp-news-i">
    <div class="row hs-2 small"><span class="tnum muted">{String(p.at || '').slice(5, 16)}</span>{p.level && <Tag tone={p.level === '重要' ? 'error' : 'warning'}>{p.level}</Tag>}
      {p.direction && <span class={p.direction === '利好' ? 'rise' : p.direction === '利空' ? 'fall' : 'muted'}>{p.direction}</span>}{p.category && <span class="muted">{p.category}</span>}</div>
    <div class="sp-news-t">{p.text}</div>
    {p.reason && <div class="small muted">{p.reason}</div>}
  </div>)}</div>
}

export function StockPanel({ me }) {
  const [cur, setCur] = useState(null)            // { symbol, name }
  const [tab, setTab] = useState('overview')
  const [info, setInfo] = useState(null)
  const [bars, setBars] = useState(null)
  const [mine, setMine] = useState(null)          // { holding, watch }
  useEffect(() => {
    const on = (e) => { setCur(e.detail); setTab('overview') }
    const key = (e) => { if (e.key === 'Escape') setCur(null) }
    window.addEventListener('atlas:stock', on)
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('atlas:stock', on); window.removeEventListener('keydown', key) }
  }, [])
  const sym = cur && cur.symbol
  const load = () => {
    if (!sym) return
    setInfo(null); setBars(null); setMine(null)
    authApi.get('/api/v1/securities/search?q=' + sym.slice(2)).then((o) => setInfo((o.items || []).filter((x) => x.symbol === sym)[0] || {})).catch(() => setInfo({}))
    authApi.get('/api/v1/bars/1d/' + sym + '?limit=60').then(setBars).catch((e) => setBars({ error: e }))
    if (me) {
      Promise.all([authApi.get('/api/v1/me/holdings').catch(() => ({ holdings: [] })), authApi.get('/api/v1/me/watchlist').catch(() => ({ items: [] }))])
        .then(([h, w]) => setMine({ holding: (h.holdings || []).filter((x) => x.symbol === sym)[0] || null, watch: (w.items || []).filter((x) => x.symbol === sym)[0] || null }))
    }
  }
  useEffect(load, [sym, me && me.id])
  const { quotes } = useQuotes(sym ? [sym] : [])
  if (!cur) return null
  const q = quotes[sym]
  const okQ = q && fresh(q)
  const b = bars && !bars.error ? bars : null
  const last = b && b.close.length ? b.close[b.close.length - 1] : null
  const price = okQ ? q.price : last
  const chg = okQ ? q.chg_pct : (b && b.close.length > 1 ? (last / b.close[b.close.length - 2] - 1) * 100 : null)
  const name = (info && info.name) || cur.name || sym
  const h = mine && mine.holding, w = mine && mine.watch
  const n20 = b && b.close.length > 20 ? (last / b.close[b.close.length - 21] - 1) * 100 : null
  const hi60 = b ? Math.max.apply(null, b.high) : null
  const amp = b && b.close.length > 1 ? (b.high[b.high.length - 1] - b.low[b.low.length - 1]) / b.close[b.close.length - 2] * 100 : null
  const amt = b && b.amount ? b.amount[b.amount.length - 1] : null
  const pnl = h && price != null ? (price - h.cost) * h.shares : null
  const held = h && h.buy_date ? Math.max(1, Math.round((Date.now() - Date.parse(h.buy_date)) / 86400e3)) : null
  const lowT = w && w.target_low, highT = w && w.target_high
  const posX = lowT != null && highT != null && highT > lowT && price != null ? Math.max(2, Math.min(98, (price - lowT) / (highT - lowT) * 100)) : null
  const place = h ? 'holdings' : w ? 'watchlist' : null
  const addWatch = () => authApi.post('/api/v1/me/watchlist', { symbol: sym, source: '个股全景' }).then(() => { toast('已加入观察池'); load() }).catch((e) => toast(e.message))
  const TABS = [['overview', '概览'], ['plugins', '插件结论'], ['news', '要闻']]
  return (
    <div class="sp-wrap" data-stock-panel={sym}>
      <div class="sp-scrim" onClick={() => setCur(null)} />
      <aside class="sp" role="dialog" aria-label={'个股全景：' + name}>
        <div class="sp-h">
          <div class="grow">
            <div class="small muted">个股全景 · <span class="tnum">{sym.slice(2)}</span>{info && info.industry ? ' · ' + info.industry : ''}{info && info.kind === 'index' ? ' · 指数' : ''}</div>
            <div class="sp-title"><b>{name}</b><span class={'tnum sp-price ' + tone(chg)}>{n2(price)}</span><span class={'tnum ' + tone(chg)}>{pct(chg)}</span>
              {!okQ && last != null && <span class="small muted">（收盘价）</span>}</div>
          </div>
          <button type="button" class="sp-x" aria-label="关闭" onClick={() => setCur(null)}>×</button>
        </div>
        <div class="tabs sp-tabs">{TABS.map((t) => <button type="button" class={tab === t[0] ? 'on' : ''} onClick={() => setTab(t[0])} data-sp-tab={t[0]}>{t[1]}</button>)}</div>
        <div class="sp-body">
          {tab === 'overview' && <div class="vs-4">
            <div>{!bars ? <Skeleton height={170} /> : bars.error ? <Empty title="取不到日线">{bars.error.message}</Empty> : <MiniKline b={b} />}
              <div class="row between small muted"><span>近 60 个交易日 · <b style={{ color: 'var(--ma-1)' }}>━</b> 20 日线{b && b.as_of ? ' · 截至 ' + b.as_of : ''}</span>
                <a href={'#/kline?symbol=' + sym + '&period=1d'} onClick={() => setCur(null)}>打开 K 线 →</a></div></div>
            <div class="sp-stats">
              <div><span>近 20 日</span><b class={'tnum ' + tone(n20)}>{pct(n20)}</b></div>
              <div><span>距 60 日高点</span><b class="tnum">{hi60 && price ? pct((price / hi60 - 1) * 100) : '--'}</b></div>
              <div><span>振幅</span><b class="tnum">{amp == null ? '--' : amp.toFixed(2) + '%'}</b></div>
              <div><span>成交额</span><b class="tnum">{amt == null ? '--' : (amt / 1e8).toFixed(1) + ' 亿'}</b></div>
            </div>
            {me && <div class="sp-box">
              <div class="sec-label dom-trade"><i />{h ? '我的持仓' : w ? '我的观察池' : '还没关注'}</div>
              {!mine ? <Skeleton height={40} /> : h ? <div class="vs-1" style={{ marginTop: 8 }}>
                <div class="row between small"><span>成本 <b class="tnum">{n2(h.cost, 3)}</b> · {n2(h.shares, 0)} 股{held ? ' · 持有 ' + held + ' 天' : ''}</span>
                  <b class={'tnum ' + tone(pnl)}>{pnl == null ? '--' : (pnl > 0 ? '+' : '') + n2(pnl, 0)} {price && h.cost ? pct((price / h.cost - 1) * 100) : ''}</b></div>
                <a class="small" href={'#/holding-log?symbol=' + sym} onClick={() => setCur(null)}>这只的台账 →</a></div>
              : w ? <div class="vs-1" style={{ marginTop: 8 }}>
                <div class="small">来源 <Tag>{w.source || '手动'}</Tag>{w.note ? ' · ' + w.note : ''}</div>
                {posX != null && <div><div class="dbar sp-range"><span style={{ left: 0, width: '100%', background: 'linear-gradient(90deg, var(--fall-bg), var(--surface-3) 50%, var(--rise-bg))' }} /><i style={{ left: posX + '%' }} /></div>
                  <div class="row between small muted tnum"><span>目标下沿 {n2(lowT)}</span><span>目标上沿 {n2(highT)}</span></div></div>}
              </div>
              : <div class="row between" style={{ marginTop: 8 }}><span class="small muted">加入观察池后，可以设目标价、看各插件的结论。</span><Button size="sm" onClick={addWatch}>加入观察池</Button></div>}
            </div>}
          </div>}
          {tab === 'plugins' && (place ? <Conclusions place={place} symbol={sym} price={price} />
            : <Empty title="加入持仓或观察池后显示">插件的结论按持仓表、观察池的列来算，加入后这里就有。<div style={{ marginTop: 10 }}>{me && <Button size="sm" onClick={addWatch}>加入观察池</Button>}</div></Empty>)}
          {tab === 'news' && <News code={sym.slice(2)} />}
        </div>
        <div class="sp-f">
          <a class="btn primary" href={'#/kline?symbol=' + sym + '&period=1d'} onClick={() => setCur(null)}>打开 K 线</a>
          <a class="btn" href={'#/p/guhai-lab/research/company?symbol=' + sym} onClick={() => setCur(null)}>公司研究</a>
          {me && mine && !h && !w && <Button onClick={addWatch}>加入观察池</Button>}
        </div>
      </aside>
    </div>
  )
}
