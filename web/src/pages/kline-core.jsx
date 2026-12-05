// K 线页和通达信模式共用的部分：周期与指标选项、偏好、取数、建图、最后一根实时合成、读数栏（副图读数画在图里，见 kline.js 的 _subLabel）。
// 正式 K 线页（chart.jsx）和通达信轻量入口（tdx-main.jsx）都用它，保证两边看到的数值、口径完全一样。
import { useEffect, useRef, useState } from 'preact/hooks'
import { KChart, dayOf, timeLabel } from '../chart/kline.js'
import { getJSON } from '../lib/api.js'
import { BARS_DEF, barsOk, chartOpts, normalizeInd } from '../lib/chart-settings.js'
import { fresh, priceDigits } from '../lib/quotes.js'
import { Change, Skeleton, Tag } from '../ui/index.jsx'

export const PERIODS = [{ value: '5m', label: '5分' }, { value: '30m', label: '30分' }, { value: '1d', label: '日' }, { value: '1w', label: '周' }, { value: '1mo', label: '月' }, { value: '1q', label: '季' }]
export const SUBS = [['vol', '成交量'], ['macd', 'MACD'], ['kdj', 'KDJ'], ['rsi', 'RSI']]
export const ADJUSTS = [{ value: 'qfq', label: '前复权' }, { value: 'none', label: '不复权' }]
export const MAS = [5, 10, 20, 60, 170]
export const INDEX = [['sh000001', '上证指数'], ['sz399001', '深证成指'], ['sz399006', '创业板指'], ['sh000300', '沪深300'], ['sh000905', '中证500'], ['sh000852', '中证1000'], ['sh000016', '上证50'], ['sh000688', '科创50']]
export const MINUTE = { '5m': 1, '30m': 1 }
export const fmt = (v, d) => (v === null || v === undefined || v !== v ? '--' : Number(v).toFixed(d == null ? 2 : d))
export const vol = (v) => (v == null ? '--' : v >= 1e8 ? (v / 1e8).toFixed(2) + '亿' : v >= 1e4 ? (v / 1e4).toFixed(1) + '万' : String(Math.round(v)))
// 成交量按「手」显示：K 线的成交量一律是「股」（个股、指数、盘中报价同一口径），÷100 换成手，例如「454万手」
export const volHands = (v) => (v == null || v !== v ? '--' : vol(v / 100) + '手')
// 加载根数（设置里的 bars，或临时的 'all' 全部）→ 接口的 limit
export const barsLimit = (bars) => (bars === 'all' ? 'all' : String(barsOk(bars) ? bars : BARS_DEF))

// 图表偏好（周期、复权、常用指标）：K 线页和通达信模式都按账号存，见 lib/chart-settings.js

