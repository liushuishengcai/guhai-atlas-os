// 扩展点「持仓表的列」「观察池的列」（需求文档 7.4、9.2）：装了带列的插件，持仓页、观察池就多出它的列。
// 结果由服务器算（GET /api/v1/columns/{位置}），插件的前端文件只把结果翻译成单元格：
//   export function cells(value, ctx) → 每个列名一个 { text, sub: [小字…], title, marks: [{ text, tone, title }], muted }
//   ctx：{ price（实时现价） }
//   export const aligns = ['l', 'r', …]（可选）：每列靠左（文字列，可换行）还是靠右（数字列，默认）
import { useEffect, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { Button } from '../ui/index.jsx'

const REFRESH_MS = 60000
// 上次这个位置有几个插件列（本机记着）：列还没取回来时按它排版，免得先按「没有列」排一次、列到了再整个变宽（重启后第一次取得慢，很明显）
const MEMO = 'atlas.cols.'
const recall = (place) => { try { return Number(localStorage.getItem(MEMO + place)) || 0 } catch (e) { return 0 } }
const remember = (place, n) => { try { localStorage.setItem(MEMO + place, String(n)) } catch (e) { /* 记不住只是可能闪一下 */ } }

// 返回 { cols, rows, ready（第一次取回来了没有）, has（有没有插件列：没取回来时按上次的）, confirm, setOption }
export function usePluginColumns(place, deps) {
  const [st, setSt] = useState({ cols: [], rows: {}, ready: false })
  const [confirm, setConfirm] = useState(false)
  const [gen, setGen] = useState(0)          // 改了插件选项：重新取
  useEffect(() => {
    let alive = true
    const load = () => authApi.get('/api/v1/columns/' + place + (confirm ? '?confirm=1' : '')).then((o) =>
      Promise.all(o.columns.map((c) => import(/* @vite-ignore */ '/plugins/' + c.plugin + '/' + c.web + '?v=' + encodeURIComponent(c.version))
        .then((mod) => Object.assign({}, c, { mod: mod })).catch(() => Object.assign({}, c, { broken: true }))))
        .then((cols) => { if (alive) { remember(place, cols.length); setSt({ cols: cols, rows: o.rows || {}, ready: true }) } }))
      .catch(() => { if (alive) setSt((s) => (s.ready ? s : Object.assign({}, s, { ready: true }))) })
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => { alive = false; clearInterval(timer) }
  }, (deps || []).concat([place, confirm, gen]))
  const setOption = (c, key, value) => authApi.send('PUT', '/api/v1/me/plugins/' + c.plugin + '/options', { key: key, value: value })
    .then(() => setGen(gen + 1))
  return Object.assign({ confirm: () => setConfirm(true), setOption: setOption, has: st.ready ? st.cols.length > 0 : recall(place) > 0 }, st)
}

function cellsOf(col, rows, symbol, price) {
  const r = (rows[symbol] || {})[col.key]
  const n = col.headers.length
  if (!r || col.broken) return Array.apply(null, Array(n)).map(() => ({ text: '…', muted: true, title: r ? '' : '计算中' }))
  if (r.error) return Array.apply(null, Array(n)).map(() => ({ text: '—', muted: true, title: r.error.message || r.error.code }))
  try { return col.mod.cells(r.value, { price: price }) } catch (e) { return Array.apply(null, Array(n)).map(() => ({ text: '—', muted: true, title: '显示出错：' + e.message })) }
}

function Cell({ c }) {
  return [<span class={'col-v' + (c.muted ? ' muted' : '')} title={typeof c.text === 'string' && c.text.length > 24 ? c.text : null}>{c.text}</span>,
    (c.sub || []).map((s) => <div class="col-sub" title={typeof s === 'string' ? s : null}>{s}</div>),
    (c.marks || []).map((m) => <span class={'col-mark ' + (m.tone || '')} title={m.title || m.text}>{m.text}</span>)]
}

const alignOf = (c, i) => (c.mod && c.mod.aligns && c.mod.aligns[i] === 'l' ? 'l' : 'num')

export function ColumnHeads({ cols }) {
  return cols.map((c) => c.headers.map((h, i) => <th class={alignOf(c, i)} data-col={c.key} title={c.name + (i ? '' : '（' + c.title + '）')}>{h}</th>))
}

export function ColumnCells({ cols, rows, symbol, price }) {
  return cols.map((c) => cellsOf(c, rows, symbol, price).map((x, i) =>
    <td class={alignOf(c, i) + ' col-cell'} data-col={c.key} data-label={c.headers[i]} title={x.title || ''}><Cell c={x} /></td>))
}

// 手机卡片：每个列一格「列名 值」
export function ColumnGrid({ cols, rows, symbol, price }) {
  if (!cols.length) return null
  return <div class="m-card-g col-grid">{cols.map((c) => cellsOf(c, rows, symbol, price).map((x, i) =>
    <div data-col={c.key} title={x.title || ''}><span class="label">{c.headers[i]}</span><span class="tnum"><Cell c={x} /></span></div>))}</div>
}

// 需要购买或确认扣费的列：一行提示；带选项的列（例如按哪种算法）：一个下拉
// 开源版加的（O3 第 3 批）：远程插件的列连不上市场时显示上次的结果（stale），提示一句；购买在「市场」页
// 开源版加的：同一个插件的几列只提示一次（选项是按插件存的，购买、确认扣费、离线也都按插件）
const onePerPlugin = (list) => list.filter((c, i) => list.findIndex((x) => x.plugin === c.plugin) === i)

export function ColumnNotice({ cols, onConfirm, setOption }) {
  const need = onePerPlugin(cols.filter((c) => c.need))
  const opts = onePerPlugin(cols.filter((c) => (c.options || []).length && !c.need))
  const stale = onePerPlugin(cols.filter((c) => c.stale))
  if (!need.length && !opts.length && !stale.length) return null
  return <div class="small muted col-notice" data-col-notice>{opts.map((c) => c.options.map((o) =>
    <label class="col-opt">{c.name} · {o.label}{' '}<select data-col-option={c.plugin + '#' + o.key} value={o.value}
      onChange={(e) => setOption && setOption(c, o.key, e.currentTarget.value)}>{Object.keys(o.choices).map((k) =>
        <option value={k}>{o.choices[k]}</option>)}</select></label>))}{need.map((c) => c.need === 'need_purchase'
    ? <span>「{c.name}」要先购买才能显示（<a href="#/market">市场</a>）</span>
    : <span>「{c.name}」按次计费，<Button size="sm" kind="ghost" onClick={onConfirm}>确认显示</Button></span>)}{stale.map((c) =>
    <span data-col-stale={c.key} title={c.stale_reason || ''}>「{c.name}」这次没从市场取到{c.stale_reason && c.stale_reason.indexOf('秒没有回复') > 0 ? '（平台算得慢）' : '（连不上市场）'}，显示的是 {String(c.stale).replace('T', ' ').slice(5, 16)} 的结果</span>)}</div>
}
