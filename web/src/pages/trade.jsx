// 交易管理（需求文档 2.2、9.2）：我的持仓（汇总条、行内编辑、实时盈亏、市值构成、卖出记账）、观察池、自建股票池、持仓台账。
// 持仓和观察池：个股复盘笔记（共用一本）、手动顺序（⋯ 菜单）和表头排序（升 → 降 → 回到手动顺序）。
import { useEffect, useRef, useState } from 'preact/hooks'
import { Button, Callout, Card, DateInput, Drawer, Empty, ErrorState, Field, Input, Modal, Price, Change, Skeleton, Sparkline, Tag, Tabs, cleanMessage, confirmDialog, toast } from '../ui/index.jsx'
import { auth, authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { fresh, PHASE, priceDigits, useQuotes } from '../lib/quotes.js'   // priceDigits：基金价格到厘（开源版加的）
import { tdxJump } from '../lib/tdx.js'
import { StockLink } from '../lib/stock-panel.jsx'
import { ColumnCells, ColumnGrid, ColumnHeads, ColumnNotice, usePluginColumns } from './plugin-columns.jsx'
import { PluginCards } from '../lib/plugin-card.jsx'
import { NavTitle } from '../lib/nav-title.jsx'

const n2 = (v, d) => (v == null || isNaN(v) ? '--' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d }))
const sign = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : 'flat')
const fmtDay = (v) => (v ? String(v).slice(0, 10) : '--')

function useMe() {
  const [me, setMe] = useState(auth.me)
  useEffect(() => auth.subscribe(setMe), [])
  return me
}

function NeedLogin({ page, title }) {
  useEffect(() => { document.documentElement.setAttribute('data-ready', '1') }, [])
  return (
    <div data-page={page}>
      <div class="page-h"><NavTitle route={page} title={title} /></div>
      <Card><Empty title="登录后查看" action={<Button kind="primary" onClick={() => { location.hash = '#/login' }}>去登录</Button>}>这里是你自己的数据，只有登录后才能看到。</Empty></Card>
    </div>
  )
}

function useLoad(url, deps) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const load = () => authApi.get(url).then((o) => { setData(o); setError(null) }).catch(setError)
    .then(() => document.documentElement.setAttribute('data-ready', '1'))
  const rk = useReshow()           // 切回这页时别的页面改过数据（买、装、订阅……）就重取，界面状态不变
  useEffect(() => { load() }, (deps || [url]).concat([rk]))
  return [data, error, load, setData]
}

// ---------------------------------------------------------------- 股票选择（按代码或名称）
export function StockPicker({ onPick, placeholder, stocksOnly }) {
  const [q, setQ] = useState('')
  const [items, setItems] = useState([])
  const [open, setOpen] = useState(false)
  const timer = useRef(0)
  const search = (v) => {
    setQ(v)
    clearTimeout(timer.current)
    if (!v.trim()) { setItems([]); return }
    timer.current = setTimeout(() => {
      authApi.get('/api/v1/securities/search?q=' + encodeURIComponent(v.trim()) + '&limit=10')
        .then((o) => { setItems(o.items.filter((x) => !stocksOnly || x.kind === 'stock')); setOpen(true) }).catch(() => setItems([]))
    }, 200)
  }
  const pick = (it) => { setQ(it.name + ' ' + it.code); setOpen(false); onPick(it) }
  return (
    <div class="picker">
      <Input value={q} placeholder={placeholder || '代码或名称'} onInput={(e) => search(e.currentTarget.value)}
        onFocus={() => items.length && setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 150)}
        onKeyDown={(e) => { if (e.key === 'Enter' && items.length) { e.preventDefault(); pick(items[0]) } }} />
      {open && items.length > 0 && (
        <ul class="picker-list">{items.map((it) => (
          <li onMouseDown={(e) => { e.preventDefault(); pick(it) }}>
            <span class="tnum">{it.code}</span><span>{it.name}</span>
            <span class="muted small">{it.kind === 'index' ? '指数' : it.industry}{it.status !== 'active' ? ' · ' + ({ suspended: '停牌', delisted: '已退市', unknown: '状态未知' }[it.status] || it.status) : ''}</span>
          </li>
        ))}</ul>
      )}
    </div>
  )
}

// 行内编辑：点一下变输入框，回车保存，Esc 取消
// 名称点进 K 线（临时看图：不在持仓、观察池里的股票也能从搜索直接看）
export const klineHref = (symbol, name) => '#/kline?symbol=' + symbol + (name ? '&name=' + encodeURIComponent(name) : '')
// 在通达信内嵌浏览器里时，通达信主界面也切到这只（双向联动的「工作台 → 通达信」）
// 股票名：点开个股全景（面板里有 K 线、我的持仓、插件结论、要闻）
const KLink = ({ s, n }) => <StockLink s={s} n={n} />

// 行内操作：中性链接样式（.act），删除类用弱化的危险色（.act danger）；用 button 保留键盘可达
const Act = ({ danger, children, ...rest }) => <button type="button" class={'act' + (danger ? ' danger' : '')} {...rest}>{children}</button>

function EditCell({ value, display, onSave, type, width }) {
  const [editing, setEditing] = useState(false)
  const [v, setV] = useState('')
  const [busy, setBusy] = useState(false)
  if (!editing) return <span class="editable" title="点击修改" onClick={() => { setV(value == null ? '' : String(value)); setEditing(true) }}>{display}</span>
  const save = () => {
    if (String(value == null ? '' : value) === v) { setEditing(false); return }
    setBusy(true)
    onSave(v).then(() => setEditing(false)).catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  return <input class="input cell-input" type={type || 'text'} style={{ width: width || 90 }} value={v} disabled={busy} autoFocus
    onInput={(e) => setV(e.currentTarget.value)} onBlur={save}
    onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false) }} />
}

function QuoteCells({ q, err }) {
  if (q && fresh(q)) return [<td class="num"><Price value={q.price} prev={q.prev_close} digits={priceDigits(q.s)} /></td>, <td class="num"><Change pct={q.chg_pct} /></td>]
  const why = err ? (err.code === 'no_trade' ? '停牌' : err.code === 'stale' ? '已过期' : '--') : q ? '已过期' : '--'
  return [<td class="num muted" title={err ? err.message : ''}>{why}</td>, <td class="num muted">--</td>]
}

// 表格「现价 · 今日」：价格一行，涨跌幅和今日盈亏一行；没有有效报价时如实写原因
function PriceCell({ q, err, today }) {
  if (q && fresh(q)) {
    return <td class="num price-cell"><div class="pc-p"><Price value={q.price} prev={q.prev_close} digits={priceDigits(q.s)} /></div>
      <div class="small"><Change pct={q.chg_pct} />{today != null ? <span class={'tnum ' + sign(today)}> {(today > 0 ? '+' : '') + n2(today, 0)}</span> : null}</div></td>
  }
  const why = err ? (err.code === 'no_trade' ? '停牌' : err.code === 'stale' ? '已过期' : '--') : q ? '已过期' : '--'
  return <td class="num muted" title={err ? err.message : ''}>{why}</td>
}

// 卡片右上角：现价和涨跌幅；没有有效报价时如实写原因
function QuoteBlock({ q, err }) {
  if (q && fresh(q)) return <div class="m-quote"><div class="m-price"><Price value={q.price} prev={q.prev_close} digits={priceDigits(q.s)} /></div><Change pct={q.chg_pct} /></div>
  const why = err ? (err.code === 'no_trade' ? '停牌' : err.code === 'stale' ? '已过期' : '--') : q ? '已过期' : '--'
  return <div class="m-quote muted" title={err ? err.message : ''}>{why}</div>
}

// 近 20 日收盘价（表格里的走势小图）；同一页面内按代码缓存，不重复请求
const sparkCache = {}
const IND_COLORS = ['var(--dom-trade)', 'var(--dom-market)', 'var(--dom-research)', 'var(--dom-create)', 'var(--n-5)', 'var(--n-6)']
function useSparks(syms) {
  const [, tick] = useState(0)
  const key = syms.join(',')
  useEffect(() => {
    let alive = true
    syms.filter((s) => !(s in sparkCache)).forEach((s) => {
      sparkCache[s] = null
      authApi.get('/api/v1/bars/1d/' + s + '?limit=20').then((b) => { sparkCache[s] = b.close || [] })
        .catch(() => { sparkCache[s] = [] }).then(() => { if (alive) tick((x) => x + 1) })
    })
    return () => { alive = false }
  }, [key])
  return sparkCache
}

