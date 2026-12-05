// K 线图（Canvas 2D，无第三方库，Chromium 81 可用）。
// 主图：蜡烛 + 均线或布林带 + 缠论图层（笔、线段、中枢）；副图：成交量、MACD、KDJ、RSI（可选多个）。
// 滚轮缩放、拖动平移、十字光标；最后一根可以实时更新（updateLast），未完成的画成空心并标注。
// 配色全部取自设计令牌（readTheme），切换主题、涨跌色后调用 redraw() 即可。
// 数据：{ t:[秒], open, high, low, close, volume, amount, date?:[YYYYMMDD], pending?: 最后一根未完成 }
import * as IND from './indicators.js'
import * as G from './gesture.js'
import { localPoint } from './fullscreen.js'
import { drawFormula, formulaRange, formulaValues, outColor } from './formula-draw.js'
import { priceDigits } from '../lib/quotes.js'

export function readTheme(el) {
  const s = getComputedStyle(el || document.documentElement)
  const v = (k) => s.getPropertyValue(k).trim()
  return {
    bg: v('--chart-bg'), grid: v('--chart-grid'), axis: v('--chart-axis'), cross: v('--chart-cross'),
    rise: v('--rise'), fall: v('--fall'), text: v('--text-2'), text3: v('--text-3'), font: v('--font'),
    ma: [v('--ma-1'), v('--ma-2'), v('--ma-3'), v('--ma-4'), v('--ma-5') || v('--ma-3'), v('--ma-6') || v('--ma-1')],
    stroke: v('--chan-stroke'), segment: v('--chan-segment'), center: v('--chan-center'), centerLine: v('--chan-center-line'),
  }
}

const ymd = (iso) => Number(iso.slice(0, 4) + iso.slice(5, 7) + iso.slice(8, 10))
const bj = (t) => new Date((t + 8 * 3600) * 1000)
const p2 = (n) => ('0' + n).slice(-2)
export function dayOf(t) { const d = bj(t); return d.getUTCFullYear() * 10000 + (d.getUTCMonth() + 1) * 100 + d.getUTCDate() }
export function timeLabel(t, period, full) {
  const d = bj(t)
  const day = d.getUTCFullYear() + '-' + p2(d.getUTCMonth() + 1) + '-' + p2(d.getUTCDate())
  if (period === '5m' || period === '30m') return (full ? day : p2(d.getUTCMonth() + 1) + '-' + p2(d.getUTCDate())) + ' ' + p2(d.getUTCHours()) + ':' + p2(d.getUTCMinutes())
  if (!full) return period === '1q' ? day.slice(0, 4) : day.slice(0, 7)
  return day
}

// 副图标题条里的数：成交量按「手」（万、亿），其余两位小数
const fmtHands = (v) => { const x = v / 100; return Math.abs(x) >= 1e8 ? (x / 1e8).toFixed(2) + '亿' : Math.abs(x) >= 1e4 ? (x / 1e4).toFixed(1) + '万' : String(Math.round(x)) }
const SUB_GAP = 20          // 副图上方的标题条高度（写指标名和十字线所在那根的数值，像通达信那样；以前写在图下面的一行）
const fmtAxis = (v) => Math.abs(v) >= 1e4 ? (v / 1e4).toFixed(1) + '万' : v.toFixed(Math.abs(v) >= 100 ? 0 : 2)

export const SUB_TITLES = { vol: '成交量', macd: 'MACD(12,26,9)', kdj: 'KDJ(9,3,3)', rsi: 'RSI(6,12,24)' }
// 指标参数的默认值（和 indicators.js、atlas_core 的 standard.py 同口径）
export const PARAM_DEFAULTS = { boll: [20, 2], vol: [5, 10], macd: [12, 26, 9], kdj: [9, 3, 3], rsi: [6, 12, 24] }
// 副图标题带参数，例如「MACD(12,26,9)」；成交量不写参数
export function subTitle(name, params) {
  const p = (params && params[name]) || PARAM_DEFAULTS[name]
  return name === 'vol' ? SUB_TITLES.vol : SUB_TITLES[name] ? name.toUpperCase() + '(' + p.join(',') + ')' : name
}

