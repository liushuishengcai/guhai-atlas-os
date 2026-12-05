// 我的指标：调服务器算公式（图上那段 K 线原样发过去，结果按根对齐），挂到 K 线图上。
import { useEffect, useRef, useState } from 'preact/hooks'
import { authApi } from './auth.js'
import { confirmCharge, newIdem } from './billing.js'

// 服务器一次最多算 MAX_BARS 根（compute/formula_task.py）：加载了更多根（「全部」）时只发最后这么多根，结果前面补空值对齐
export const MAX_BARS = 2000
export function barsOf(d) {
  const off = Math.max(0, d.close.length - MAX_BARS)
  const a = (x) => Array.prototype.slice.call(x, off)
  return { t: a(d.t), open: a(d.open), high: a(d.high), low: a(d.low), close: a(d.close), volume: a(d.volume), amount: a(d.amount) }
}
// 结果按整段 K 线的下标对齐（发过去的是最后 MAX_BARS 根时，前面补 null、画图元素的下标往后挪）
function realign(r, data) {
  const off = Math.max(0, data.close.length - MAX_BARS)
  if (!off || !r || !r.ok) return r
  const pad = new Array(off).fill(null)
  return Object.assign({}, r, {
    outputs: (r.outputs || []).map((o) => Object.assign({}, o, { values: pad.concat(o.values) })),
    drawings: (r.drawings || []).map((d) => Object.assign({}, d, { items: d.items.map((it) => Object.assign({}, it, { i: it.i + off })) })),
  })
}

// 买来（或自己）的指标作品：服务器按作品的公式算（公式不出服务器），按每只股票每天计费；第一次要确认，取消了这只今天不再问
const declined = {}
function runWork(f, data, period, symbol) {
  const day = new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10)
  const dk = f.work + ':' + symbol + ':' + day
  if (declined[dk]) return Promise.resolve({ ok: false, error: { message: '没确认扣费（点一下这个指标重新打开可以再确认）' } })
  const idem = newIdem()
  const post = (confirm) => authApi.send('POST', '/api/v1/works/' + f.work + '/run', { bars: barsOf(data), period: period || '1d', symbol: symbol || '',
    values: f.values || {}, idem: idem, confirm: confirm })
  return post(false).catch((e) => {
    if (e.status !== 402) throw e
    if (e.code !== 'confirm') return { ok: false, error: { message: e.code === 'need_purchase' ? '要先购买（作品页）' : e.message } }
    return confirmCharge(f.plugin_id, e.detail).then((choice) => {
      if (!choice) { declined[dk] = 1; return { ok: false, error: { message: '没确认扣费' } } }
      const pre = choice.auto && choice.cap > 0 ? authApi.post('/api/v1/me/plugins/' + f.plugin_id + '/billing-prefs', { auto: true, daily_cap: choice.cap }) : Promise.resolve()
      return pre.then(() => post(true))
    })
  })
}

export function forgetDeclined(work) { Object.keys(declined).forEach((k) => { if (k.indexOf(work + ':') === 0) delete declined[k] }) }

// f：{ id } 用存好的公式；{ work } 作品；或 { source, params, values } 试算（编辑器预览）
export function runFormula(f, data, period, symbol) {
  if (f.work) return runWork(f, data, period, symbol).then((r) => realign(r, data))
  const body = Object.assign({ bars: barsOf(data), period: period || '1d', symbol: symbol || '' }, f.id ? { id: f.id, values: f.values || {} }
    : { source: f.source, params: f.params || [], values: f.values || {} })
  return authApi.send('POST', '/api/v1/formula/run', body).then((r) => realign(r, data))
}

// K 线页：list = 打开的指标 [{ id, name, pane }]；行情刷新最后一根后最多每 5 秒重算一次
export function useFormulaLayer(chart, data, list, period, tick, symbol) {
  const [status, setStatus] = useState({})         // id → { loading } | { error } | { ok }
  const last = useRef(0)
  const timer = useRef(0)
  const key = list.map((f) => f.id + ':' + f.pane + ':' + (f.version || 0)).join()
  const go = () => {
    const c = chart.current
    if (!c || !c.data) return
    if (!list.length) { c.setFormulas([]); setStatus({}); return }
    last.current = Date.now()
    const st = {}
    list.forEach((f) => { st[f.id] = { loading: true } })
    setStatus(st)
    Promise.all(list.map((f) => runFormula(f, c.data, period, symbol).then((r) => (r.ok ? Object.assign({ id: f.id, name: f.name, pane: f.pane }, r) : { id: f.id, error: r.error }))
      .catch((e) => ({ id: f.id, error: { message: e.message || '算不出来' } })))).then((rs) => {
      if (!chart.current) return
      chart.current.setFormulas(rs.filter((x) => !x.error))
      const s2 = {}
      rs.forEach((x) => { s2[x.id] = x.error ? { error: x.error.message + (x.error.line ? '（第 ' + x.error.line + ' 行）' : '') } : { ok: true } })
      setStatus(s2)
    })
  }
  useEffect(() => { go() }, [data, key])
  useEffect(() => {                                   // 最后一根随报价变了：节流重算
    if (!list.length || !tick) return
    const wait = Math.max(0, 5000 - (Date.now() - last.current))
    clearTimeout(timer.current)
    timer.current = setTimeout(go, wait)
    return () => clearTimeout(timer.current)
  }, [tick])
  return status
}