function removeHolding(r, load) {
  confirmDialog({ title: '删除持仓', body: '从持仓里删除「' + (r.name || r.symbol) + '」？这是改录入错误用的；真卖出了请用「卖出」记账。台账会保留这次删除的记录。', ok: '删除', danger: true })
    .then((ok) => ok && fetchJSON('DELETE', '/api/v1/me/holdings/' + r.symbol).then(load).catch((e) => toast(e.message)))
}
function removeWatch(w, load) {
  fetchJSON('DELETE', '/api/v1/me/watchlist/' + w.symbol).then(load).catch((e) => toast(e.message))
}

const sgn = (v, d) => (v == null ? '--' : (v > 0 ? '+' : '') + n2(v, d))
// 北京时间：今天（YYYY-MM-DD）、时间戳显示成「2026-11-27 14:05」（本机时区不是北京时间，不用本地时间）
const bjToday = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
const bjTime = (v) => {
  const t = Date.parse(String(v || '').replace(/(\.\d{3})\d+/, '$1'))
  return isNaN(t) ? String(v || '').slice(0, 16).replace('T', ' ') : new Date(t + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ')
}
const noteCount = (x) => (x.notes && x.notes.count) || 0

// 必填项：标签后面带红色星号（.field.req）
const ReqField = ({ label, hint, error, children }) => (
  <div class="field req"><label>{label}</label>{children}{error ? <div class="err" role="alert">{error}</div> : hint ? <div class="hint">{hint}</div> : null}</div>
)

// ---------------------------------------------------------------- 排序
// 表头排序：点一下升序，再点降序，第三下回到手动顺序；缺值不论升降都排最后。只是看，不改手动顺序。
function useHeadSort() {
  const [sort, setSort] = useState(null)
  const click = (k) => setSort((s) => (!s || s.key !== k ? { key: k, dir: 1 } : s.dir === 1 ? { key: k, dir: -1 } : null))
  return [sort, click]
}
const blank = (v) => v == null || v === '' || (typeof v === 'number' && isNaN(v))
function sortRows(rows, sort, getters) {
  const get = sort && getters[sort.key]
  if (!get) return rows
  return rows.map((r, i) => [r, i]).sort((a, b) => {
    const x = get(a[0]), y = get(b[0])
    if (blank(x) || blank(y)) return (blank(x) - blank(y)) || a[1] - b[1]
    const c = typeof x === 'string' ? x.localeCompare(y, 'zh-CN') : x - y
    return c * sort.dir || a[1] - b[1]
  }).map((p) => p[0])
}
function SortTh({ k, sort, onSort, num, title, children }) {
  const on = sort && sort.key === k
  return (
    <th class={'sortable' + (num ? ' num' : '') + (on ? ' sorted' : '')} tabIndex={0} title={title || '点击排序：升序 → 降序 → 回到手动顺序'}
      aria-sort={on ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'}
      onClick={() => onSort(k)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSort(k) } }}>
      {children}<span class="sort-ind">{on ? (sort.dir === 1 ? ' ↑' : ' ↓') : ''}</span>
    </th>
  )
}
// ---------------------------------------------------------------- 勾选（诊断卡片只诊断勾选的）
// 记在本机（按账号分开）。持仓默认全选，记的是「没勾的」，新加的持仓自动勾上；观察池默认不勾，记的是「勾了的」（同旧系统）。
// 读写本机存储失败就当没记过。返回 [勾选的代码集合, 切换一只, 全选或全不选]
function usePick(page, symbols, allByDefault) {
  const uid = auth.me ? auth.me.id : 0
  const key = 'atlas.pick.' + page + '.' + uid
  const [saved, setSaved] = useState(() => {
    try { const a = JSON.parse(localStorage.getItem(key) || '[]'); return Array.isArray(a) ? a : [] } catch (e) { return [] }
  })
  const keep = (a) => { setSaved(a); try { localStorage.setItem(key, JSON.stringify(a)) } catch (e) { /* 存不了只影响下次默认 */ } }
  const has = (s) => (saved.indexOf(s) >= 0) !== !!allByDefault
  const picked = symbols.filter(has)
  const toggle = (s) => keep(saved.indexOf(s) >= 0 ? saved.filter((x) => x !== s) : saved.filter((x) => symbols.indexOf(x) >= 0).concat([s]))
  const setAll = (on) => keep(on === !!allByDefault ? [] : symbols.slice())
  return [picked, toggle, setAll]
}
function PickAll({ picked, total, onAll, what }) {
  const all = total > 0 && picked.length === total
  const part = picked.length > 0 && !all
  return <input type="checkbox" class="pick-box" checked={all} ref={(el) => { if (el) el.indeterminate = part }}
    title={'全选 / 全不选（已勾 ' + picked.length + ' / ' + total + ' 只）'} aria-label={'全选' + what} onChange={() => onAll(!all)} />
}
function PickOne({ on, onToggle, name, tip }) {
  return <input type="checkbox" class="pick-box" checked={on} title={tip} aria-label={'勾选 ' + name} onChange={onToggle} />
}

// 手动顺序：置顶、上移、下移、置底
function moveSym(list, sym, how) {
  const a = list.slice()
  const i = a.indexOf(sym)
  if (i < 0) return a
  a.splice(i, 1)
  const j = how === 'top' ? 0 : how === 'bottom' ? a.length : how === 'up' ? Math.max(0, i - 1) : Math.min(a.length, i + 1)
  a.splice(j, 0, sym)
  return a
}
// 先在界面上挪，再告诉后端；失败就回滚并提示
function reorder(url, key, data, setData, load, sym, how) {
  const before = data[key]
  const order = moveSym(before.map((x) => x.symbol), sym, how)
  const by = {}
  before.forEach((x) => { by[x.symbol] = x })
  setData(Object.assign({}, data, { [key]: order.map((s) => by[s]) }))
  fetchJSON('POST', url, { symbols: order }).catch((e) => { setData(data); toast('调整顺序没成功：' + e.message); load() })
}
const moveItems = (i, n, sorted, go) => [
  sorted ? { note: '正按表头排序，再点表头回到手动顺序后才能调整' } : null,
  { label: '置顶', disabled: sorted || i === 0, onClick: () => go('top') },
  { label: '上移', disabled: sorted || i === 0, onClick: () => go('up') },
  { label: '下移', disabled: sorted || i === n - 1, onClick: () => go('down') },
  { label: '置底', disabled: sorted || i === n - 1, onClick: () => go('bottom') },
]