// opts：
//   main：'ma' | 'boll' | 'none'（旧写法，三选一）；showMa / showBoll 写了就以它们为准（可以同时画均线和布林）
//   mas：均线周期，数字或 { n, c, color }（c 是配色序号，对应 --ma-(c+1)，不写按顺序；color 是用户选的颜色，写了就用它）
//   params：{ boll: [n, k], vol: [均量线1, 均量线2]（0 不画）, macd: [快, 慢, 信号], kdj: [n, m1, m2], rsi: [n1, n2, n3] }
export class KChart {
  constructor(host, opts) {
    this.host = host
    this.opts = Object.assign({ mas: [5, 10, 20, 60], main: 'ma', subs: ['vol'], volMa: false, period: '1d', minBars: 20, maxBars: 1000, params: null }, opts || {})
    if (this.opts.volume === false) this.opts.subs = []
    this.canvas = document.createElement('canvas')
    host.appendChild(this.canvas)
    this.ctx = this.canvas.getContext('2d')
    this.data = null
    this.layers = null
    this.formulas = []                                    // 用户公式（我的指标）的计算结果
    this.view = { end: 0, count: 120 }
    this.hover = -1
    this.cursorY = null                                  // 十字线横线的高度（容器内纵坐标，跟着鼠标、手指走）；null＝落在这根的收盘价（键盘移动时）
    this.onHover = null
    this._bind()
    host.__kchart = this                                  // 界面测试从容器取图表（看视图、十字线）
    this._ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => this.redraw()) : null
    if (this._ro) this._ro.observe(host); else window.addEventListener('resize', () => this.redraw())
  }

  setOptions(o) { Object.assign(this.opts, o); if (this.data) this._compute(); this.redraw() }

  setData(d) {
    if (!d.t) d.t = d.date.map((x) => Date.UTC(Math.floor(x / 10000), Math.floor(x / 100) % 100 - 1, x % 100, 7, 0) / 1000)   // 北京时间 15:00
    if (!d.date) d.date = d.t.map(dayOf)
    this.data = d
    this.digits = priceDigits(d.symbol)          // 场内基金到厘（开源版加的）
    this.idx = {}
    d.date.forEach((x, i) => { this.idx[x] = i })
    this._compute()
    this.view = { end: d.close.length, count: Math.min(d.close.length, this._fitCount()) }
    this.redraw()
  }

  // 实时更新最后一根（同一时刻或 replace 时替换，否则追加）；视图原本贴着右端就继续贴着
  updateLast(bar, pending, replace) {
    const d = this.data
    if (!d) return
    const n = d.t.length
    const atEnd = this.view.end === n
    const i = n && (replace || d.t[n - 1] === bar.t) ? n - 1 : n
    ;['t', 'open', 'high', 'low', 'close', 'volume', 'amount'].forEach((k) => { d[k][i] = bar[k] })
    d.date[i] = dayOf(bar.t)
    d.pending = !!pending
    if (i === n) { this.idx[d.date[i]] = i; if (atEnd) this.view.end = n + 1 }
    this._compute()
    this.redraw()
  }

  _params() { return Object.assign({}, PARAM_DEFAULTS, this.opts.params || {}) }
  _show() {
    const o = this.opts
    return { ma: o.showMa != null ? !!o.showMa : o.main === 'ma', boll: o.showBoll != null ? !!o.showBoll : o.main === 'boll' }
  }

  _compute() {
    const d = this.data, o = this.opts, P = this._params(), show = this._show()
    // 均线：[{ n, c, v }]，c 是配色序号（读数栏按它取同一个颜色）
    this.mas = show.ma ? (o.mas || []).map((m, k) => (typeof m === 'number' ? { n: m, c: k } : { n: m.n, c: m.c == null ? k : m.c, color: m.color || null }))
      .map((m) => ({ n: m.n, c: m.c, color: m.color || null, v: IND.ma(d.close, m.n) })) : []
    this.boll = show.boll ? IND.boll(d.close, P.boll[0], P.boll[1]) : null
    this.ind = {}
    if (o.subs.indexOf('vol') >= 0 && o.volMa) this.ind.vol = P.vol.map((n, k) => ({ n: n, c: k })).filter((x) => x.n > 0).map((x) => ({ n: x.n, c: x.c, v: IND.ma(d.volume, x.n) }))
    if (o.subs.indexOf('macd') >= 0) this.ind.macd = IND.macd(d.close, P.macd[0], P.macd[1], P.macd[2])
    if (o.subs.indexOf('kdj') >= 0) this.ind.kdj = IND.kdj(d.high, d.low, d.close, P.kdj[0], P.kdj[1], P.kdj[2])
    if (o.subs.indexOf('rsi') >= 0) this.ind.rsi = P.rsi.map((n) => ({ n: n, v: IND.rsi(d.close, n) }))
  }

  // 某一根上各指标的值（给页面的读数栏用）。maC：主图各读数的配色序号（和图上的线同色）
  valuesAt(i) {
    const out = { ma: {}, maC: {}, sub: {}, subC: {} }
    if (!this.data || i < 0) return out
    this.mas.forEach((m) => { out.ma['MA' + m.n] = m.v[i]; out.maC['MA' + m.n] = m.color || 'var(--ma-' + (m.c % 6 + 1) + ')' })
    if (this.boll) {
      out.ma.MID = this.boll.mid[i]; out.ma.UPPER = this.boll.upper[i]; out.ma.LOWER = this.boll.lower[i]
      const bc = this.mas.length ? ['var(--text-2)', 'var(--text-3)', 'var(--text-3)'] : ['var(--ma-1)', 'var(--ma-2)', 'var(--ma-3)']
      out.maC.MID = bc[0]; out.maC.UPPER = bc[1]; out.maC.LOWER = bc[2]
    }
    if (this.ind.vol) { out.sub.vol = {}; out.subC.vol = {}; this.ind.vol.forEach((x) => { out.sub.vol['MA' + x.n] = x.v[i]; out.subC.vol['MA' + x.n] = 'var(--ma-' + (x.c + 1) + ')' }) }
    if (this.ind.macd) out.sub.macd = { DIF: this.ind.macd.dif[i], DEA: this.ind.macd.dea[i], MACD: this.ind.macd.macd[i] }
    if (this.ind.kdj) out.sub.kdj = { K: this.ind.kdj.k[i], D: this.ind.kdj.d[i], J: this.ind.kdj.j[i] }
    if (this.ind.rsi) { out.sub.rsi = {}; this.ind.rsi.forEach((x) => { out.sub.rsi['RSI' + x.n] = x.v[i] }) }
    out.f = {}
    for (const f of this.formulas) out.f[f.id] = formulaValues(f, i)
    return out
  }

  setLayers(facts) { this.layers = facts; this.redraw() }

  // 我的指标：[{ id, name, pane: 'main'|'sub', outputs, drawings }]（服务器按图上这段 K 线算好的结果，按根对齐）
  setFormulas(list) { this.formulas = list || []; this.redraw() }
  _subs() { return this.opts.subs.concat(this.formulas.filter((f) => f.pane === 'sub').map((f) => 'f:' + f.id)) }

  // 插件图层（需求文档 7.3、7.9）：插件前端把结果翻译成的绘图元素，平台统一画。
  // [{ id,
  //    lines:   [{ t0, p0, t1, p1, color, width, dash, alpha, text }]  dash：true 短虚线、'dash' 随线宽放大的虚线、'dot' 圆点线；text 写在右端上方
  //    boxes:   [{ t0, t1, lo, hi, fill, stroke, width, dash, text, textColor, textOut }]   text 写在框内左上（框太窄不写；textOut 时写到框外上方）
  //    bands:   [{ t0, t1, color, alpha, text, info }]                  主图顶部的一条窄带（例如阶段），悬停时列出 info
  //    areas:   [{ t0, t1, color, alpha, text, info }]                  铺满主图的底色（在蜡烛下面，从窄带下方开始），悬停列出 info
  //    mas:     [{ n, color, alpha }]                                   按收盘价画的均线（主图已画同周期均线的不再画）
  //    markers: [{ t, p, pos: 'above'|'below', shape: 'triangle'|'circle'|'rect'|'diamond', point: 'up'|'down', color, hollow, alpha, size,
  //               text, alwaysText, prio, order, group, info: [标题, 说明…] }],
  //    markerLayout: { stack, labelLatest } }]
  // 时间可以是 ISO 字符串或 Unix 秒，按「第一根收盘时刻不早于它」的那根 K 线对齐（日线的日期、分钟线的时刻都能对上）；
  // 早于加载的第一根的（下标 -1）：框、线从画面左边外面画进来，不写字，标记不画。
  // 标记统一排布（照旧系统 chart-markers.js）：锚在这根 K 线的最高价（above）或最低价（below）外侧，同一根同一侧依次往外错开，
  // order 小的贴近 K 线（没写用 prio）；stack：同一组、同一根、同一侧只画 prio 最小的一个，旁边写「+N」，其余悬停时列出；
  // labelLatest：每组只给最近 N 个标记写字（alwaysText 的总写）。三角在 below 时朝上、在 above 时朝下。
  setOverlays(list) { this.overlays = list || []; this._ti = null; this.redraw() }

  _tIndex(x) {
    const d = this.data
    if (!d || x == null) return null
    if (!this._ti || this._ti.data !== d) this._ti = { data: d, m: new Map() }
    const hit = this._ti.m.get(x)
    if (hit !== undefined) return hit
    const ts = typeof x === 'number' ? x : Date.parse(x.length === 10 ? x + 'T00:00:00+08:00' : x) / 1000
    let out = null
    // 比第一根还早一整根以上（在加载的 K 线之前）：返回 -1。否则会都对到第一根上——框、标记的字全挤在最左边
    const gap = d.t.length > 1 ? d.t[1] - d.t[0] : 86400
    if (ts === ts && ts < d.t[0] - gap) out = -1
    else if (ts === ts && ts <= d.t[d.t.length - 1]) {
      let lo = 0, hi = d.t.length - 1
      while (lo < hi) { const m = (lo + hi) >> 1; if (d.t[m] < ts) lo = m + 1; else hi = m }
      out = lo
    }
    this._ti.m.set(x, out)
    return out
  }

  // 排好的标记（含被合并进「+N」的），按 K 线下标分组；悬停明细和画图共用
  _layoutMarkers() {
    const d = this.data
    if (this._ml && this._ml.data === d && this._ml.ovs === this.overlays) return this._ml
    const items = []
    ;(this.overlays || []).forEach((ov, oi) => {
      for (const m of ov.markers || []) {
        const i = this._tIndex(m.t)
        if (i == null || i < 0) continue
        const group = (m.group || ov.id || '') + ''
        items.push({ m: m, ov: ov, i: i, group: group, key: oi + '|' + group + '|' + i + (m.pos === 'above' ? '+' : '-'),
          prio: m.prio == null ? 50 : m.prio, order: m.order == null ? (m.prio == null ? 50 : m.prio) : m.order,
          seq: items.length, stacked: [], text: false })
      }
    })
    const shown = []
    const byKey = new Map()
    for (const it of items) { const l = byKey.get(it.key); if (l) l.push(it); else byKey.set(it.key, [it]) }
    byKey.forEach((list) => {
      const stack = list[0].ov.markerLayout && list[0].ov.markerLayout.stack
      if (!stack || list.length < 2) { list.forEach((it) => shown.push(it)); return }
      list.sort((a, b) => a.prio - b.prio || a.seq - b.seq)
      list[0].stacked = list.slice(1)
      shown.push(list[0])
    })
    // 写字：每组最近 N 个（新的在前；同一根按 prio）
    const groups = new Map()
    for (const it of shown) {
      const n = it.ov.markerLayout && it.ov.markerLayout.labelLatest
      if (!it.m.text) continue
      if (n == null || it.m.alwaysText) { it.text = true; if (n == null) continue }
      const g = groups.get(it.group) || { n: n, list: [] }
      g.list.push(it); groups.set(it.group, g)
    }
    groups.forEach((g) => { g.list.sort((a, b) => b.i - a.i || a.prio - b.prio || a.seq - b.seq); g.list.slice(0, g.n).forEach((it) => { it.text = true }) })
    // 同一根同一侧依次往外排：order（没写就用 prio）小的贴近 K 线
    shown.sort((a, b) => a.i - b.i || a.order - b.order || a.seq - b.seq)
    const used = new Map(), at = new Map()
    for (const it of shown) {
      const side = it.i + (it.m.pos === 'above' ? '+' : '-'), size = it.m.size || 10
      const start = used.has(side) ? used.get(side) : 4
      it.off = start + size / 2
      const hasText = it.text || it.stacked.length
      used.set(side, start + size + (hasText ? 12 : 0) + 3)
      const l = at.get(it.i); if (l) l.push(it); else at.set(it.i, [it])
    }
    this._ml = { data: d, ovs: this.overlays, shown: shown, at: at }
    return this._ml
  }

  // 某根 K 线上的标记明细（悬停用）：[{ color, info: [...] }]，含合并进「+N」的；先列这根所在的窄带（例如阶段）
  markersAt(i) {
    if (!this.data || i < 0) return []
    const out = []
    for (const ov of this.overlays || []) {
      for (const b of (ov.bands || []).concat(ov.areas || [])) {
        if (!b.info) continue
        const i0 = this._tIndex(b.t0), i1 = this._tIndex(b.t1)
        if (i0 != null && i1 != null && i0 <= i && i <= i1) out.push({ color: b.color, info: b.info, layer: ov.id })
      }
    }
    const l = this._layoutMarkers().at.get(i) || []
    for (const it of l) for (const x of [it].concat(it.stacked)) if (x.m.info) out.push({ color: x.m.color, info: x.m.info, layer: x.ov.id })
    return out
  }

  // 插件要的均线（按收盘价），同一份 K 线只算一次
  _ma(n) {
    if (!this._mac || this._mac.data !== this.data) this._mac = { data: this.data, m: {} }
    if (!this._mac.m[n]) this._mac.m[n] = IND.ma(this.data.close, n)
    return this._mac.m[n]
  }

  // 插件图层的底色（铺满主图，在蜡烛下面；顶部留出窄带那一条）
  _drawAreas(s, e, x, w, bottom) {
    const g = this.ctx, top = this.pad.t + 12, font = g.font
    for (const ov of this.overlays || []) {
      for (const a of ov.areas || []) {
        const i0 = this._tIndex(a.t0), i1 = this._tIndex(a.t1)
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        const x0 = x(Math.max(i0, s)) - w / 2, x1 = x(Math.min(i1, e - 1)) + w / 2
        g.globalAlpha = a.alpha == null ? 0.08 : a.alpha; g.fillStyle = a.color; g.fillRect(x0, top, x1 - x0, bottom - top)
        g.globalAlpha = 1
        if (a.text && i0 >= s) {                         // 底色在当前屏幕里开始才写字（同框）
          g.font = '10px ' + (this.theme.font || 'sans-serif')
          if (x1 - x0 >= g.measureText(a.text).width + 6) { g.globalAlpha = 0.7; g.fillStyle = a.color; g.fillText(a.text, x0 + 3, top + 8); g.globalAlpha = 1 }
          g.font = font
        }
      }
    }
  }

  // bottom：主图底边（画面已裁剪到主图，这里用它把框里的字摆在看得见的地方）
  _drawOverlays(s, e, x, y, w, line, bottom) {
    const g = this.ctx, d = this.data, t = this.theme
    const dashOf = (kind, width) => kind === 'dot' ? [0.01, Math.max(7, width * 3.5)]
      : kind === 'dash' ? [Math.max(6, width * 2.4), Math.max(4, width * 2.2)] : kind ? [5, 4] : []
    const font = g.font
    // 框、线上的字：和已经写过的字重叠就不写（先画的优先），免得几个框挤在一起时字叠成一团
    const placed = []
    const put = (text, tx, ty) => {
      const tw = g.measureText(text).width
      const r = { x: tx - 1, y: ty - 6, w: tw + 2, h: 12 }
      if (placed.some((p) => r.x < p.x + p.w && p.x < r.x + r.w && r.y < p.y + p.h && p.y < r.y + r.h)) return false
      placed.push(r); g.fillText(text, tx, ty); return true
    }
    const top0 = this.pad.t + 12                       // 主图顶上留给窄带的那一条下面
    for (const ov of this.overlays || []) {
      for (const b of ov.boxes || []) {
        const i0 = this._tIndex(b.t0), i1 = this._tIndex(b.t1)
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        const x0 = x(Math.max(i0, s)) - w / 2, x1 = x(Math.min(i1, e - 1)) + w / 2
        if (b.fill) { g.fillStyle = b.fill; g.fillRect(x0, y(b.hi), x1 - x0, y(b.lo) - y(b.hi)) }
        if (b.stroke) {
          g.strokeStyle = b.stroke; g.lineWidth = b.width || 1; g.setLineDash(b.dash ? [4, 3] : [])
          g.strokeRect(x0 + 0.5, y(b.hi) + 0.5, x1 - x0, y(b.lo) - y(b.hi))
        }
        // 字只写在当前屏幕里开始的框上：框从屏幕左边外面延伸进来时不写（否则这些字都挤在左边），看图下方的图例
        if (b.text && i0 >= s && (i1 - i0 >= 4 || b.textOut)) {
          g.setLineDash([]); g.font = '10px ' + (t.font || 'sans-serif'); g.fillStyle = b.textColor || b.stroke || t.text
          const wide = x1 - x0 >= g.measureText(b.text).width + 6
          // 框只露出一部分时，字写在露出来的那段里；框整个在主图外面就不写
          const vt = Math.max(y(b.hi), top0), vb = Math.min(y(b.lo), bottom)
          if (wide && vb - vt >= 12) {
            if (!put(b.text, x0 + 3, vt + 8) && vb - vt >= 30) put(b.text, x0 + 3, vb - 7)     // 顶上撞了字：换到框底
          } else if (b.textOut && y(b.hi) - 7 > top0 && y(b.hi) < bottom) put(b.text, x0, y(b.hi) - 7)
        }
      }
      g.setLineDash([]); g.font = font
      for (const m of ov.mas || []) {
        if (this.mas.some((x) => x.n === m.n)) continue     // 主图已经画着这条
        g.globalAlpha = m.alpha == null ? 0.8 : m.alpha
        line(this._ma(m.n), m.color, s, e, y, m.width || 1)
      }
      g.globalAlpha = 1
      for (const l of ov.lines || []) {
        const i0 = this._tIndex(l.t0), i1 = this._tIndex(l.t1)
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        const lw = l.width || 1.2
        g.strokeStyle = l.color; g.lineWidth = lw; g.globalAlpha = l.alpha == null ? 1 : l.alpha
        g.setLineDash(dashOf(l.dash, lw)); g.lineCap = l.dash === 'dot' || lw >= 3 ? 'round' : 'butt'
        g.beginPath(); g.moveTo(x(i0), y(l.p0)); g.lineTo(x(i1), y(l.p1)); g.stroke()
        if (l.text && i1 >= s && i1 < e) {              // 写在线的右端上方；右端不在当前屏幕里就不写
          g.globalAlpha = 1; g.font = '10px ' + (t.font || 'sans-serif'); g.fillStyle = l.color
          const tw = g.measureText(l.text).width, xr = Math.min(x(i1), this.W - this.pad.r - 2)
          put(l.text, Math.max(x(Math.max(i0, s)), xr - tw), y(l.p1) - 7)
          g.font = font
        }
      }
      g.setLineDash([]); g.globalAlpha = 1; g.lineCap = 'butt'
      // 顶部窄带：主图最上面一条 11 像素高的带子，带子够宽才写字
      for (const b of ov.bands || []) {
        const i0 = this._tIndex(b.t0), i1 = this._tIndex(b.t1)
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        const x0 = x(Math.max(i0, s)) - w / 2, x1 = x(Math.min(i1, e - 1)) + w / 2, top = this.pad.t
        g.globalAlpha = b.alpha == null ? 0.3 : b.alpha; g.fillStyle = b.color; g.fillRect(x0, top, x1 - x0, 11)
        g.globalAlpha = 1
        if (b.text && i0 >= s) {                        // 同框：带子在当前屏幕里开始才写字
          g.font = '9px ' + (t.font || 'sans-serif')
          if (x1 - x0 >= g.measureText(b.text).width + 4) { g.fillStyle = b.color; g.fillText(b.text, x0 + 2, top + 6) }
          g.font = font
        }
      }
    }
    g.font = '10px ' + (this.theme.font || 'sans-serif'); g.textAlign = 'center'
    for (const it of this._layoutMarkers().shown) {
      if (it.i < s || it.i >= e) continue
      const m = it.m, up = m.pos === 'above', size = m.size || 10, r = size / 2
      const edge = up ? d.high[it.i] : d.low[it.i]
      const cx = x(it.i), cy = y(edge == null ? m.p : edge) + (up ? -it.off : it.off)
      g.globalAlpha = m.alpha == null ? 1 : m.alpha
      g.beginPath()
      const tip = m.point ? m.point === 'up' : !up       // 三角默认：在价格下方朝上、上方朝下；point 可指定
      if (m.shape === 'circle') g.arc(cx, cy, r * 0.85, 0, Math.PI * 2)
      else if (m.shape === 'rect') g.rect(cx - r * 0.8, cy - r * 0.8, r * 1.6, r * 1.6)
      else if (m.shape === 'diamond') { g.moveTo(cx, cy - r); g.lineTo(cx + r * 0.75, cy); g.lineTo(cx, cy + r); g.lineTo(cx - r * 0.75, cy); g.closePath() }
      else if (tip) { g.moveTo(cx, cy - r); g.lineTo(cx - r, cy + r * 0.8); g.lineTo(cx + r, cy + r * 0.8); g.closePath() }
      else { g.moveTo(cx, cy + r); g.lineTo(cx - r, cy - r * 0.8); g.lineTo(cx + r, cy - r * 0.8); g.closePath() }
      if (m.hollow) { g.strokeStyle = m.color; g.lineWidth = 1.5; g.stroke() } else { g.fillStyle = m.color; g.fill() }
      const label = (it.text ? m.text : '') + (it.stacked.length ? (it.text ? ' ' : '') + '+' + it.stacked.length : '')
      if (label) { g.fillStyle = m.color; g.fillText(label, cx, up ? cy - r - 3 : cy + r + 10) }
    }
    g.globalAlpha = 1; g.textAlign = 'left'; g.font = font
  }

  _fitCount() { return Math.max(this.opts.minBars, Math.floor((this.host.clientWidth || 800) / 8)) }

  // 视图改动统一走这里（end、count 可为小数，夹到范围内取整）
  setView(end, count) {
    if (!this.data) return
    const v = G.clampView(end, count, this.data.close.length, this.opts.minBars, this.opts.maxBars)
    if (v.end === this.view.end && v.count === this.view.count) return false
    this.view = v
    this.redraw()
    return true
  }

  // 以第 center 根（可为小数）为中心缩放 f 倍（>1 缩小看更多根）：这根在屏幕上的位置不动（2026-11-28 用户定：
  // 滚轮按光标所在位置缩放，不再总是贴住最右边）。根数先夹到上下限，免得到了上下限还在挪画面
  zoomAt(center, f) {
    if (!this.data) return false
    const n = this.data.close.length
    const lo = Math.min(this.opts.minBars, n), hi = Math.min(n, this.opts.maxBars || n)
    const count = Math.max(lo, Math.min(hi, this.view.count * f))
    if (count === this.view.count) return false
    const p = G.pinchView(this.view, center, count / this.view.count)
    return this.setView(p.end, p.count)
  }

  // i：十字线所在那根（竖线对齐到这根，读数按它）；py：横线高度（容器内纵坐标，不传＝落在这根的收盘价）。
  // 2026-12-02 用户定：光标自由移动——横线跟着鼠标、手指上下走，不再吸在收盘价上；竖线仍按根对齐（通达信同）
  _setHover(i, py) {
    const cy = i >= 0 && py != null ? py : null
    if (i === this.hover && cy === this.cursorY) return
    const moved = i !== this.hover
    this.hover = i; this.cursorY = cy
    if (moved) {
      this.redraw()
      if (this.onHover) this.onHover(i)
    } else if (!this._raf) {
      // 同一根里只是上下移动：合并到下一帧画一次，鼠标移动再快也不每个事件整图重画
      this._raf = requestAnimationFrame(() => { this._raf = 0; this.redraw() })
    }
  }

  // 容器内横坐标 → 第几根（不在可见范围返回 -1）
  _indexAt(x) {
    const s = this.view.end - this.view.count
    const i = s + Math.floor((x - this.pad.l) / this._barW())
    return i >= s && i < this.view.end ? i : -1
  }

  _bind() {
    const c = this.canvas
    let drag = null
    c.tabIndex = 0                                     // 键盘：← → 移十字线，↑ ↓ 缩放（通达信习惯），Esc 收起
    c.setAttribute('aria-label', 'K 线图：方向键左右移动光标，上下缩放')
    c.addEventListener('wheel', (e) => {
      if (!this.data) return
      e.preventDefault()
      // 光标下那根不动：横坐标换成第几根（光标在右边价格轴上时按最右一根）
      const x = localPoint(this.host, e.clientX, e.clientY).x
      const rel = Math.max(0, Math.min(this.view.count, (x - this.pad.l) / this._barW()))
      this.zoomAt(this.view.end - this.view.count + rel, e.deltaY > 0 ? 1.15 : 1 / 1.15)
    }, { passive: false })
    // 鼠标和笔：按住拖动平移、移动出十字线；手指走下面的触屏手势
    c.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'touch') return
      drag = { x: e.clientX, end: this.view.end }
      try { c.setPointerCapture(e.pointerId) } catch (err) { /* 已松开 */ }
    })
    c.addEventListener('pointerup', () => { drag = null })
    c.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'touch') this._setHover(-1) })
    c.addEventListener('pointermove', (e) => {
      if (!this.data || e.pointerType === 'touch') return
      if (drag) this.setView(drag.end - (e.clientX - drag.x) / this._barW(), this.view.count)
      const p = localPoint(this.host, e.clientX, e.clientY)
      this._setHover(this._indexAt(p.x), p.y)
    })
    c.addEventListener('keydown', (e) => {
      if (!this.data) return
      const n = this.data.close.length
      const k = e.key
      if (k === 'ArrowLeft' || k === 'ArrowRight') {
        // 第一下先把光标放到最右边那根（通达信习惯），之后每下移一根
        const i = this.hover < 0 ? this.view.end - 1 : Math.max(0, Math.min(n - 1, this.hover + (k === 'ArrowLeft' ? -1 : 1)))
        if (i < this.view.end - this.view.count) this.setView(i + this.view.count, this.view.count)
        else if (i >= this.view.end) this.setView(i + 1, this.view.count)
        this._setHover(i)
      } else if (k === 'ArrowUp' || k === 'ArrowDown') {
        const f = k === 'ArrowUp' ? 1 / 1.25 : 1.25
        // 有十字线时以它为中心缩放，没有就贴住右端
        if (this.hover >= 0) this.zoomAt(this.hover + 0.5, f)
        else this.setView(this.view.end, this.view.count * f)
      } else if (k === 'Escape') this._setHover(-1)
      else if (k === 'Home') this.setView(this.view.count, this.view.count)
      else if (k === 'End') this.setView(n, this.view.count)
      else return
      e.preventDefault()
    })
    this._bindTouch()
  }

  // 触屏手势（规矩见 gesture.js）
  _bindTouch() {
    const el = this.host
    const T = { mode: null, timer: 0, start: null, last: null, v0: null, pinch: null, samples: [], active: false, activeAtStart: false, tapExit: false, scroll0: 0, kinetic: 0 }
    this._touch = T
    const pageScrolls = () => !(el.closest && el.closest('[data-chart-fullscreen]'))
    const sync = () => { el.style.touchAction = pageScrolls() ? 'pan-y' : 'none' }
    this.syncTouch = sync
    const scrollMark = () => { let s = window.scrollY || 0; for (let p = el.parentElement; p; p = p.parentElement) s += p.scrollTop || 0; return s }
    const pt = (t) => { const p = localPoint(el, t.clientX, t.clientY); p.cx = t.clientX; p.cy = t.clientY; return p }
    const clearTimer = () => { if (T.timer) clearTimeout(T.timer); T.timer = 0 }
    const stopKinetic = () => { if (!T.kinetic) return false; cancelAnimationFrame(T.kinetic); T.kinetic = 0; return true }
    const setActive = (on, p) => {
      T.active = on
      if (on) { this._setHover(this._indexAt(Math.max(this.pad.l, Math.min(this.W - this.pad.r - 1, p.x))), p.y); return }
      this._setHover(-1)
    }
    const kinetic = (v) => {
      let last = performance.now(), end = this.view.end
      const step = (now) => {
        T.kinetic = 0
        if (!this.data) return
        const dt = Math.max(0, Math.min(64, now - last)); last = now
        v *= Math.pow(G.KINETIC.damping, dt)
        end -= v * dt / this._barW()
        const moved = this.setView(end, this.view.count)
        if (Math.abs(v) < G.KINETIC.stopSpeed || (moved === false && dt > 0 && (end <= this.view.count || end >= this.data.close.length))) return
        T.kinetic = requestAnimationFrame(step)
      }
      T.kinetic = requestAnimationFrame(step)
    }
    const dist = (e) => { const a = pt(e.touches[0]), b = pt(e.touches[1]); return { d: Math.max(8, Math.hypot(a.x - b.x, a.y - b.y)), x: (a.x + b.x) / 2 } }
    const onStart = (e) => {
      if (!this.data) return
      T.stopped = stopKinetic()
      if (e.touches.length > 1) {
        clearTimer(); if (T.active) setActive(false)
        const p = dist(e)
        T.mode = 'multi'; T.v0 = { end: this.view.end, count: this.view.count }
        T.pinch = { d: p.d, c: this.view.end - this.view.count + (p.x - this.pad.l) / this._barW() }
        if (e.cancelable) e.preventDefault()
        return
      }
      const p = pt(e.touches[0])
      T.start = T.last = p; T.samples = []; T.long = false; T.activeAtStart = T.active; T.mode = null
      T.v0 = { end: this.view.end, count: this.view.count }
      // 查看中：按住拖动移十字线，点一下退出
      if (T.active) { if (e.cancelable) e.preventDefault(); T.mode = 'inspect'; T.tapExit = true; return }
      clearTimer(); T.scroll0 = scrollMark()
      T.timer = setTimeout(() => {
        T.timer = 0
        if (T.mode != null || scrollMark() !== T.scroll0) return
        T.long = true; T.mode = 'inspect'; setActive(true, T.last)
        try { if (navigator.vibrate) navigator.vibrate(10) } catch (err) { /* 不支持震动 */ }
      }, G.LONG_PRESS_MS)
    }
    const onMove = (e) => {
      if (!this.data) return
      if (T.mode === 'multi') {
        if (e.cancelable) e.preventDefault()
        if (e.touches.length < 2) return
        const p = G.pinchView(T.v0, T.pinch.c, T.pinch.d / dist(e).d)
        this.setView(p.end, p.count)
        return
      }
      if (T.mode === 'done') { if (e.cancelable) e.preventDefault(); return }   // 双指抬起一指：这次仍算缩放，不平移
      const t = e.touches[0]
      if (!t || !T.start) return
      const p = pt(t); T.last = p
      if (T.mode === 'inspect') {
        // 十字线出来后浏览器已在滚页面（touchmove 不可取消）：退出查看，别让十字线跟着页面跳
        if (e.cancelable) e.preventDefault(); else if (pageScrolls()) { setActive(false); T.mode = 'scroll'; return }
        if (T.tapExit && Math.hypot(p.x - T.start.x, p.y - T.start.y) < 6) return
        T.tapExit = false; setActive(true, p); return
      }
      const dx = p.x - T.start.x, dy = p.y - T.start.y
      if (Math.hypot(dx, dy) > 9) clearTimer()
      if (T.mode === 'scroll') return
      if (T.mode !== 'pan') {
        const m = G.classify(p.cx - T.start.cx, p.cy - T.start.cy, 1, pageScrolls())
        if (m === 'pending') return
        clearTimer()
        if (m === 'scroll') { T.mode = 'scroll'; return }
        T.mode = 'pan'
      }
      if (e.cancelable) e.preventDefault()
      const now = performance.now()          // 不用 e.timeStamp：各浏览器、各输入来源的时间基准不一定和 performance.now 一致
      T.samples.push({ t: now, x: p.x })
      while (T.samples.length > 2 && now - T.samples[0].t > G.KINETIC.window * 1.5) T.samples.shift()
      this.setView(T.v0.end - dx / this._barW(), T.v0.count)
    }
    const onEnd = (e) => {
      clearTimer()
      if (e.type === 'touchcancel') { if (T.active) setActive(false); T.mode = null; return }
      if (e.touches.length) { if (T.mode === 'multi' && e.touches.length === 1) T.mode = 'done'; return }
      // 不让浏览器补发鼠标事件和 click（长按松手曾触发外层跳转，旧系统 10-21）
      if (e.cancelable) e.preventDefault()
      const m = T.mode; T.mode = null
      if (m === 'inspect' && T.activeAtStart && T.tapExit) { T.tapExit = false; setActive(false); return }
      if (m === 'pan') { const v = G.releaseVelocity(T.samples, performance.now()); if (v) kinetic(v) }
    }
    const onOutside = (e) => { if (T.active && !el.contains(e.target)) setActive(false) }
    const onMenu = (e) => { if (T.active || T.timer) e.preventDefault() }
    const opt = { capture: true, passive: false }
    el.addEventListener('touchstart', onStart, opt)
    el.addEventListener('touchmove', onMove, opt)
    el.addEventListener('touchend', onEnd, opt)
    el.addEventListener('touchcancel', onEnd, opt)
    el.addEventListener('contextmenu', onMenu, true)
    document.addEventListener('touchstart', onOutside, true)
    sync()
    this._unbindTouch = () => {
      clearTimer(); stopKinetic()
      el.removeEventListener('touchstart', onStart, opt); el.removeEventListener('touchmove', onMove, opt)
      el.removeEventListener('touchend', onEnd, opt); el.removeEventListener('touchcancel', onEnd, opt)
      el.removeEventListener('contextmenu', onMenu, true)
      document.removeEventListener('touchstart', onOutside, true)
      el.style.touchAction = ''
    }
  }

  _barW() { return this.W ? (this.W - this.pad.l - this.pad.r) / this.view.count : 8 }

  redraw() {
    const host = this.host, dpr = window.devicePixelRatio || 1
    const W = host.clientWidth, H = host.clientHeight
    if (!W || !H) return
    if (this.canvas.width !== Math.round(W * dpr) || this.canvas.height !== Math.round(H * dpr)) {
      this.canvas.width = Math.round(W * dpr); this.canvas.height = Math.round(H * dpr)
      this.canvas.style.width = W + 'px'; this.canvas.style.height = H + 'px'
    }
    this.W = W; this.H = H
    this.pad = { l: 8, r: 58, t: 26, b: 20 }
    const t = this.theme = readTheme(host)
    const g = this.ctx
    g.setTransform(dpr, 0, 0, dpr, 0, 0)
    g.fillStyle = t.bg || '#fff'
    g.fillRect(0, 0, W, H)
    if (!this.data || !this.data.close.length) return
    const d = this.data, v = this.view
    const s = Math.max(0, v.end - v.count), e = v.end
    const subs = this._subs()
    const plotH = H - this.pad.t - this.pad.b
    // 副图高度（2026-11-28）：总高度不变，副图合计占的比例随个数增加但有上限（1 个 22%、2 个 36%、3 个 44%、4 个及以上 50%，
    // 含每个副图上方的标题条），几个副图平分；主图至少留一半。副图再多也只是各自变矮，不会把主图挤没
    const SHARE = [0, 0.22, 0.36, 0.44, 0.5]
    const n = subs.length
    const subH = n ? Math.max(30, Math.floor(plotH * SHARE[Math.min(n, 4)] / n) - SUB_GAP) : 0
    const mainB = H - this.pad.b - subs.length * (subH + SUB_GAP)
    let hi = -Infinity, lo = Infinity
    for (let i = s; i < e; i++) {
      if (d.high[i] > hi) hi = d.high[i]
      if (d.low[i] < lo) lo = d.low[i]
      if (this.boll && this.boll.upper[i] !== null) { hi = Math.max(hi, this.boll.upper[i]); lo = Math.min(lo, this.boll.lower[i]) }
    }
    // 主图叠加的公式：数值和价格同一量级才并进坐标（画成交量这类的不撑坏 K 线）
    for (const f of this.formulas) {
      if (f.pane !== 'main') continue
      const r = formulaRange(f, s, e, false)
      if (r && r[0] > lo / 3 && r[1] < hi * 3) { lo = Math.min(lo, r[0]); hi = Math.max(hi, r[1]) }
    }
    const padP = (hi - lo) * 0.06 || hi * 0.01
    hi += padP; lo -= padP
    const y = (p) => this.pad.t + (hi - p) / (hi - lo) * (mainB - this.pad.t)
    const w = this._barW()
    const x = (i) => this.pad.l + (i - s + 0.5) * w
    this._x = x; this._y = y
    g.font = '11px ' + t.font
    g.textBaseline = 'middle'

    // 网格与价格轴
    g.strokeStyle = t.grid; g.fillStyle = t.axis; g.lineWidth = 1
    for (let k = 0; k <= 4; k++) {
      const p = lo + (hi - lo) * k / 4, yy = Math.round(y(p)) + 0.5
      g.beginPath(); g.moveTo(this.pad.l, yy); g.lineTo(W - this.pad.r, yy); g.stroke()
      g.fillText(p.toFixed(this.digits || 2), W - this.pad.r + 6, yy)
    }
    // 时间轴
    const step = Math.max(1, Math.ceil((this.opts.period === '5m' || this.opts.period === '30m' ? 96 : 70) / w))
    g.textAlign = 'center'
    let prevLabel = ''
    for (let i = s; i < e; i += step) {
      const lb = timeLabel(d.t[i], this.opts.period, false)
      if (lb === prevLabel) continue                        // 同一个月（年）不重复标
      const half = g.measureText(lb).width / 2
      if (x(i) - half < 0 || x(i) + half > W - this.pad.r) continue   // 放不下就不画，不画半截
      prevLabel = lb
      g.fillText(lb, x(i), H - this.pad.b / 2)
    }
    g.textAlign = 'left'

    // 主图上的东西（中枢、图层底色、蜡烛、均线、图层的框线标记）裁剪在主图里：价格不在当前可见范围里的框、线
    // 不会画进下面的副图，也不会盖住右边的价格轴（2026-11-28：摩尔缠论的防守区、周线转折中枢曾经压到副图上）
    g.save(); g.beginPath(); g.rect(0, 0, W - this.pad.r, mainB + 3); g.clip()
    // 中枢（在蜡烛下面）
    const L = this.layers
    if (L && L.centers) {
      for (const c of L.centers) {
        const i0 = this.idx[ymd(c.t0)], i1 = this.idx[ymd(c.t1)]
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        const x0 = x(Math.max(i0, s)) - w / 2, x1 = x(Math.min(i1, e - 1)) + w / 2
        g.fillStyle = t.center; g.fillRect(x0, y(c.zg), x1 - x0, y(c.zd) - y(c.zg))
        g.strokeStyle = t.centerLine; g.strokeRect(x0 + 0.5, y(c.zg) + 0.5, x1 - x0, y(c.zd) - y(c.zg))
      }
    }

    this._drawAreas(s, e, x, w, mainB)

    // 蜡烛（未完成的最后一根画空心虚线框）
    const bw = Math.max(1, Math.floor(w * 0.7))
    const last = d.close.length - 1
    for (let i = s; i < e; i++) {
      const up = d.close[i] >= d.open[i]
      g.fillStyle = g.strokeStyle = up ? t.rise : t.fall
      const cx = Math.round(x(i)) + 0.5
      g.beginPath(); g.moveTo(cx, y(d.high[i])); g.lineTo(cx, y(d.low[i])); g.stroke()
      const top = y(Math.max(d.open[i], d.close[i])), bot = y(Math.min(d.open[i], d.close[i]))
      if (i === last && d.pending) {
        g.fillStyle = t.bg; g.fillRect(Math.round(cx - bw / 2), Math.round(top), bw, Math.max(1, Math.round(bot - top)))
        g.setLineDash([2, 2]); g.strokeRect(Math.round(cx - bw / 2) + 0.5, Math.round(top) + 0.5, Math.max(1, bw - 1), Math.max(1, Math.round(bot - top)))
        g.setLineDash([])
      } else {
        g.fillRect(Math.round(cx - bw / 2), Math.round(top), bw, Math.max(1, Math.round(bot - top)))
      }
    }

    const line = (arr, color, x0, x1, yf, width) => {
      g.strokeStyle = color; g.lineWidth = width || 1.2; g.beginPath()
      let on = false
      for (let i = x0; i < x1; i++) {
        if (arr[i] === null || arr[i] === undefined) { on = false; continue }
        if (!on) { g.moveTo(x(i), yf(arr[i])); on = true } else g.lineTo(x(i), yf(arr[i]))
      }
      g.stroke()
    }
    // 均线 / 布林带
    this.mas.forEach((m) => line(m.v, m.color || t.ma[m.c % t.ma.length], s, e, y))
    if (this.boll) {
      // 和均线同时开时布林用灰色、上下轨虚线，免得和均线撞色（读数栏的颜色见 valuesAt）
      const both = this.mas.length > 0
      line(this.boll.mid, both ? t.text : t.ma[0], s, e, y)
      if (both) g.setLineDash([4, 3])
      line(this.boll.upper, both ? t.text3 : t.ma[1], s, e, y); line(this.boll.lower, both ? t.text3 : t.ma[2], s, e, y)
      g.setLineDash([])
    }

    // 缠论笔、线段
    const poly = (items, color, width, dash) => {
      g.strokeStyle = color; g.lineWidth = width
      for (const it of items) {
        const i0 = this.idx[ymd(it.t0)], i1 = this.idx[ymd(it.t1)]
        if (i0 == null || i1 == null || i1 < s || i0 >= e) continue
        g.setLineDash(it.confirmed === false ? [4, 3] : dash || [])
        g.beginPath(); g.moveTo(x(i0), y(it.p0)); g.lineTo(x(i1), y(it.p1)); g.stroke()
      }
      g.setLineDash([])
    }
    if (L && L.strokes) poly(L.strokes, t.stroke, 1.4)
    if (L && L.segments) poly(L.segments, t.segment, 2.4)
    this._drawOverlays(s, e, x, y, w, line, mainB)
    g.restore()
    const mains = this.formulas.filter((f) => f.pane === 'main')
    if (mains.length) {
      g.save(); g.beginPath(); g.rect(this.pad.l, this.pad.t, W - this.pad.l - this.pad.r, mainB - this.pad.t); g.clip()
      for (const f of mains) drawFormula(f, { g: g, s: s, e: e, x: x, y: y, bw: bw, w: w, theme: t, data: d })
      g.restore()
    }

    // 副图
    // 每块图的纵向范围和数值范围（十字线横线处标数值用）：top 处是 hi、bottom 处是 lo，中间线性
    const panes = [{ top: this.pad.t, bottom: mainB, lo: lo, hi: hi, fmt: (v) => v.toFixed(this.digits || 2) }]
    let top = mainB + SUB_GAP
    const vi = this.hover >= s && this.hover < e ? this.hover : d.close.length - 1
    const vals = this.valuesAt(vi)
    for (const name of subs) {
      const pt = top, pb = top + subH
      g.strokeStyle = t.grid; g.lineWidth = 1; g.beginPath(); g.moveTo(this.pad.l, pt - SUB_GAP + 3.5); g.lineTo(W - this.pad.r, pt - SUB_GAP + 3.5); g.stroke()
      const r = this._sub(name, s, e, pt, pb, bw, x, line)
      if (r) panes.push({ top: pt, bottom: pb, lo: r[0], hi: r[1], fmt: name === 'vol' ? (v) => fmtHands(Math.max(0, v)) : fmtAxis })
      this._subLabel(name, vals, vi, pt - SUB_GAP / 2 + 2)
      top = pb + SUB_GAP
    }

    // 十字光标：竖线对齐到那根 K 线，横线在光标高度（键盘移动时落在收盘价）；价格轴标横线处的数值，时间轴标这根的时间
    if (this.hover >= s && this.hover < e) {
      const i = this.hover, cx = Math.round(x(i)) + 0.5
      const fy = this.cursorY != null ? Math.max(this.pad.t, Math.min(H - this.pad.b, this.cursorY)) : y(d.close[i])
      const cy = Math.round(fy) + 0.5
      g.strokeStyle = t.cross; g.setLineDash([3, 3]); g.lineWidth = 1
      g.beginPath(); g.moveTo(cx, this.pad.t); g.lineTo(cx, H - this.pad.b); g.moveTo(this.pad.l, cy); g.lineTo(W - this.pad.r, cy); g.stroke()
      g.setLineDash([])
      let pane = null
      for (const p of panes) if (fy >= p.top && fy <= p.bottom) pane = p
      if (pane) this._axisTag(pane.fmt(pane.hi - (fy - pane.top) / (pane.bottom - pane.top) * (pane.hi - pane.lo)), W - this.pad.r + 1, cy, 'left')
      this._axisTag(timeLabel(d.t[i], this.opts.period, true), cx, H - this.pad.b / 2, 'center')
    }
    host.setAttribute('data-drawn', String(e - s))
  }

  // 坐标轴上的光标读数：实心底、反色字。align＝'left' 从 x 起往右画（价格轴），'center' 以 x 居中、夹在绘图区内（时间轴）
  _axisTag(text, x, cy, align) {
    const g = this.ctx, t = this.theme, font = g.font
    g.font = '11px ' + (t.font || 'sans-serif')
    const w = Math.ceil(g.measureText(text).width) + 8, h = 16
    const x0 = align === 'center' ? Math.max(0, Math.min(this.W - this.pad.r - w, Math.round(x - w / 2))) : Math.round(x)
    g.fillStyle = t.text; g.fillRect(x0, Math.round(cy - h / 2), align === 'center' ? w : Math.max(w, this.pad.r - 2), h)
    g.fillStyle = t.bg || '#fff'; g.textAlign = 'left'; g.textBaseline = 'middle'
    g.fillText(text, x0 + 4, Math.round(cy) + 0.5)
    g.font = font
  }

  // 副图标题条：指标名（带参数）+ 各条线在 i 这根的值，颜色和线一致；放不下的往后省略
  _subLabel(name, vals, i, ty) {
    const g = this.ctx, t = this.theme, W = this.W, P = this._params()
    const items = []
    if (name.slice(0, 2) === 'f:') {
      const f = this.formulas.filter((x) => 'f:' + x.id === name)[0]
      if (!f) return
      items.push([f.name, t.text, true])
      f.outputs.forEach((o, k) => { if (o.name && !(o.style && o.style.hidden)) { const v = i < o.values.length ? o.values[i] : null; items.push([o.name + ' ' + (v == null ? '--' : fmtAxis(v)), outColor(f, k, t)]) } })
    } else {
      items.push([subTitle(name, P), t.text, true])
      const sv = vals.sub[name] || {}
      if (name === 'vol') {
        const d = this.data
        if (i >= 0) items.push(['量 ' + fmtHands(d.volume[i]) + '手', d.close[i] >= d.open[i] ? t.rise : t.fall])
        ;(this.ind.vol || []).forEach((x) => items.push(['MA' + x.n + ' ' + (sv['MA' + x.n] == null ? '--' : fmtHands(sv['MA' + x.n])), t.ma[x.c]]))
      } else {
        Object.keys(sv).forEach((k, j) => {
          const v = sv[k]
          const c = name === 'macd' && k === 'MACD' ? (v >= 0 ? t.rise : t.fall) : t.ma[j % t.ma.length]
          items.push([k + ' ' + (v == null || v !== v ? '--' : v.toFixed(2)), c])
        })
      }
    }
    const font = g.font
    let tx = this.pad.l + 2
    const right = W - this.pad.r - 4
    for (const it of items) {
      g.font = (it[2] ? '600 ' : '') + '11px ' + (t.font || 'sans-serif')
      const tw = g.measureText(it[0]).width
      if (tx + tw > right) break
      g.fillStyle = it[1]; g.fillText(it[0], tx, ty)
      tx += tw + 10
    }
    g.font = font
  }

  _sub(name, s, e, pt, pb, bw, x, line) {
    const g = this.ctx, t = this.theme, d = this.data, W = this.W
    const range = (arrs, fixed) => {
      let a = fixed ? fixed[0] : Infinity, b = fixed ? fixed[1] : -Infinity
      for (const arr of arrs) for (let i = s; i < e; i++) { const v = arr[i]; if (v !== null && v !== undefined) { if (v < a) a = v; if (v > b) b = v } }
      if (!(b > a)) b = a + 1
      return [a, b]
    }
    const scale = (a, b) => (v) => pb - (v - a) / (b - a) * (pb - pt)
    if (name.slice(0, 2) === 'f:') {                     // 我的指标（副图）
      const f = this.formulas.filter((x) => 'f:' + x.id === name)[0]
      if (!f) return
      const r = formulaRange(f, s, e, true) || [0, 1]
      let a = r[0], b = r[1]
      if (!(b > a)) { a -= 1; b += 1 }
      const padV = (b - a) * 0.08
      const yv = scale(a - padV, b + padV)
      g.save(); g.beginPath(); g.rect(this.pad.l, pt - 2, W - this.pad.l - this.pad.r, pb - pt + 4); g.clip()
      drawFormula(f, { g: g, s: s, e: e, x: x, y: yv, bw: bw, w: this._barW(), theme: t, data: d })
      g.restore()
      g.fillStyle = t.axis; g.fillText(fmtAxis(b), W - this.pad.r + 6, pt + 6); g.fillText(fmtAxis(a), W - this.pad.r + 6, pb - 6)
      return [a - padV, b + padV]
    }
    if (name === 'vol') {
      const vmax = range([d.volume], [0, 0])[1]
      const yv = scale(0, vmax)
      for (let i = s; i < e; i++) {
        g.fillStyle = d.close[i] >= d.open[i] ? t.rise : t.fall
        g.globalAlpha = 0.7
        g.fillRect(Math.round(x(i) - bw / 2), Math.round(yv(d.volume[i])), bw, Math.round(pb - yv(d.volume[i])))
        g.globalAlpha = 1
      }
      if (this.ind.vol) this.ind.vol.forEach((x) => line(x.v, t.ma[x.c], s, e, yv))
      return [0, vmax]
    }
    if (name === 'macd') {
      const m = this.ind.macd
      const ab = range([m.dif, m.dea, m.macd], [0, 0])
      const yv = scale(ab[0], ab[1]), y0 = yv(0)
      for (let i = s; i < e; i++) {
        if (m.macd[i] === null) continue
        g.fillStyle = m.macd[i] >= 0 ? t.rise : t.fall
        const yy = yv(m.macd[i])
        g.fillRect(Math.round(x(i)) - 0.5, Math.min(yy, y0), 1.5, Math.max(1, Math.abs(yy - y0)))
      }
      line(m.dif, t.ma[0], s, e, yv); line(m.dea, t.ma[1], s, e, yv)
      g.fillStyle = t.axis; g.fillText(ab[1].toFixed(2), W - this.pad.r + 6, pt + 6); g.fillText(ab[0].toFixed(2), W - this.pad.r + 6, pb - 6)
      return ab
    }
    const arrs = name === 'kdj' ? [this.ind.kdj.k, this.ind.kdj.d, this.ind.kdj.j] : this.ind.rsi.map((x) => x.v)
    const ab = name === 'kdj' ? range(arrs, [0, 100]) : [0, 100]
    const yv = scale(ab[0], ab[1])
    g.strokeStyle = t.grid; g.fillStyle = t.axis; g.setLineDash([2, 3])
    ;[20, 80].forEach((lv) => { const yy = Math.round(yv(lv)) + 0.5; g.beginPath(); g.moveTo(this.pad.l, yy); g.lineTo(W - this.pad.r, yy); g.stroke(); g.fillText(String(lv), W - this.pad.r + 6, yy) })
    g.setLineDash([])
    arrs.forEach((arr, k) => line(arr, t.ma[k], s, e, yv))
    return ab
  }

  destroy() { if (this._raf) cancelAnimationFrame(this._raf); if (this._ro) this._ro.disconnect(); if (this._unbindTouch) this._unbindTouch(); delete this.host.__kchart; this.canvas.remove() }
}