// 日线类周期：把最新报价并进最后一根（报价日期比最后一根新就新起一根）。返回 { bar, pending, label, replace }
export function mergeQuote(base, q, period) {
  if (!base || !q || !fresh(q) || !base.t.length) return null
  const qt = Math.floor(new Date(q.source_at).getTime() / 1000)
  const qd = dayOf(qt)
  const n = base.t.length, lastDay = dayOf(base.t[n - 1])
  if (qd < lastDay) return null
  const settled = q.phase === 'closed'
  const label = settled ? '待定稿' : '未完成'
  const t = Math.floor(Date.UTC(Math.floor(qd / 10000), Math.floor(qd / 100) % 100 - 1, qd % 100, 7, 0) / 1000)   // 北京 15:00
  if (period === '1d') {
    if (qd === lastDay) return null                     // 面板库里已经有这一天的正式日线
    return { bar: { t: t, open: q.open, high: q.high, low: q.low, close: q.price, volume: q.volume, amount: q.amount }, pending: true, label: label }
  }
  // 周、月、季：报价这天是否落在最后一组里
  const sameGroup = (a, b) => {
    const da = new Date(Date.UTC(Math.floor(a / 10000), Math.floor(a / 100) % 100 - 1, a % 100))
    const db = new Date(Date.UTC(Math.floor(b / 10000), Math.floor(b / 100) % 100 - 1, b % 100))
    if (period === '1mo') return da.getUTCFullYear() === db.getUTCFullYear() && da.getUTCMonth() === db.getUTCMonth()
    if (period === '1q') return da.getUTCFullYear() === db.getUTCFullYear() && Math.floor(da.getUTCMonth() / 3) === Math.floor(db.getUTCMonth() / 3)
    const monday = (d) => d.getTime() - ((d.getUTCDay() + 6) % 7) * 864e5
    return monday(da) === monday(db)
  }
  if (qd === lastDay) return null
  if (sameGroup(lastDay, qd)) {
    const i = n - 1
    return { bar: { t: t, open: base.open[i], high: Math.max(base.high[i], q.high), low: Math.min(base.low[i], q.low), close: q.price,
      volume: base.volume[i] + q.volume, amount: base.amount[i] + q.amount }, pending: true, label: label, replace: true }
  }
  return { bar: { t: t, open: q.open, high: q.high, low: q.low, close: q.price, volume: q.volume, amount: q.amount }, pending: true, label: label }
}

// 接口返回 → 图表数据（未收线那根接在最后）
function toState(r) {
  // symbol：图表和读数栏按它定价格位数（开源版加的）
  const d = { symbol: r.symbol, t: r.t.slice(), open: r.open.slice(), high: r.high.slice(), low: r.low.slice(), close: r.close.slice(), volume: r.volume.slice(), amount: r.amount.slice() }
  if (r.forming) { ['t', 'open', 'high', 'low', 'close', 'volume', 'amount'].forEach((k, j) => d[k].push(r.forming[j])); d.pending = true }
  if (!r.last_complete) d.pending = true
  const base = { t: r.t.slice(), open: r.open.slice(), high: r.high.slice(), low: r.low.slice(), close: r.close.slice(), volume: r.volume.slice(), amount: r.amount.slice() }
  return { data: d, base: base, meta: r, pendingLabel: r.forming ? '未收线' : !r.last_complete ? '未走完' : '' }
}