// 行末「⋯」菜单：用 fixed 定位，不被表格的滚动区裁掉；点外面、Esc、滚动时关闭
function RowMenu({ items, label }) {
  const [pos, setPos] = useState(null)
  const btn = useRef(null)
  const pop = useRef(null)
  useEffect(() => {
    if (!pos) return undefined
    const off = (e) => { if (pop.current && !pop.current.contains(e.target) && btn.current && !btn.current.contains(e.target)) setPos(null) }
    const esc = (e) => { if (e.key === 'Escape') setPos(null) }
    const close = () => setPos(null)
    document.addEventListener('mousedown', off)
    document.addEventListener('touchstart', off)
    document.addEventListener('keydown', esc)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('mousedown', off)
      document.removeEventListener('touchstart', off)
      document.removeEventListener('keydown', esc)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [pos])
  const list = items.filter(Boolean)
  const toggle = () => {
    if (pos) { setPos(null); return }
    const r = btn.current.getBoundingClientRect()
    const h = list.length * 34 + 16
    const up = r.bottom + h > window.innerHeight - 8 && r.top > h
    setPos({ right: Math.max(8, window.innerWidth - r.right), top: up ? null : r.bottom + 4, bottom: up ? window.innerHeight - r.top + 4 : null })
  }
  return (
    <span class="row-menu">
      <button type="button" class="act row-menu-btn" ref={btn} aria-haspopup="menu" aria-expanded={pos ? 'true' : 'false'} aria-label={label || '更多操作'} title="更多操作" onClick={toggle}>⋯</button>
      {pos && <div class="row-menu-pop" role="menu" ref={pop} style={{ right: pos.right + 'px', top: pos.top == null ? 'auto' : pos.top + 'px', bottom: pos.bottom == null ? 'auto' : pos.bottom + 'px' }}>
        {list.map((it) => (it.sep ? <div class="row-menu-sep" /> : it.note ? <div class="row-menu-note">{it.note}</div>
          : it.href ? <a role="menuitem" class="row-menu-i" href={it.href} onClick={() => setPos(null)}>{it.label}</a>
            : <button type="button" role="menuitem" class={'row-menu-i' + (it.danger ? ' danger' : '')} disabled={it.disabled} onClick={() => { setPos(null); it.onClick() }}>{it.label}</button>))}
      </div>}
    </span>
  )
}

// ---------------------------------------------------------------- 个股复盘笔记（持仓、观察池共用一本，按股票记）
function NotesDrawer({ stock, onClose, onChanged }) {
  const [items, setItems] = useState(null)
  const [err, setErr] = useState(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [legacy, setLegacy] = useState(stock.legacy || '')
  const load = () => authApi.get('/api/v1/me/stock-notes?symbol=' + stock.symbol + '&limit=100').then((o) => { setItems(o.items || []); setErr(null) }).catch(setErr)
  useEffect(() => { setItems(null); load() }, [stock.symbol])
  const changed = () => { load(); if (onChanged) onChanged() }
  const save = () => {
    const t = text.trim()
    if (!t) { toast('先写点内容再保存'); return }
    if (t.length > 1000) { toast('一条笔记最多 1000 字'); return }
    setBusy(true)
    authApi.post('/api/v1/me/stock-notes', { symbol: stock.symbol, content: t }).then(() => { setText(''); toast('笔记已保存'); changed() })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const del = (it) => confirmDialog({ title: '删除这条笔记', body: bjTime(it.created_at) + ' 写的这条笔记删除后不再显示。', ok: '删除', danger: true })
    .then((ok) => ok && authApi.del('/api/v1/me/stock-notes/' + it.id).then(changed).catch((e) => toast(e.message)))
  // 观察池原来的单条「备注」：可以存成一条笔记（存好后清掉旧备注），不存就一直显示在这里
  const keepLegacy = () => {
    setBusy(true)
    authApi.post('/api/v1/me/stock-notes', { symbol: stock.symbol, content: legacy.slice(0, 1000) })
      .then(() => fetchPatch('/api/v1/me/watchlist/' + stock.symbol, { note: '' })).then(() => { setLegacy(''); toast('已存为一条笔记'); changed() })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  return (
    // 抽屉加 notes-drawer：手机上占满全屏（平台 Drawer 默认 92vw；抽屉画在 body 下，样式不能靠外层）
    <div class="notes-host"><Drawer open cls="notes-drawer" title={(stock.name ? stock.name + ' ' : '') + stock.symbol.slice(2) + ' · 复盘笔记'} onClose={onClose}>
      <div class="vs-4 note-drawer" data-notes={stock.symbol}>
        <div class="vs-2">
          <textarea class="input note-input" rows={5} maxLength={1000} value={text} disabled={busy} placeholder="为什么买 / 计划怎么卖 / 今天的复盘…"
            onInput={(e) => setText(e.currentTarget.value)} onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save() } }} />
          <div class="row between"><span class="small muted tnum">{text.length} / 1000 · Ctrl+Enter 保存</span><Button kind="primary" onClick={save} disabled={busy}>保存</Button></div>
        </div>
        {legacy ? <Callout tone="muted" title="原来的备注">
          <div class="note-body">{legacy}</div>
          <div class="mt-2"><Button size="sm" onClick={keepLegacy} disabled={busy}>存为一条笔记</Button></div>
        </Callout> : null}
        <div>
          <div class="small muted" style={{ marginBottom: 8 }}>{items ? (items.length ? '共 ' + items.length + ' 条' + (items.length >= 100 ? '（只显示最近 100 条）' : '') + ' · 新的在上面 · ' : '') : ''}持仓和观察池共用这本笔记</div>
          {err ? <ErrorState error={err} onRetry={load} /> : !items ? <Skeleton height={60} /> : !items.length
            ? <Empty title="还没有笔记">写下买入理由、卖出计划和每天的复盘，以后回头看。</Empty>
            : <ul class="note-list">{items.map((it) => (
              <li class="note-item">
                <div class="row between"><span class="small muted tnum">{bjTime(it.created_at)}</span><Act danger onClick={() => del(it)}>删除</Act></div>
                <div class="note-body">{it.content}</div>
              </li>
            ))}</ul>}
        </div>
      </div>
    </Drawer></div>
  )
}
const NoteAct = ({ x, onClick }) => {
  const n = noteCount(x)
  return <Act onClick={onClick} title={n ? '共 ' + n + ' 条复盘笔记' : '写复盘笔记'}>笔记{n ? <span class="note-n tnum"> {n}</span> : null}</Act>
}

// ---------------------------------------------------------------- 卖出（只记账，系统不下单）
function SellModal({ r, onClose, onDone }) {
  const held = Number(r.shares)
  const [f, setF] = useState({ price: r.q ? String(r.q.price) : '', shares: String(held), date: bjToday(), note: '' })
  const [err, setErr] = useState({})
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setF(Object.assign({}, f, { [k]: e.currentTarget.value }))
  const price = Number(f.price), qty = Number(f.shares)
  const okP = String(f.price).trim() !== '' && isFinite(price) && price > 0
  const okS = /^\d+$/.test(String(f.shares).trim()) && qty > 0 && qty <= held
  const pnl = okP && okS ? (price - r.cost) * qty : null
  const pct = okP && r.cost > 0 ? (price - r.cost) / r.cost * 100 : null
  const submit = (e) => {
    if (e) e.preventDefault()
    const bad = {}
    if (!okP) bad.price = '卖出价格要大于 0'
    if (!okS) bad.shares = qty > held ? '不能超过持有的 ' + n2(held, 0) + ' 股' : '卖出股数要是大于 0 的整数'
    if (!f.date) bad.date = '选一个卖出日期'
    setErr(bad)
    if (Object.keys(bad).length) return
    setBusy(true)
    fetchJSON('POST', '/api/v1/me/holdings/' + r.symbol + '/sell', { price: price, shares: qty, date: f.date, note: f.note.trim() })
      .then((o) => {
        toast('已写入台账 · 盈亏 ' + sgn(o.pnl) + ' 元' + (o.profit_pct != null ? '（' + sgn(o.profit_pct * 100) + '%）' : ''))
        onDone()
      }).catch((ex) => { setErr({ form: ex.message }); setBusy(false) })
  }
  const left = okS ? held - qty : null
  return (
    <Modal open title={'卖出 ' + (r.name ? r.name + ' ' : '') + r.symbol.slice(2)} onClose={onClose} footer={[
      <Button onClick={onClose}>取消</Button>,
      <Button kind="primary" onClick={submit} disabled={busy}>写入台账（不下单）</Button>]}>
      <form class="vs-3" onSubmit={submit} noValidate data-sell={r.symbol}>
        <Callout tone="warn">只写入台账，系统不下单；价格预填现价，按实际成交价改。</Callout>
        <div class="sell-grid">
          <ReqField label="卖出价格（元）" error={err.price} hint={r.q ? '现价 ' + n2(r.q.price, 3) + ' · 成本 ' + n2(r.cost, 3) : '取不到当前报价，请填实际成交价'}>
            <Input type="number" step="0.001" min="0" inputMode="decimal" value={f.price} invalid={!!err.price} onInput={set('price')} autoFocus={!r.q} />
          </ReqField>
          <ReqField label="卖出股数" error={err.shares} hint={'持有 ' + n2(held, 0) + ' 股' + (left == null ? '' : left > 0 ? ' · 卖后剩 ' + n2(left, 0) + ' 股' : ' · 全部卖出，移出持仓')}>
            <div class="row sell-qty"><Input type="number" step="100" min="1" inputMode="numeric" value={f.shares} invalid={!!err.shares} onInput={set('shares')} />
              <Button size="sm" kind="ghost" onClick={() => setF(Object.assign({}, f, { shares: String(held) }))}>全部</Button></div>
          </ReqField>
          <ReqField label="卖出日期" error={err.date}><DateInput value={f.date} max={bjToday()} onChange={(d) => setF(Object.assign({}, f, { date: d }))} /></ReqField>
          <Field label="备注（选填）"><Input maxLength={80} value={f.note} onInput={set('note')} placeholder="例如：到目标位，分批止盈" /></Field>
        </div>
        <div class="sell-sum small">
          <span class="muted">按这个价格：</span>{pnl == null ? <span class="muted">填好价格和股数后显示盈亏</span>
            : [<span>盈亏 </span>, <b class={'tnum ' + sign(pnl)}>{sgn(pnl)} 元</b>, pct != null ? <span class={'tnum ' + sign(pct)}>（利润率 {sgn(pct)}%）</span> : null]}
          <div class="muted">不含手续费和印花税。</div>
        </div>
        {err.form && <div class="err small" role="alert">{err.form}</div>}
      </form>
    </Modal>
  )
}

// ---------------------------------------------------------------- 我的持仓
export function HoldingsPage() {
  const me = useMe()
  if (!me) return <NeedLogin page="holdings" title="我的持仓" />
  return <Holdings />
}

// 表头可排序的列：取值
const HOLD_SORT = {
  stock: (r) => r.symbol.slice(2),
  price: (r) => (r.q ? r.q.chg_pct : null),
  pnl: (r) => r.pnlPct,
  mv: (r) => r.mv,
  cost: (r) => r.cost,
  buy: (r) => r.buy_date || null,
}

function Holdings() {
  const [data, error, load, setData] = useLoad('/api/v1/me/holdings')
  const [adding, setAdding] = useState(null)
  const [selling, setSelling] = useState(null)
  const [noting, setNoting] = useState(null)
  const [sort, onSort] = useHeadSort()
  const syms = data ? data.holdings.map((h) => h.symbol) : []
  const { quotes, errors } = useQuotes(syms)
  const pc = usePluginColumns('holdings', [data])          // 插件的列（例如持仓价位：止损、压力位、支撑位）
  const sparks = useSparks(syms)
  const [picked, togglePick, pickAll] = usePick('holdings', syms, true)      // 勾选：AI 持仓诊断只诊断勾选的
  const head = (sub, act) => (
    <div class="page-head"><div><NavTitle route="holdings" title="我的持仓" />{sub && <div class="sub">{sub}</div>}</div>{act}</div>
  )
  if (error) return <div data-page="holdings">{head()}<Card><ErrorState error={error} onRetry={load} /></Card></div>
  if (!data) return <div data-page="holdings">{head()}<Card><Skeleton height={120} /></Card></div>

  const rows = data.holdings.map((h) => {
    const q = quotes[h.symbol] && fresh(quotes[h.symbol]) ? quotes[h.symbol] : null
    const mv = q ? q.price * h.shares : null
    return Object.assign({}, h, { q: q, mv: mv, pnl: q ? (q.price - h.cost) * h.shares : null,
      pnlPct: q && h.cost > 0 ? (q.price / h.cost - 1) * 100 : null, today: q ? (q.price - q.prev_close) * h.shares : null })
  })
  const shown = sortRows(rows, sort, HOLD_SORT)
  const priced = rows.filter((r) => r.mv != null)
  const allPriced = priced.length === rows.length
  const sum = (k) => priced.reduce((a, r) => a + r[k], 0)
  const mv = rows.length && allPriced ? sum('mv') : null
  const total = data.meta && data.meta.total_asset
  const byInd = {}
  priced.forEach((r) => { const k = r.kind === 'index' ? '指数' : (r.industry || '未分类'); byInd[k] = (byInd[k] || 0) + r.mv })
  const inds = Object.keys(byInd).sort((a, b) => byInd[b] - byInd[a])
  const phase = priced.length ? PHASE[priced[0].q.phase] : ''
  const doPatch = (sym, body) => fetchPatch('/api/v1/me/holdings/' + sym, body).then(load)
  const narrow = pc.has                          // 有插件的列时（列还没取回来按上次的，不先窄后宽）「占比」并到市值下面一行、不显示走势小图，整表不出横向滚动条
  const miss = rows.length - priced.length
  const pmv = priced.length ? sum('mv') : null                       // 有报价部分的市值
  const pnl = priced.length ? sum('pnl') : null, today = priced.length ? sum('today') : null
  const cost = priced.reduce((a, r) => a + r.cost * r.shares, 0)
  const pos = mv != null && total ? mv / total * 100 : null
  const loading = rows.filter((r) => !errors[r.symbol] && !(quotes[r.symbol] && fresh(quotes[r.symbol]))).length   // 报价在取或在更新
  const missNote = loading ? '正在更新 ' + loading + ' 只的报价…' : miss ? miss + ' 只暂时没有报价，未计入' : ''
  const maxPct = Math.max.apply(null, priced.map((r) => Math.abs(r.pnlPct || 0)).concat([1]))
  const wins = priced.filter((r) => r.pnl > 0).length, loses = priced.filter((r) => r.pnl < 0).length
  const top = priced.length && mv ? priced.reduce((a, r) => (r.mv > a.mv ? r : a), priced[0]) : null
  const order = syms                                                 // 手动顺序（后端按 pos 排好的）
  const go = (sym) => (how) => reorder('/api/v1/me/holdings/order', 'holdings', data, setData, load, sym, how)
  // 行内操作：卖出、笔记、⋯（排序、台账、删除）
  const acts = (r) => [
    <Act onClick={() => setSelling(r)} title="只写入台账，系统不下单">卖出</Act>,
    <NoteAct x={r} onClick={() => setNoting(r)} />,
    <RowMenu label={'更多操作：' + (r.name || r.symbol)} items={moveItems(order.indexOf(r.symbol), order.length, !!sort, go(r.symbol)).concat([
      { sep: true },
      { label: '持仓台账', href: '#/holding-log?symbol=' + r.symbol },
      { label: '删除（录错了）', danger: true, onClick: () => removeHolding(r, load) }])} />]
  const st = { sort: sort, onSort: onSort }
  const pickBox = (r) => <PickOne on={picked.indexOf(r.symbol) >= 0} onToggle={() => togglePick(r.symbol)} name={r.name || r.symbol} tip="勾选后持仓诊断只诊断勾选的股票" />

  return (
    <div data-page="holdings">
      {head(rows.length + ' / ' + data.capacity + ' 只' + (phase ? ' · ' + phase : '') + ' · 只记账算盈亏，不接券商',
        <Button kind="primary" icon="plus" onClick={() => setAdding({})} data-help="holdings-add">添加持仓</Button>)}
      <div class="card metrics mb" data-metrics="holdings">
        <div><div class="k">总资产（元）</div><div class="v"><EditCell value={total} display={total != null ? n2(total) : '点击填写'} type="number" width={150}
          onSave={(v) => fetchJSON('PUT', '/api/v1/me/portfolio', { total_asset: v === '' ? null : Number(v), cash: data.meta ? data.meta.cash : null }).then(load)} /></div>
          <div class="s">可用资金 {mv != null && total != null ? n2(total - mv) : '--'}</div></div>
        <div><div class="k">今日盈亏（元）</div><div class={'v ' + sign(today)}>{sgn(today)}</div>
          <div class="s">{missNote || (today != null && pmv ? sgn(today / (pmv - today) * 100) + '%' : '')}</div></div>
        <div><div class="k">浮动盈亏（元）</div><div class={'v ' + sign(pnl)}>{sgn(pnl)}</div>
          <div class="s">{pnl != null && cost > 0 ? sgn(pnl / cost * 100) + '%' : ''}{wins + loses ? ' · 盈 ' + wins + ' 亏 ' + loses : ''}{miss ? ' · ' + missNote : ''}</div></div>
        <div><div class="k">仓位</div><div class="v">{pos != null ? n2(pos, 1) + '%' : '--'}</div>
          <div class="pbar" style={{ margin: '6px 0 4px' }}><span style={{ width: Math.min(100, pos || 0) + '%' }} /></div>
          <div class="s">持仓市值 {mv != null ? n2(mv) : rows.length ? (pmv != null ? n2(pmv) + '（不全）' : '--') : '0.00'}</div></div>
      </div>
      {adding && <AddHolding held={syms} onDone={() => { setAdding(null); load() }} onCancel={() => setAdding(null)} />}
      {selling && <SellModal r={selling} onClose={() => setSelling(null)} onDone={() => { setSelling(null); load() }} />}
      {noting && <NotesDrawer stock={noting} onClose={() => setNoting(null)} onChanged={load} />}
      <ColumnNotice cols={pc.cols} onConfirm={pc.confirm} setOption={pc.setOption} />
      <div class={'grid ' + (narrow ? 'gap-col' : 'cols-3-1')}>
        <Card flush data-help="holdings-table">
          {!rows.length ? <Empty title="还没有持仓" action={<Button kind="primary" onClick={() => setAdding({})}>添加第一只</Button>}>持仓只用来记账和算盈亏，不接券商。</Empty> : (
            [<div class="tbl-wrap desk-only"><table class={'tbl hold-tbl' + (narrow ? ' has-cols' : '')}>
              <thead><tr><th class="pick"><PickAll picked={picked} total={rows.length} onAll={pickAll} what="持仓" /></th><SortTh k="stock" {...st} title="按代码排序">股票</SortTh><SortTh k="price" num {...st} title="按今日涨跌幅排序">现价 · 今日</SortTh>{narrow ? null : <th class="spark-cell">近 20 日</th>}
                <SortTh k="pnl" {...st} title="按盈亏比例排序">持仓盈亏</SortTh><SortTh k="mv" {...st} title="按市值排序">占比 · 市值</SortTh>
                <SortTh k="cost" num {...st} title="按成本价排序">成本 · 股数</SortTh><ColumnHeads cols={pc.cols} /><SortTh k="buy" {...st} title="按买入日期排序">买入</SortTh><th class="acts">操作</th></tr></thead>
              <tbody>{shown.map((r) => (
                <tr data-symbol={r.symbol}>
                  <td class="pick">{pickBox(r)}</td>
                  <td class="name-cell"><div class="nm"><KLink s={r.symbol} n={r.name} /></div><div class="muted small tnum">{r.symbol.slice(2)}{r.kind === 'index' ? ' · 指数' : r.industry ? ' · ' + r.industry : ''}{r.status && r.status !== 'active' ? ' · 停牌' : ''}</div></td>
                  <PriceCell q={quotes[r.symbol]} err={errors[r.symbol]} today={r.today} />
                  {narrow ? null : <td class="spark-cell">{sparks[r.symbol] && sparks[r.symbol].length > 1 ? <Sparkline data={sparks[r.symbol]} width={80} height={26} /> : <span class="muted small">--</span>}</td>}
                  <td class="pnl-cell">{r.pnl == null ? <span class="muted">--</span> : [
                    <div class={'tnum ' + sign(r.pnl)}><b>{sgn(r.pnl)}</b> {r.pnlPct != null ? sgn(r.pnlPct) + '%' : ''}</div>,
                    <div class="dbar"><span class={r.pnl >= 0 ? 'up' : 'down'} style={r.pnl >= 0 ? { left: '50%', width: Math.abs(r.pnlPct || 0) / maxPct * 50 + '%' } : { right: '50%', width: Math.abs(r.pnlPct || 0) / maxPct * 50 + '%' }} /><b /></div>]}</td>
                  <td class="weight-cell">{r.mv != null && pmv ? [narrow ? <div class="tnum">{n2(r.mv / pmv * 100, 1) + '%'}<div class="muted small">{n2(r.mv, 0)}</div></div>
                    : <div class="tnum">{n2(r.mv / pmv * 100, 1) + '%'} <span class="muted small">{n2(r.mv, 0)}</span></div>,
                    <div class="pbar dark"><span style={{ width: (r.mv / pmv * 100) + '%' }} /></div>] : <span class="muted">--</span>}</td>
                  <td class="num cs-cell"><div><EditCell value={r.cost} display={n2(r.cost, 3)} type="number" onSave={(v) => doPatch(r.symbol, { cost: Number(v) })} /></div>
                    <div class="small muted"><EditCell value={r.shares} display={n2(r.shares, 0) + ' 股'} type="number" onSave={(v) => doPatch(r.symbol, { shares: Number(v) })} /></div></td>
                  <ColumnCells cols={pc.cols} rows={pc.rows} symbol={r.symbol} price={r.q ? r.q.price : null} />
                  <td class="tnum small nowrap"><EditCell value={r.buy_date || ''} display={fmtDay(r.buy_date)} type="date" width={130} onSave={(v) => doPatch(r.symbol, { buy_date: v || null })} /></td>
                  <td class="acts">{acts(r)}</td>
                </tr>
              ))}</tbody>
            </table></div>,
            // 手机：卡片（8.3「列表改卡片」）。上面是名称和现价，中间成本、股数、市值（成本和股数点一下就能改），下面盈亏
            <div class="m-cards" data-cards="holdings"><label class="m-pick-all small muted"><PickAll picked={picked} total={rows.length} onAll={pickAll} what="持仓" />全选（已勾 {picked.length} 只）</label>{shown.map((r) => (
              <div class="m-card" data-symbol={r.symbol}>
                <div class="m-card-h">
                  <span class="m-pick">{pickBox(r)}</span>
                  <div class="grow"><b><KLink s={r.symbol} n={r.name} /></b><div class="muted small tnum">{r.symbol.slice(2)}{r.kind === 'index' ? ' · 指数' : r.industry ? ' · ' + r.industry : ''}{r.status && r.status !== 'active' ? ' · 停牌' : ''}</div></div>
                  <QuoteBlock q={quotes[r.symbol]} err={errors[r.symbol]} />
                </div>
                <div class="m-card-g">
                  <div><span class="label">成本</span><EditCell value={r.cost} display={n2(r.cost, 3)} type="number" onSave={(v) => doPatch(r.symbol, { cost: Number(v) })} /></div>
                  <div><span class="label">股数</span><EditCell value={r.shares} display={n2(r.shares, 0)} type="number" onSave={(v) => doPatch(r.symbol, { shares: Number(v) })} /></div>
                  <div><span class="label">市值</span><span class="tnum">{n2(r.mv)}</span></div>
                  <div><span class="label">浮动盈亏</span><span class={'tnum ' + sign(r.pnl)}>{n2(r.pnl)}{r.pnlPct != null ? ' (' + (r.pnlPct > 0 ? '+' : '') + n2(r.pnlPct) + '%)' : ''}</span></div>
                  <div><span class="label">今日盈亏</span><span class={'tnum ' + sign(r.today)}>{n2(r.today)}</span></div>
                  <div><span class="label">占比</span><span class="tnum">{r.mv != null && mv ? n2(r.mv / mv * 100, 1) + '%' : '--'}</span></div>
                </div>
                <ColumnGrid cols={pc.cols} rows={pc.rows} symbol={r.symbol} price={r.q ? r.q.price : null} />
                <div class="m-card-f">
                  <span class="muted small">买入</span><EditCell value={r.buy_date || ''} display={fmtDay(r.buy_date)} type="date" width={130} onSave={(v) => doPatch(r.symbol, { buy_date: v || null })} />
                  <span class="grow" />
                  <span class="acts">{acts(r)}</span>
                </div>
              </div>
            ))}</div>]
          )}
        </Card>
        <div class="vs-3">
          <Card title="市值构成（按行业）">
            {!inds.length ? <div class="small muted">有报价的持仓才计入</div> : (
              <ul class="bars">{inds.map((k, i) => {
                const pct = byInd[k] / sum('mv') * 100
                return <li><div class="row between small"><span>{k}</span><span class="tnum">{n2(pct, 1)}%</span></div><div class="pbar ind"><span style={{ width: pct + '%', background: IND_COLORS[i % IND_COLORS.length] }} /></div></li>
              })}</ul>
            )}
            {priced.length < rows.length && rows.length > 0 && <div class="small muted" style={{ marginTop: 8 }}>{rows.length - priced.length} 只暂时没有有效报价，未计入</div>}
          </Card>
          {rows.length > 0 && <PluginCards place="holdings" gridClass="vs-3" selection={{ symbols: picked, total: rows.length }} />}
          {top && <Card title="持仓结构">
            <dl class="kv-list small">
              <div><dt>最大单只</dt><dd><StockLink s={top.symbol} n={top.name} /> <span class="tnum">{n2(top.mv / mv * 100, 1)}%</span></dd></div>
              <div><dt>前三只合计</dt><dd class="tnum">{n2(priced.slice().sort((a, b) => b.mv - a.mv).slice(0, 3).reduce((a, r) => a + r.mv, 0) / mv * 100, 1)}%</dd></div>
              <div><dt>行业数</dt><dd class="tnum">{inds.length}</dd></div>
              <div><dt>盈利 / 亏损</dt><dd class="tnum"><span class="rise">{wins}</span> / <span class="fall">{loses}</span></dd></div>
            </dl>
          </Card>}
        </div>
      </div>
    </div>
  )
}

// 写操作：PUT / PATCH / DELETE 也走同一套 CSRF 头
function fetchJSON(method, url, body) {
  return authApi.send(method, url, body)
}
function fetchPatch(url, body) { return fetchJSON('PATCH', url, body) }

// 添加持仓：选好股票后成本价预填现价（取不到就留空并说明）；成本价、股数必填，股数是大于 0 的整数
function AddHolding({ held, onDone, onCancel }) {
  const [sec, setSec] = useState(null)
  const [f, setF] = useState({ cost: '', shares: '', buy_date: '' })
  const [err, setErr] = useState({})
  const [qh, setQh] = useState(null)                 // 现价预填的状态：loading / ok / miss
  const [busy, setBusy] = useState(false)
  const typed = useRef(false)                        // 成本价是用户自己填的就不再覆盖
  const cur = useRef('')
  const set = (k) => (e) => { if (k === 'cost') typed.current = true; setF(Object.assign({}, f, { [k]: e.currentTarget.value })) }
  const pick = (it) => {
    setSec(it); setErr({})
    cur.current = it.symbol
    setQh({ s: 'loading' })
    fetch('/api/v1/quotes?symbols=' + it.symbol, { credentials: 'same-origin', cache: 'no-store' }).then((r) => r.json()).then((o) => {
      if (cur.current !== it.symbol) return
      const q = o.data && o.data[it.symbol]
      if (q && fresh(q) && q.price > 0) {
        if (!typed.current) setF((x) => Object.assign({}, x, { cost: String(q.price) }))
        setQh({ s: 'ok', price: q.price })
      } else {
        const e = o.errors && o.errors[it.symbol]
        setQh({ s: 'miss', why: e ? cleanMessage(e.message) : q ? '报价已过期' : '没有报价' })
      }
    }).catch(() => { if (cur.current === it.symbol) setQh({ s: 'miss', why: '报价接口没有响应' }) })
  }
  const costN = Number(f.cost), sharesS = String(f.shares).trim()
  const submit = (e) => {
    e.preventDefault()
    const bad = {}
    if (!sec) bad.sec = '先选一只股票或指数'
    else if ((held || []).indexOf(sec.symbol) >= 0) bad.sec = sec.name + ' 已经在持仓里了，请直接修改'
    if (String(f.cost).trim() === '' || !isFinite(costN) || costN <= 0) bad.cost = '成本价要大于 0'
    if (!/^\d+$/.test(sharesS) || Number(sharesS) <= 0) bad.shares = '股数要是大于 0 的整数'
    setErr(bad)
    if (Object.keys(bad).length) return
    setBusy(true)
    fetchJSON('POST', '/api/v1/me/holdings', { symbol: sec.symbol, cost: costN, shares: Number(sharesS), buy_date: f.buy_date || null })
      .then(onDone).catch((ex) => { setErr({ form: ex.message }); setBusy(false) })
  }
  const costHint = !sec ? '选好股票后自动填现价' : !qh || qh.s === 'loading' ? '正在取现价…'
    : qh.s === 'ok' ? '已预填现价 ' + n2(qh.price, 3) + '，按实际成本改' : '取不到当前报价（' + qh.why + '），请手动填写'
  const lot = /^\d+$/.test(sharesS) && Number(sharesS) > 0 && Number(sharesS) % 100 !== 0 && sec && sec.kind !== 'index'
  return (
    <Card class="mb"><form class="row wrap hs-3 add-form add-holding" onSubmit={submit} noValidate data-add="holding">
      <ReqField label="股票或指数" error={err.sec}><StockPicker onPick={pick} /></ReqField>
      <ReqField label="成本价（元）" error={err.cost} hint={costHint}><Input type="number" step="0.001" min="0" inputMode="decimal" value={f.cost} invalid={!!err.cost} onInput={set('cost')} style={{ width: 130 }} /></ReqField>
      <ReqField label="股数" error={err.shares} hint={lot ? 'A 股一般按 100 股的整数倍买卖' : '大于 0 的整数，如 100'}><Input type="number" step="100" min="1" inputMode="numeric" value={f.shares} invalid={!!err.shares} onInput={set('shares')} style={{ width: 120 }} /></ReqField>
      <Field label="买入日期（选填）" hint=" "><DateInput value={f.buy_date} max={bjToday()} placeholder="选择日期" onChange={(d) => setF(Object.assign({}, f, { buy_date: d }))} /></Field>
      <div class="row hs-2 add-actions"><Button kind="primary" type="submit" disabled={busy}>保存</Button><Button onClick={onCancel}>取消</Button></div>
      {err.form && <div class="err small" role="alert" style={{ width: '100%' }}>{err.form}</div>}
    </form></Card>
  )
}

// ---------------------------------------------------------------- 观察池
export function WatchlistPage() {
  const me = useMe()
  if (!me) return <NeedLogin page="watchlist" title="观察池" />
  return <Watchlist />
}

function Watchlist() {
  const [data, error, load, setData] = useLoad('/api/v1/me/watchlist')
  const [sec, setSec] = useState(null)
  const [source, setSource] = useState('')
  const [err, setErr] = useState('')
  const [noting, setNoting] = useState(null)
  const [sort, onSort] = useHeadSort()
  const { quotes, errors } = useQuotes(data ? data.items.map((x) => x.symbol) : [])
  const pc = usePluginColumns('watchlist', [data])          // 插件的列（例如买点诊断）
  const [picked, togglePick, pickAll] = usePick('watchlist', data ? data.items.map((x) => x.symbol) : [], false)   // 勾选：买点诊断只诊断勾选的
  if (error) return <div data-page="watchlist"><div class="page-h"><NavTitle route="watchlist" title="观察池" /></div><Card><ErrorState error={error} onRetry={load} /></Card></div>
  if (!data) return <div data-page="watchlist"><div class="page-h"><NavTitle route="watchlist" title="观察池" /></div><Card><Skeleton height={120} /></Card></div>
  const add = (e) => {
    e.preventDefault(); setErr('')
    if (!sec) { setErr('先选一只股票'); return }
    fetchJSON('POST', '/api/v1/me/watchlist', { symbol: sec.symbol, source: source || '手动' }).then(() => { setSec(null); setSource(''); load() }).catch((ex) => setErr(ex.message))
  }
  const upd = (sym, body) => fetchPatch('/api/v1/me/watchlist/' + sym, body).then(load)
  const narrow = pc.has                  // 有插件的列时（列还没取回来按上次的）：涨跌幅并到现价下面，目标上下沿、加入时间不占列（手机卡片里照常有）
  const fq = (sym) => (quotes[sym] && fresh(quotes[sym]) ? quotes[sym] : null)
  const qp = (sym) => { const q = fq(sym); return q ? q.price : null }
  const getters = {
    stock: (w) => w.symbol.slice(2),
    price: (w) => qp(w.symbol),
    chg: (w) => { const q = fq(w.symbol); return q ? q.chg_pct : null },
    source: (w) => w.source || null,
    low: (w) => w.target_low,
    high: (w) => w.target_high,
    added: (w) => w.created_at || null,
  }
  const shown = sortRows(data.items, sort, getters)
  const order = data.items.map((w) => w.symbol)
  const go = (sym) => (how) => reorder('/api/v1/me/watchlist/order', 'items', data, setData, load, sym, how)
  const open = (w) => setNoting(Object.assign({}, w, { legacy: w.note || '' }))
  const acts = (w) => [
    <NoteAct x={w} onClick={() => open(w)} />,
    <RowMenu label={'更多操作：' + (w.name || w.symbol)} items={moveItems(order.indexOf(w.symbol), order.length, !!sort, go(w.symbol)).concat([
      { sep: true },
      { label: '移出观察池', danger: true, onClick: () => removeWatch(w, load) }])} />]
  // 「备注」列：显示最新一条复盘笔记（悬停看全文，点开笔记）；还没有笔记时显示原来的单条备注。
  // 都没有时留空：写笔记用操作列的「笔记」按钮（原来这里也有一个「写笔记」，和操作列重复，2026-11-28 去掉）
  const notePeek = (w) => {
    const l = w.notes && w.notes.latest
    if (l) return <button type="button" class="note-peek" title={bjTime(l.created_at) + '\n' + l.content} onClick={() => open(w)}>{l.content}</button>
    if (w.note) return <button type="button" class="note-peek" title={'原来的备注：' + w.note} onClick={() => open(w)}>{w.note}</button>
    return <span class="muted">—</span>
  }
  const st = { sort: sort, onSort: onSort }
  const pickBox = (w) => <PickOne on={picked.indexOf(w.symbol) >= 0} onToggle={() => togglePick(w.symbol)} name={w.name || w.symbol} tip="勾选后买点诊断只诊断勾选的股票" />
  return (
    <div data-page="watchlist">
      <div class="page-h"><NavTitle route="watchlist" title="观察池" /><span class="muted small">{data.items.length} / {data.capacity} 只</span></div>
      <Card class="mb"><form class="row wrap hs-3 add-form" onSubmit={add}>
        <Field label="股票"><StockPicker onPick={setSec} /></Field>
        <Field label="加入来源"><Input value={source} onInput={(e) => setSource(e.currentTarget.value)} placeholder="手动" style={{ width: 200 }} /></Field>
        <div class="add-actions"><Button kind="primary" type="submit">加入观察池</Button></div>
      </form>
        {/* 提示放在整行下方，不再撑高「加入来源」那一格，三项顶部对齐 */}
        <div class="small muted mt-2">加入来源具体到「算法·买点」，例如：原著缠论·二买</div>
        {err && <div class="err small mt-2" role="alert">{err}</div>}
      </Card>
      {noting && <NotesDrawer stock={noting} onClose={() => setNoting(null)} onChanged={load} />}
      <ColumnNotice cols={pc.cols} onConfirm={pc.confirm} setOption={pc.setOption} />
      <Card flush class="mb" data-help="watch-table">
        {!data.items.length ? <Empty title="观察池是空的">按代码或名称添加你在跟踪的股票。</Empty> : (
          [<div class="tbl-wrap desk-only"><table class={'tbl watch-tbl' + (narrow ? ' has-cols' : '')}>
            <thead><tr><th class="pick"><PickAll picked={picked} total={data.items.length} onAll={pickAll} what="观察池" /></th><SortTh k="stock" {...st} title="按代码排序">股票</SortTh>
              {narrow ? <SortTh k="chg" num {...st} title="按涨跌幅排序">现价 · 涨跌</SortTh> : [<SortTh k="price" num {...st} title="按现价排序">现价</SortTh>, <SortTh k="chg" num {...st} title="按涨跌幅排序">涨跌幅</SortTh>]}
              <SortTh k="source" {...st} title="按加入来源排序">加入来源</SortTh>
              {narrow ? null : [<SortTh k="low" num {...st}>目标下沿</SortTh>, <SortTh k="high" num {...st}>目标上沿</SortTh>]}<ColumnHeads cols={pc.cols} /><th>备注 · 最新笔记</th>
              {narrow ? null : <SortTh k="added" {...st}>加入时间</SortTh>}<th class="acts">操作</th></tr></thead>
            <tbody>{shown.map((w) => (
              <tr data-symbol={w.symbol}>
                <td class="pick">{pickBox(w)}</td>
                <td><div><KLink s={w.symbol} n={w.name} /></div><div class="muted small tnum">{w.symbol.slice(2)}{w.kind === 'index' ? ' · 指数' : ''}</div></td>
                {narrow ? <td class="num"><QuoteBlock q={quotes[w.symbol]} err={errors[w.symbol]} /></td> : <QuoteCells q={quotes[w.symbol]} err={errors[w.symbol]} />}
                <td><EditCell value={w.source} display={<Tag>{w.source}</Tag>} width={150} onSave={(v) => upd(w.symbol, { source: v })} /></td>
                {narrow ? null : [<td class="num"><EditCell value={w.target_low} display={n2(w.target_low)} type="number" onSave={(v) => upd(w.symbol, { target_low: v === '' ? null : Number(v) })} /></td>,
                  <td class="num"><EditCell value={w.target_high} display={n2(w.target_high)} type="number" onSave={(v) => upd(w.symbol, { target_high: v === '' ? null : Number(v) })} /></td>]}
                <ColumnCells cols={pc.cols} rows={pc.rows} symbol={w.symbol} price={qp(w.symbol)} />
                <td class="note-cell">{notePeek(w)}</td>
                {narrow ? null : <td class="tnum">{fmtDay(w.created_at)}</td>}
                <td class="acts">{acts(w)}</td>
              </tr>
            ))}</tbody>
          </table></div>,
          <div class="m-cards" data-cards="watchlist"><label class="m-pick-all small muted"><PickAll picked={picked} total={data.items.length} onAll={pickAll} what="观察池" />全选（已勾 {picked.length} 只）</label>{shown.map((w) => (
            <div class="m-card" data-symbol={w.symbol}>
              <div class="m-card-h">
                <span class="m-pick">{pickBox(w)}</span>
                <div class="grow"><b><KLink s={w.symbol} n={w.name} /></b><div class="muted small tnum">{w.symbol.slice(2)}{w.kind === 'index' ? ' · 指数' : ''} · 加入 {fmtDay(w.created_at)}</div></div>
                <QuoteBlock q={quotes[w.symbol]} err={errors[w.symbol]} />
              </div>
              <div class="m-card-g">
                <div class="wide"><span class="label">来源</span><EditCell value={w.source} display={<Tag>{w.source}</Tag>} width={150} onSave={(v) => upd(w.symbol, { source: v })} /></div>
                <div><span class="label">目标下沿</span><EditCell value={w.target_low} display={n2(w.target_low)} type="number" onSave={(v) => upd(w.symbol, { target_low: v === '' ? null : Number(v) })} /></div>
                <div><span class="label">目标上沿</span><EditCell value={w.target_high} display={n2(w.target_high)} type="number" onSave={(v) => upd(w.symbol, { target_high: v === '' ? null : Number(v) })} /></div>
              </div>
              <ColumnGrid cols={pc.cols} rows={pc.rows} symbol={w.symbol} price={qp(w.symbol)} />
              <div class="m-card-f">
                <span class="note-cell grow">{notePeek(w)}</span>
                <span class="acts">{acts(w)}</span>
              </div>
            </div>
          ))}</div>]
        )}
      </Card>
      {/* 观察池买点诊断等插件卡片放在股票列表下面；卡片里的「诊断」只诊断上面表格里勾选的股票 */}
      {data.items.length > 0 && <PluginCards place="watchlist" gridClass="vs-3" selection={{ symbols: picked, total: data.items.length }} />}
    </div>
  )
}

// ---------------------------------------------------------------- 自建股票池
export function PoolsPage() {
  const me = useMe()
  if (!me) return <NeedLogin page="pools" title="自建股票池" />
  return <Pools />
}

export function Pools({ embedded, onChanged } = {}) {
  const [data, error, load] = useLoad('/api/v1/me/pools')
  const [cur, setCur] = useState(null)
  const [members, setMembers] = useState(null)
  const [bulk, setBulk] = useState('')
  const [msg, setMsg] = useState('')
  const pools = data ? data.pools : []
  const sel = cur && pools.some((p) => p.id === cur) ? cur : pools.length ? pools[0].id : null
  const loadMembers = () => { if (sel) authApi.get('/api/v1/me/pools/' + sel + '/members').then(setMembers).catch((e) => toast(e.message)) }
  const reloadAll = () => { load(); if (onChanged) onChanged() }
  useEffect(() => { setMembers(null); loadMembers() }, [sel])
  if (error) return <div data-page={embedded ? undefined : 'pools'}>{!embedded && <div class="page-h"><NavTitle route="pools" title="自建股票池" /></div>}<Card><ErrorState error={error} onRetry={load} /></Card></div>
  if (!data) return <div data-page={embedded ? undefined : 'pools'}>{!embedded && <div class="page-h"><NavTitle route="pools" title="自建股票池" /></div>}<Card><Skeleton height={120} /></Card></div>
  const create = () => {
    const name = window.prompt('新股票池的名字（最多 30 字）')
    if (name) fetchJSON('POST', '/api/v1/me/pools', { name: name }).then((p) => { setCur(p.id); reloadAll() }).catch((e) => toast(e.message))
  }
  const addBulk = () => {
    const syms = bulk.split(/[\s,，;；]+/).filter(Boolean)
    if (!syms.length) return
    fetchJSON('POST', '/api/v1/me/pools/' + sel + '/members', { symbols: syms }).then((o) => {
      setMsg('加入 ' + o.added + ' 只' + (o.already ? '，' + o.already + ' 只已在池中' : '') + (o.unknown.length ? '，查不到：' + o.unknown.slice(0, 10).join('、') + (o.unknown.length > 10 ? ' 等 ' + o.unknown.length + ' 个' : '') : ''))
      setBulk(''); loadMembers(); reloadAll()
    }).catch((e) => setMsg(e.message))
  }
  const pool = pools.find((p) => p.id === sel)
  return (
    <div data-page={embedded ? undefined : 'pools'}>
      {!embedded ? (
        <div class="page-h"><NavTitle route="pools" title="自建股票池" /><span class="muted small">{pools.length} / {data.capacity} 个，每个最多 {data.pool_size} 只</span><span class="grow" />
          <Button kind="primary" icon="plus" onClick={create}>新建股票池</Button></div>
      ) : (
        <div class="row wrap hs-2 mb"><span class="muted small">{pools.length} / {data.capacity} 个，每个最多 {data.pool_size} 只；自建池可作为选股与回测的股票范围</span><span class="grow" />
          <Button size="sm" kind="primary" icon="plus" onClick={create}>新建股票池</Button></div>
      )}
      {!pools.length ? <Card><Empty title="还没有自建股票池" action={<Button kind="primary" onClick={create}>新建一个</Button>}>自建池可以作为选股、回测的股票范围。</Empty></Card> : [
        <Tabs value={sel} onChange={setCur} items={pools.map((p) => ({ value: p.id, label: p.name + '（' + p.size + '）' }))} />,
        <div class="grid cols-3-1" style={{ marginTop: 12 }}>
          <Card flush title={pool ? pool.name : ''} extra={pool && <span class="acts">
            <Act onClick={() => { const nm = window.prompt('新名字', pool.name); if (nm && nm !== pool.name) fetchJSON('PATCH', '/api/v1/me/pools/' + sel, { name: nm }).then(reloadAll).catch((e) => toast(e.message)) }}>改名</Act>
            <Act danger onClick={() => confirmDialog({ title: '删除股票池', body: '删除「' + pool.name + '」和里面的 ' + pool.size + ' 只股票？', ok: '删除', danger: true }).then((ok) => ok && fetchJSON('DELETE', '/api/v1/me/pools/' + sel).then(reloadAll).catch((e) => toast(e.message)))}>删除</Act></span>}>
            {!members ? <div style={{ padding: 16 }}><Skeleton height={80} /></div> : !members.members.length ? <Empty title="池子是空的">在右边粘贴代码批量加入。</Empty> : (
              <div class="tbl-wrap"><table class="tbl">
                <thead><tr><th>名称</th><th>代码</th><th>行业</th><th>加入时间</th><th class="acts">操作</th></tr></thead>
                <tbody>{members.members.map((m) => (
                  <tr><td>{m.name ? <KLink s={m.symbol} n={m.name} /> : '--'}{m.status && m.status !== 'active' ? <Tag>{{ suspended: '停牌', delisted: '已退市' }[m.status] || m.status}</Tag> : null}</td><td class="tnum">{m.symbol.slice(2)}</td>
                    <td>{m.industry || '--'}</td><td class="tnum">{fmtDay(m.added_at)}</td>
                    <td class="acts"><Act danger onClick={() => fetchJSON('DELETE', '/api/v1/me/pools/' + sel + '/members/' + m.symbol).then(() => { loadMembers(); reloadAll() }).catch((e) => toast(e.message))}>移出</Act></td></tr>
                ))}</tbody>
              </table></div>
            )}
          </Card>
          <Card title="批量加入">
            <div class="vs-2 pool-bulk">
              <textarea class="input" rows={8} value={bulk} placeholder={'一行一个或用逗号、空格分隔\n例如：600519 sz000001 300750'} onInput={(e) => setBulk(e.currentTarget.value)} />
              <div><Button kind="primary" onClick={addBulk}>加入</Button></div>
              {msg && <div class="small">{msg}</div>}
            </div>
          </Card>
        </div>]}
    </div>
  )
}

// ---------------------------------------------------------------- 持仓台账（只追加）
const ACTION = { add: ['新建', 'success'], edit: ['修改', 'info'], remove: ['删除', 'warning'], note: ['记录', ''], sell: ['卖出', 'brand'] }
const FIELD = { cost: '成本', shares: '股数', buy_date: '买入日期', note: '备注' }

export function HoldingLogPage() {
  const me = useMe()
  if (!me) return <NeedLogin page="holding-log" title="持仓台账" />
  return <HoldingLog />
}

function HoldingLog() {
  const sym = (location.hash.split('symbol=')[1] || '').split('&')[0]
  const [data, error, load] = useLoad('/api/v1/me/holding-log' + (sym ? '?symbol=' + sym : ''), [sym])
  const [note, setNote] = useState('')
  const [sec, setSec] = useState(null)
  if (error) return <div data-page="holding-log"><div class="page-h"><NavTitle route="holding-log" title="持仓台账" /></div><Card><ErrorState error={error} onRetry={load} /></Card></div>
  const detail = (it) => {
    if (it.action === 'edit') return Object.keys(it.patch).map((k) => (FIELD[k] || k) + '：' + (it.patch[k].from == null ? '空' : it.patch[k].from) + ' → ' + (it.patch[k].to == null ? '空' : it.patch[k].to)).join('；')
    if (it.action === 'add' || it.action === 'remove') return '成本 ' + n2(it.patch.cost, 3) + '，' + n2(it.patch.shares, 0) + ' 股'
    if (it.action === 'sell') {           // 卖出（只记账）：卖出价、股数、日期、利润率、盈亏金额
      const p = it.patch || {}
      return [
        <span class="tnum">{(p.date || '') + ' 卖出 ' + n2(p.shares, 0) + ' 股 @ ' + n2(p.price, 3) + '（成本 ' + n2(p.cost, 3) + '）'}</span>,
        <span>，利润率 </span>, <span class={'tnum ' + sign(p.profit_pct)}>{p.profit_pct == null ? '--' : sgn(p.profit_pct * 100) + '%'}</span>,
        <span>，盈亏 </span>, <span class={'tnum ' + sign(p.pnl)}>{sgn(p.pnl) + ' 元'}</span>,
        <span class="muted">{p.all ? '；全部卖出，已移出持仓' : '；剩 ' + n2(p.left, 0) + ' 股'}</span>]
    }
    return ''
  }
  const add = (e) => {
    e.preventDefault()
    const s = sec ? sec.symbol : sym
    if (!s || !note.trim()) { toast('选一只股票或指数并填写内容'); return }
    fetchJSON('POST', '/api/v1/me/holding-log', { symbol: s, note: note }).then(() => { setNote(''); load() }).catch((ex) => toast(ex.message))
  }
  return (
    <div data-page="holding-log">
      <div class="page-h"><NavTitle route="holding-log" title="持仓台账" /><span class="muted small">{sym ? sym + ' · ' : ''}只追加，不能修改或删除</span><span class="grow" />{sym && <a href="#/holding-log">看全部</a>}</div>
      <Card class="mb"><form class="row wrap hs-3 add-form" onSubmit={add}>
        {!sym && <Field label="股票或指数"><StockPicker onPick={setSec} /></Field>}
        <Field label="记一笔"><Input value={note} onInput={(e) => setNote(e.currentTarget.value)} placeholder="操作理由、复盘心得…" style={{ width: 360 }} /></Field>
        <div class="add-actions"><Button kind="primary" type="submit">追加</Button></div>
      </form></Card>
      <Card flush data-help="log-table">
        {!data ? <div style={{ padding: 16 }}><Skeleton height={80} /></div> : !data.items.length ? <Empty title="还没有记录">持仓的每次新建、修改、卖出、删除都会自动记在这里。</Empty> : (
          <div class="tbl-wrap"><table class="tbl">
            <thead><tr><th>股票</th><th>时间</th><th>动作</th><th>内容</th><th>备注</th></tr></thead>
            <tbody>{data.items.map((it) => (
              <tr><td>{it.name || it.symbol}</td><td class="tnum">{bjTime(it.at)}</td>
                <td><Tag tone={(ACTION[it.action] || ['', ''])[1]}>{(ACTION[it.action] || [it.action])[0]}</Tag></td><td class="small log-text">{detail(it)}</td><td class="log-text">{it.note}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  )
}