// 取数 + 建图 + 最后一根实时合成。bars：加载根数（数字，或 'all' 全部）。initial：已经拿到的 K 线（通达信模式的启动接口带回来的），第一次就用它，不再取。
// ind：常用指标设置（lib/chart-settings.js 的格式，K 线页和通达信模式用）；不给就按旧写法的 main（均线/布林/无）、subs。
// 返回 { state, hover, chart, live, values, opts }
export function useKline(o) {
  const { host, symbol, period, adjust, q, initial, onError } = o
  const limit = barsLimit(o.bars)
  const copts = chartOpts(o.ind || normalizeInd(null, { main: o.main || 'ma', subs: o.subs || ['vol', 'macd'] }))
  const optsKey = JSON.stringify(copts)
  const subs = copts.subs
  const [state, setState] = useState(() => (initial ? toState(initial) : { loading: true }))
  const [hover, setHover] = useState(-1)
  const [, setTick] = useState(0)
  const [live, setLive] = useState(null)
  const chart = useRef(null)
  const base = useRef(state.base || null)
  const used = useRef(!!initial)
  const qRef = useRef(q)
  qRef.current = q

  // 取数（分钟线盘中每 15 秒刷新）
  useEffect(() => {
    let alive = true
    let timer = 0
    const load = (first) => {
      if (first) setState({ loading: true })
      getJSON('/api/v1/bars/' + period + '/' + symbol + '?limit=' + limit + '&adjust=' + adjust).then((r) => {
        if (!alive) return
        const st = toState(r)
        base.current = st.base
        setState(st)
      }).catch((e) => { if (alive && first) { setState({ error: e }); if (onError) onError(e) } }).then(() => document.documentElement.setAttribute('data-ready', '1'))
    }
    const fromBoot = used.current            // 第一次用调用方给的 initial（调用方保证它和当前参数对得上）
    used.current = false
    if (!fromBoot) load(true)
    if (MINUTE[period]) timer = setInterval(() => { const x = qRef.current; if (x && (x.phase === 'live' || x.phase === 'auction')) load(false) }, 15000)
    return () => { alive = false; clearInterval(timer) }
  }, [symbol, period, adjust, limit])

  useEffect(() => {
    if (!state.data || !host.current) return
    if (!chart.current) { chart.current = new KChart(host.current, Object.assign({ volMa: true, period: period }, copts)); chart.current.onHover = setHover }
    chart.current.setOptions(Object.assign({ period: period }, copts))
    chart.current.setData(state.data)
    setTick((x) => x + 1)                  // 指标算好了：重新渲染读数栏
    const re = () => chart.current && chart.current.redraw()
    window.addEventListener('atlas:prefs', re)
    return () => window.removeEventListener('atlas:prefs', re)
  }, [state.data])
  // 指标或参数变了：按新参数重算（setOptions 里 _compute）
  useEffect(() => { if (chart.current) { chart.current.setOptions(copts); setTick((x) => x + 1) } }, [optsKey])
  useEffect(() => () => { if (chart.current) { chart.current.destroy(); chart.current = null } }, [])

  // 日线类周期：报价并进最后一根
  const replaced = useRef(false)          // 周、月、季：第一次替换最后一组，之后按同一时刻更新
  useEffect(() => { replaced.current = false }, [state.data])
  useEffect(() => {
    if (!chart.current || !state.data || MINUTE[period]) { setLive(null); return }
    const m = mergeQuote(base.current, q, period)
    if (!m) { setLive(null); return }
    chart.current.updateLast(m.bar, true, m.replace && !replaced.current)
    replaced.current = true
    setLive(m.label)
  }, [q && q.price, q && q.source_at, state.data])

  const d = state.data
  const i = d ? (hover >= 0 ? hover : d.close.length - 1) : -1
  const values = chart.current && i >= 0 ? chart.current.valuesAt(i) : { ma: {}, maC: {}, sub: {}, subC: {} }
  return { state: state, hover: hover, chart: chart, live: live, index: i, values: values, opts: copts }
}

// 读数栏：鼠标（手指长按）所在那根的开高低收、涨跌幅、成交量、均线
export function Readout({ k, period }) {
  const d = k.state.data, i = k.index, vals = k.values
  if (!d) return <div class="row wrap hs-3 small kline-readout"><Skeleton width={360} /></div>
  const pc = i > 0 ? d.close[i - 1] : null
  const isLast = i === d.close.length - 1
  const dg = priceDigits(d.symbol)          // 基金价格到厘（开源版加的）
  return (
    <div class="row wrap hs-3 small kline-readout">
      <span class="tnum muted">{timeLabel(d.t[i], period, true)}</span>
      <span class="tnum">开 {fmt(d.open[i], dg)}</span><span class="tnum">高 {fmt(d.high[i], dg)}</span>
      <span class="tnum">低 {fmt(d.low[i], dg)}</span><span class="tnum">收 {fmt(d.close[i], dg)}</span>
      <Change pct={pc ? (d.close[i] / pc - 1) * 100 : null} /><span class="tnum" data-readout-vol>量 {volHands(d.volume[i])}</span>
      {isLast && (k.live || (d.pending && k.state.pendingLabel)) ? <Tag tone="warning">{k.live || k.state.pendingLabel}</Tag> : null}
      {Object.keys(vals.ma).map((n, j) => <span class="legend tnum"><i style={{ background: (vals.maC && vals.maC[n]) || 'var(--ma-' + (j % 5 + 1) + ')' }} />{n} {fmt(vals.ma[n], dg)}</span>)}
    </div>
  )
}
