// K 线页的两个折叠面板（参考旧系统 structure-atlas / pool-chart）：
// - 快速切换股票：持仓 / 观察池 / 自建股票池（每池一组）/ 指数，带现价、涨跌幅，顶部搜索；名称旁「‹ ›」在当前分组里循环；
// - 「指标 ▾」：左栏「常用指标」+ 每个图层插件一行（勾选框开关）+「我的指标」，右栏是选中项的设置。
// 两个面板都是点外面或 Esc 关闭；手机上从底部弹出。
import { createPortal } from 'preact/compat'
import { useEffect, useRef, useState } from 'preact/hooks'
import { getJSON } from '../lib/api.js'
import { authApi } from '../lib/auth.js'
import { forgetDeclined } from '../lib/formula.js'
import { fresh } from '../lib/quotes.js'
import { BARS_DEF, BARS_RANGE, MA_RANGE, MAX_SUBS, SPECS, barsOk, colorOk, defaultSlots, defaultsOf, paramOk, paramsError, slotsDefault } from '../lib/chart-settings.js'

// 均线槽位的默认颜色（当前主题的 --ma-1…--ma-6），给颜色选择框当初值；取不到时用灰色
function tokenColor(i) {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue('--ma-' + (i + 1)).trim().toLowerCase()
    return colorOk(v) ? v : '#888888'
  } catch (e) { return '#888888' }
}
import { Button, Change, Icon, Tabs, Tag } from '../ui/index.jsx'
import { INDEX, PERIODS } from './kline-core.jsx'

// ---------------------------------------------------------------- 公共
export function useNarrow() {
  const mq = typeof matchMedia === 'function' ? matchMedia('(max-width: 760px)') : null
  const [narrow, setNarrow] = useState(!!(mq && mq.matches))
  useEffect(() => {
    if (!mq) return
    const on = () => setNarrow(mq.matches)
    if (mq.addEventListener) mq.addEventListener('change', on); else mq.addListener(on)
    return () => { if (mq.removeEventListener) mq.removeEventListener('change', on); else mq.removeListener(on) }
  }, [])
  return narrow
}

// 点面板外面（不含打开它的按钮）或按 Esc 关闭
function useDismiss(open, refs, onClose) {
  useEffect(() => {
    if (!open) return
    const inside = (t) => refs.some((r) => r.current && r.current.contains(t))
    const down = (e) => { if (!inside(e.target)) onClose() }
    const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); onClose() } }
    document.addEventListener('mousedown', down, true)
    document.addEventListener('touchstart', down, true)
    window.addEventListener('keydown', key, true)
    return () => { document.removeEventListener('mousedown', down, true); document.removeEventListener('touchstart', down, true); window.removeEventListener('keydown', key, true) }
  }, [open])
}

// 面板外壳：桌面是锚在按钮下方的浮层；手机是底部弹出（带遮罩和右上「完成」）
function Pop({ open, narrow, title, onClose, popRef, cls, children }) {
  if (!open) return null
  const box = <div ref={popRef} class={'kpop ' + cls + (narrow ? ' sheet' : '')} role="dialog" aria-label={title}>
    <div class="kpop-bar row"><b>{title}</b><span class="grow" /><Button size="sm" kind="primary" onClick={onClose}>完成</Button></div>
    {children}
  </div>
  // 手机：挂到 body 上（不受页面里各层 z-index 限制，盖住底部标签栏）；全屏时挂在全屏的那个元素里，否则看不见
  return narrow ? createPortal([<div class="kpop-scrim" />, box], document.querySelector('[data-chart-fullscreen]') || document.body) : box
}

// ---------------------------------------------------------------- 快速切换股票
// 分组：[{ key, title, items: [{ symbol, name }] }]；持仓、观察池、自建池（每池一组）、指数
export function useStockGroups(who) {
  const [data, setData] = useState({ hold: [], watch: [], pools: [], loaded: false })
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!who) { setData({ hold: [], watch: [], pools: [], loaded: true }); return }
    let alive = true
    const one = (url, pick) => authApi.get(url).then(pick).catch(() => null)
    Promise.all([
      one('/api/v1/me/holdings', (o) => (o.holdings || []).map((h) => ({ symbol: h.symbol, name: h.name || h.symbol }))),
      one('/api/v1/me/watchlist', (o) => (o.items || []).map((w) => ({ symbol: w.symbol, name: w.name || w.symbol }))),
      one('/api/v1/me/pools', (o) => o.pools || []).then((ps) => Promise.all((ps || []).map((p) =>
        one('/api/v1/me/pools/' + p.id + '/members', (o) => ({ id: p.id, name: p.name, items: (o.members || []).map((m) => ({ symbol: m.symbol, name: m.name || m.symbol })) })))))
    ]).then((r) => { if (alive) setData({ hold: r[0], watch: r[1], pools: (r[2] || []).filter(Boolean), loaded: true, failed: r[0] === null || r[1] === null }) })
    return () => { alive = false }
  }, [who, tick])
  const groups = []
  if (who) {
    groups.push({ key: 'hold', title: '持仓', items: data.hold || [], failed: data.hold === null })
    groups.push({ key: 'watch', title: '观察池', items: data.watch || [], failed: data.watch === null })
    data.pools.forEach((p) => groups.push({ key: 'pool:' + p.id, title: p.name, items: p.items, pool: true }))
  }
  groups.push({ key: 'index', title: '指数', items: INDEX.map((x) => ({ symbol: x[0], name: x[1] })) })
  const held = {}
  ;(data.hold || []).forEach((h) => { held[h.symbol] = 1 })
  return { groups: groups, held: held, loaded: data.loaded, reload: () => setTick((x) => x + 1) }
}

// 当前股票所在的分组：优先用户上次从哪组点进来的（prefer），否则按持仓 → 观察池 → 自建池 → 指数的顺序找
export function groupOf(groups, symbol, prefer) {
  const has = (g) => g.items.some((x) => x.symbol === symbol)
  return groups.filter((g) => g.key === prefer && has(g))[0] || groups.filter(has)[0] || null
}
export function stepIn(group, symbol, d) {
  const n = group.items.length
  const i = group.items.map((x) => x.symbol).indexOf(symbol)
  return group.items[((i < 0 ? 0 : i + d) % n + n) % n]
}

// 列表报价：面板打开时取当前分组的报价，每 60 秒刷新；一次最多 50 只（网关上限），一组最多取前 200 只
function useListQuotes(symbols, active) {
  const [quotes, setQuotes] = useState({})
  const key = symbols.slice(0, 200).join(',')
  useEffect(() => {
    if (!active || !key) return
    let alive = true
    const list = key.split(',')
    const load = () => {
      const chunks = []
      for (let i = 0; i < list.length; i += 50) chunks.push(list.slice(i, i + 50))
      Promise.all(chunks.map((c) => getJSON('/api/v1/quotes?symbols=' + c.join(',')).catch(() => ({ data: {}, errors: {} })))).then((rs) => {
        if (!alive) return
        const out = {}
        rs.forEach((r) => {
          Object.keys(r.data || {}).forEach((s) => { out[s] = r.data[s] })
          Object.keys(r.errors || {}).forEach((s) => { out[s] = { error: r.errors[s] } })
        })
        list.forEach((s) => { if (!out[s]) out[s] = { error: { code: 'none', message: '行情源没有这只的报价' } } })   // 没返回的如实标出来
        setQuotes((q) => Object.assign({}, q, out))
      })
    }
    load()
    const t = setInterval(load, 60000)
    return () => { alive = false; clearInterval(t) }
  }, [key, active])
  return quotes
}

const NO_GROUP_TEXT = { hold: '还没有持仓', watch: '观察池是空的' }

export function StockSwitcher({ who, symbol, name, groups, held, prefer, narrow, onPick, onOpen }) {
  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState('')
  const [q, setQ] = useState('')
  const [found, setFound] = useState(null)       // 搜索结果；null = 没在搜
  const btn = useRef(null), pop = useRef(null), input = useRef(null), timer = useRef(0)
  const close = () => { setOpen(false); setQ(''); setFound(null) }
  useDismiss(open, [btn, pop], close)
  const cur = groupOf(groups, symbol, prefer)
  const toggle = () => {
    if (open) { close(); return }
    const g = cur || groups.filter((x) => x.items.length)[0] || groups[0]
    setTab(g.key); setOpen(true)
    if (onOpen) onOpen()
  }
  useEffect(() => { if (open && !narrow && input.current) input.current.focus() }, [open])
  const g = groups.filter((x) => x.key === tab)[0] || groups[0]
  const shown = found || (g ? g.items : [])
  const quotes = useListQuotes(shown.map((x) => x.symbol), open)
  const search = (v) => {
    setQ(v)
    clearTimeout(timer.current)
    if (!v.trim()) { setFound(null); return }
    // 和交易页 StockPicker 同一个搜索接口：代码、名称、拼音首字母都行，指数也能搜
    timer.current = setTimeout(() => {
      authApi.get('/api/v1/securities/search?q=' + encodeURIComponent(v.trim()) + '&limit=20')
        .then((o) => setFound(o.items.map((it) => ({ symbol: it.symbol, name: it.name, sub: it.kind === 'index' ? '指数' : it.industry, status: it.status }))))
        .catch(() => setFound([]))
    }, 200)
  }
  const pick = (it, gk) => { close(); onPick(it.symbol, it.name, gk) }
  const step = (d) => { if (cur) { const it = stepIn(cur, symbol, d); onPick(it.symbol, it.name, cur.key) } }
  const canStep = cur && cur.items.length > 1
  const pos = cur ? cur.items.map((x) => x.symbol).indexOf(symbol) + 1 : 0
  return (
    <span class="ksw" data-switcher>
      {canStep && <button type="button" class="ksw-step" aria-label="上一只" title={'上一只（' + cur.title + '，PageUp）'} data-step="-1" onClick={() => step(-1)}>‹</button>}
      <button type="button" ref={btn} class={'ksw-name' + (open ? ' on' : '')} aria-haspopup="dialog" aria-expanded={open} data-switch-open
        title="切换股票：持仓、观察池、自建股票池、指数，也可以搜索" onClick={toggle}>
        <b>{name || symbol}</b><span class="muted tnum">{symbol.slice(2)}</span><span class="ksw-cta"><Icon name="search" size={12} />换股<span class="ksw-caret" aria-hidden="true">▾</span></span>
      </button>
      {canStep && <button type="button" class="ksw-step" aria-label="下一只" title={'下一只（' + cur.title + '，PageDown）'} data-step="1" onClick={() => step(1)}>›</button>}
      {canStep && <span class="ksw-pos muted small tnum" title={'在「' + cur.title + '」里的位置'}>{cur.title} {pos}/{cur.items.length}</span>}
      <Pop open={open} narrow={narrow} title="切换股票" onClose={close} popRef={pop} cls="ksw-pop">
        <div class="ksw-search"><input class="input" ref={input} value={q} placeholder="搜索代码或名称，指数也可以" data-switch-search
          onInput={(e) => search(e.currentTarget.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && found && found.length) { e.preventDefault(); pick(found[0], '') } }} /></div>
        {found ? <div class="ksw-sub muted small">搜索结果</div>
          : <Tabs value={g.key} onChange={setTab} items={groups.map((x) => ({ value: x.key, label: x.title + (x.key === 'index' ? '' : ' ' + x.items.length) }))} />}
        <div class="ksw-list" data-switch-list={found ? 'search' : g.key}>
          {!found && g.failed ? <div class="ksw-empty">取不到{g.title}，稍后再试</div>
            : !shown.length ? <div class="ksw-empty">{found ? '没有找到' : NO_GROUP_TEXT[g.key] || '这个股票池是空的'}
              {!found && !g.pool && g.key !== 'index' ? [' · ', <a href={g.key === 'hold' ? '#/holdings' : '#/watchlist'} onClick={close}>去添加</a>] : null}</div>
              : shown.map((it) => {
                const qt = quotes[it.symbol], ok = qt && !qt.error && fresh(qt)
                return <button type="button" class={'ksw-row' + (it.symbol === symbol ? ' on' : '')} aria-current={it.symbol === symbol ? 'true' : null}
                  data-symbol={it.symbol} onClick={() => pick(it, found ? '' : g.key)}>
                  <span class="ksw-nm">{it.name}</span>
                  <span class="muted tnum ksw-code">{it.symbol.slice(2)}</span>
                  {held[it.symbol] && (found || g.key !== 'hold') ? <Tag tone="info">持仓</Tag> : null}
                  {it.sub ? <span class="muted small ksw-ind">{it.sub}</span> : null}
                  <span class="grow" />
                  {ok ? [<span class="tnum ksw-px">{Number(qt.price).toFixed(2)}</span>, <span class="ksw-chg"><Change pct={qt.chg_pct} /></span>]
                    : <span class="muted small" title={qt && qt.error ? qt.error.message : ''}>{qt ? (qt.error && qt.error.code === 'no_trade' ? '未成交' : '暂无报价') : ''}</span>}
                </button>
              })}
        </div>
        {!who && !found ? <div class="ksw-foot muted small">登录后可以在这里切换持仓、观察池和自建股票池</div> : null}
      </Pop>
    </span>
  )
}

// ---------------------------------------------------------------- 「指标 ▾」
// 数字输入：改完（回车或离开）才提交；不合法时标红，离开时退回原值，不提交。
// 不要挂 onChange：引入了 preact/compat，文本、数字框的 onChange 会被改成每输入一个字就触发，
// 以前因此敲第二位数字时就把第一位提交了、框被重置（两位数输不进去，退格会把半截数字提交上去）。
// 提交时读输入框当前的值：同一个事件里 draft 这个 state 还没更新。
function NumIn({ value, ok, onCommit, disabled, label, step, width }) {
  const [draft, setDraft] = useState(null)
  const shown = draft === null ? String(value) : draft
  const bad = draft !== null && (draft.trim() === '' || !ok(Number(draft)))
  const commit = (el, revert) => {
    const s = String(el.value)
    const n = Number(s)
    if (s.trim() !== '' && ok(n)) { if (n !== value) onCommit(n); setDraft(null) } else if (revert) setDraft(null)
  }
  return <input class={'input kp-num' + (bad ? ' invalid' : '')} type="number" inputmode="decimal" step={step || 1} value={shown} disabled={disabled}
    aria-label={label} aria-invalid={bad ? 'true' : null} style={width ? { width: width } : null}
    onInput={(e) => setDraft(e.currentTarget.value)} onBlur={(e) => commit(e.currentTarget, true)}
    onKeyDown={(e) => { if (e.key === 'Enter') commit(e.currentTarget, false); if (e.key === 'Escape') setDraft(null) }} />
}

// 一组参数（布林、均量线、MACD、KDJ、RSI）：参数框 +「默认」；整组校验（例如 MACD 快线 < 慢线）
function Params({ k, values, onChange, disabled }) {
  const [err, setErr] = useState('')
  const specs = SPECS[k]
  const isDef = values.join() === defaultsOf(k).join()
  const set = (i, v) => {
    const next = values.slice(); next[i] = v
    const e = paramsError(k, next)
    setErr(e)
    if (!e) onChange(next)
  }
  return <span class="kp-params" data-params={k}>
    {specs.map((s, i) => <label class="kp-param"><span class="muted">{s.label}</span>
      <NumIn value={values[i]} ok={(v) => paramOk(s, v)} step={s.step} disabled={disabled} label={s.label} onCommit={(v) => set(i, v)} /></label>)}
    <button type="button" class="link-btn" disabled={isDef || disabled} onClick={() => { setErr(''); onChange(defaultsOf(k)) }}>默认</button>
    {err ? <span class="kp-err">{err}</span> : null}
  </span>
}

const SUB_ROWS = [['vol', '成交量', '两条均量线，填 0 不画'], ['macd', 'MACD', ''], ['kdj', 'KDJ', ''], ['rsi', 'RSI', '三条']]

// K 线根数：只加载最近 N 根（默认 1000，按账号存，下次打开也按这个）；「全部」临时加载全部历史。一屏最多显示 1000 根，更早的拖动看
function BarsRow({ b }) {
  if (!b || !b.setBars) return null
  return <div class="kp-item" data-bars-row>
    <div class="row wrap hs-2 kp-bars">
      <b>加载根数</b>
      <NumIn value={b.bars} ok={barsOk} label="加载最近多少根 K 线" width="72px" onCommit={(v) => b.setBars(v)} />
      <span>根</span>
      <button type="button" class={'btn sm' + (b.allBars ? ' on' : '')} aria-pressed={!!b.allBars} data-bars-all
        title="这次加载这只股票的全部历史 K 线（不改设定的根数，刷新后恢复）" onClick={() => b.setAllBars(!b.allBars)}>{b.allBars ? '已加载全部' : '全部'}</button>
      {b.bars !== BARS_DEF && <button type="button" class="link-btn" onClick={() => b.setBars(BARS_DEF)}>默认</button>}
    </div>
    <div class="kp-hint">{b.allBars ? '这次加载了全部历史' + (b.loaded ? '（' + b.loaded + ' 根）' : '') + '，再点一下回到 ' + b.bars + ' 根'
      : '默认 ' + BARS_DEF + ' 根，可填 ' + BARS_RANGE[0] + '–' + BARS_RANGE[1] + '，改了下次打开也按这个'}
      {b.minute ? '；分钟线最多 2000 根' : ''}。一屏最多显示 1000 根，更早的左右拖动看。</div>
  </div>
}

function CommonPane({ ind, setInd, b }) {
  const ma = ind.ma
  const setMa = (patch) => setInd(Object.assign({}, ind, { ma: Object.assign({}, ma, patch) }))
  const setSlot = (i, patch) => setMa({ slots: ma.slots.map((s, j) => (j === i ? Object.assign({}, s, patch) : s)) })
  const slotOk = (i) => (v) => paramOk({ min: MA_RANGE[0], max: MA_RANGE[1] }, v) && !ma.slots.some((s, j) => j !== i && s.n === v)
  const maDef = slotsDefault(ma.slots)
  const subs = ind.subs
  const toggleSub = (k, on) => setInd(Object.assign({}, ind, { subs: on ? subs.concat([k]).slice(0, MAX_SUBS) : subs.filter((x) => x !== k) }))
  const setP = (k, v) => setInd(Object.assign({}, ind, { p: Object.assign({}, ind.p, { [k]: v }) }))
  const full = subs.length >= MAX_SUBS
  return <div class="kp-common" data-ind-pane="common">
    {b && b.setBars ? [<div class="kp-sec">K 线</div>, <BarsRow b={b} />] : null}
    <div class="kp-sec">主图</div>
    <div class="kp-item">
      <label class="kp-check"><input type="checkbox" checked={ma.on} data-ind-main="ma" onChange={(e) => setMa({ on: e.currentTarget.checked })} /><b>均线 MA</b></label>
      {ma.on && <button type="button" class="link-btn" disabled={maDef} title="周期、勾选和颜色都恢复默认" onClick={() => { setMa({ slots: defaultSlots() }) }}>默认</button>}
      {/* 一个槽位：勾选 + MA（只有这两样在 label 里，点周期框、色块不会误点到勾选）+ 周期 + 色块（没选颜色时显示主题的默认色） */}
      {ma.on && <div class="kp-slots" data-ma-slots>{ma.slots.map((s, i) => <div class={'kp-slot' + (s.on ? '' : ' off')} data-ma-slot={i}>
        <label class="kp-slot-on">
          <input type="checkbox" checked={s.on} aria-label={'第 ' + (i + 1) + ' 条均线'} onChange={(e) => setSlot(i, { on: e.currentTarget.checked })} />
          <span class="kp-ma" style={{ color: s.c || 'var(--ma-' + (i + 1) + ')' }}>MA</span>
        </label>
        <NumIn value={s.n} ok={slotOk(i)} label={'第 ' + (i + 1) + ' 条均线周期'} width="56px"
          onCommit={(v) => setSlot(i, { n: v, on: true })} />
        <input type="color" class="kp-color" value={s.c || tokenColor(i)} aria-label={'第 ' + (i + 1) + ' 条均线颜色'} title="点这里改颜色" data-ma-color={i}
          onInput={(e) => setSlot(i, { c: String(e.currentTarget.value).toLowerCase() })} />
        {s.c ? <button type="button" class="link-btn kp-color-reset" title="恢复默认颜色" aria-label={'第 ' + (i + 1) + ' 条均线恢复默认颜色'}
          onClick={() => setSlot(i, { c: undefined })}>×</button> : null}
      </div>)}</div>}
      {ma.on && <div class="kp-hint">周期 {MA_RANGE[0]}–{MA_RANGE[1]}，不能重复，填完按回车或点别处生效；点色块改颜色，× 恢复默认色</div>}
    </div>
    <div class="kp-item">
      <label class="kp-check"><input type="checkbox" checked={ind.boll.on} data-ind-main="boll" onChange={(e) => setInd(Object.assign({}, ind, { boll: Object.assign({}, ind.boll, { on: e.currentTarget.checked }) }))} /><b>布林 BOLL</b></label>
      {ind.boll.on && <Params k="boll" values={ind.boll.p} onChange={(v) => setInd(Object.assign({}, ind, { boll: Object.assign({}, ind.boll, { p: v }) }))} />}
      {ind.boll.on && ma.on && <div class="kp-hint">和均线同时开时，布林画成灰色（上下轨虚线）</div>}
    </div>
    <div class="kp-sec">副图 <span class="muted small">最多 {MAX_SUBS} 个，按勾选顺序从上往下排</span></div>
    {SUB_ROWS.map(([k, t, hint]) => {
      const on = subs.indexOf(k) >= 0
      return <div class="kp-item">
        <label class={'kp-check' + (!on && full ? ' dis' : '')} title={!on && full ? '副图最多 ' + MAX_SUBS + ' 个，先关掉一个' : ''}>
          <input type="checkbox" checked={on} disabled={!on && full} data-ind-sub={k} onChange={(e) => toggleSub(k, e.currentTarget.checked)} /><b>{t}</b>
        </label>
        {on && <Params k={k} values={ind.p[k]} onChange={(v) => setP(k, v)} />}
        {on && hint ? <div class="kp-hint">{hint}</div> : null}
        {on && k === 'macd' && ind.p.macd.join() !== '12,26,9' ? <div class="kp-hint warn" data-macd-note>插件里的背驰仍按 12,26,9 判定</div> : null}
      </div>
    })}
  </div>
}

// 图层的显示设置：插件前端文件导出 options：
//   勾选框 { group, key, label, default: true|false, hint }；下拉 { type: 'select', group, key, label, choices: [{ value, label }], default: 值, hint }
export function optionValues(options, saved) {
  const out = {}
  ;(options || []).forEach((o) => {
    if (o.type === 'select') {
      const ok = saved && (o.choices || []).some((c) => c.value === saved[o.key])
      out[o.key] = ok ? saved[o.key] : o.default
    } else out[o.key] = saved && typeof saved[o.key] === 'boolean' ? saved[o.key] : !!o.default
  })
  return out
}

function LayerPane({ p, on, supported, info, status, saved, onChange, onReset, onToggle, family, kid }) {
  const options = info && info.mod ? info.mod.options || [] : null
  const values = optionValues(options, saved)
  const groups = []
  ;(options || []).forEach((o) => {
    let g = groups.filter((x) => x.name === (o.group || ''))[0]
    if (!g) { g = { name: o.group || '', items: [] }; groups.push(g) }
    g.items.push(o)
  })
  const custom = saved && Object.keys(saved).length > 0
  const dis = !on || !supported
  return <div class={'kp-layer' + (kid ? ' kid' : '')} data-ind-pane={p.id} data-layer-options={p.id}>
    <div class="kp-lhead row wrap">
      {family ? <label class="kp-check" title={(on ? '不显示' : '显示') + p.name}><input type="checkbox" checked={on} disabled={!supported} data-layer-show={p.id} onChange={onToggle} /><b>{p.name}</b></label>
        : <b>{p.name}</b>}
      {on && status ? status.loading ? <span class="muted small">计算中…</span> : status.error ? <Tag tone="warning">{status.error}</Tag> : null : null}
      <span class="grow" />
      <button type="button" class="link-btn" disabled={!custom} onClick={onReset} data-layer-reset>恢复默认</button>
    </div>
    {desc(p) ? <div class="kp-desc">{p.description || desc(p)}</div> : null}
    {!supported ? <div class="kp-off">{p.name}不支持当前周期（支持：{periodNames(p.periods)}）</div>
      : !on ? <div class="kp-off" data-layer-off>未开启，<button type="button" class="link-btn" onClick={onToggle}>{family ? '勾选上面的名字' : '勾选左侧开关'}</button>后生效</div> : null}
    <div class={'kp-opts' + (dis ? ' off' : '')}>
      {info && info.error ? <div class="kp-hint">显示设置读不出来：{info.error}</div>
        : !options ? <div class="kp-hint">读取显示设置…</div>
          : !options.length ? <div class="kp-hint">这个图层没有可调的显示设置</div>
            : groups.map((g) => <div class="kp-group">
              {g.name && <div class="kp-gname">{g.name}</div>}
              {g.items.map((o) => o.type === 'select'
                ? <label class="kp-select" title={o.hint || ''}><span>{o.label}</span>
                  <select class="select" value={String(values[o.key])} disabled={dis} data-opt={o.key}
                    onChange={(e) => { const c = (o.choices || []).filter((x) => String(x.value) === e.currentTarget.value)[0]; if (c) onChange(o.key, c.value) }}>
                    {(o.choices || []).map((c) => <option value={String(c.value)}>{c.label}</option>)}
                  </select></label>
                : <label class="kp-opt" title={o.hint || ''}><input type="checkbox" checked={!!values[o.key]} disabled={dis} data-opt={o.key}
                  onChange={(e) => onChange(o.key, e.currentTarget.checked)} /><span>{o.label}</span></label>)}
            </div>)}
    </div>
  </div>
}

const periodNames = (ps) => PERIODS.filter((x) => ps.indexOf(x.value) >= 0).map((x) => x.label).join('、')
// 一行说明：插件介绍的第一句（太长截断），没有介绍就写支持的周期
function desc(p) {
  const d = (p.description || '').split(/[。；]/)[0]
  return d ? (d.length > 40 ? d.slice(0, 39) + '…' : d) : '支持：' + periodNames(p.periods)
}

function MinePane({ who, myInds, inds, setInds }) {
  if (!who) return <div class="kp-hint">登录后可以在图上叠加自己写的指标</div>
  return <div data-ind-pane="mine" data-my-inds>
    {myInds.length ? myInds.map((f) => {
      const on = inds.indexOf(f.id) >= 0
      return <label class="kp-opt kp-mine" title={(f.work ? '作品（' + f.author + '，' + (f.mine ? '自己的' : f.price_text) + '）：' : '我的指标：') + f.name}>
        <input type="checkbox" checked={on} data-ind={f.name} data-ind-work={f.work || null} aria-pressed={on}
          onChange={() => { if (f.work && !on) forgetDeclined(f.work); setInds(on ? inds.filter((x) => x !== f.id) : inds.concat([f.id])) }} />
        <span>{f.work ? '◆ ' : ''}{f.name}</span><span class="muted small">{f.pane === 'main' ? '主图叠加' : '副图'}</span>
      </label>
    }) : <div class="kp-hint">还没有自己的指标</div>}
    <div class="kp-hint"><a href="#/indicators?tab=mine">{myInds.length ? '管理指标' : '写指标'}</a></div>
  </div>
}

// 按钮上的文字：开着的主图指标、图层、我的指标，例如 ['均线', '原著缠论', 'CPS 操盘术']
export function indItems(ind, avail, layers, period, mineOn) {
  const out = [ind.ma.on && '均线', ind.boll.on && '布林'].filter(Boolean)
  avail.filter((p) => layers.indexOf(p.id) >= 0 && p.periods.indexOf(period) >= 0).forEach((p) => out.push(p.name))
  ;(mineOn || []).forEach((f) => out.push(f.name))
  return out
}
export function indSummary(ind, avail, layers, period, mineOn) { return indItems(ind, avail, layers, period, mineOn).join('、') || '无' }
const FOLD = 2                 // 按钮上最多直接写几项，其余折成「+N」

export function IndPanel(o) {
  const { open, setOpen, tab, setTab, narrow, ind, setInd, avail, layers, toggleLayer, mods, layerState, layerOpts, setLayerOpt, resetLayer, period, who, myInds, inds, setInds } = o
  const setFamily = o.setFamily || ((idsOn, v) => idsOn.forEach((id) => { if ((layers.indexOf(id) >= 0) !== v) toggleLayer(id) }))
  const barsProps = { bars: o.bars, setBars: o.setBars, allBars: o.allBars, setAllBars: o.setAllBars, loaded: o.loaded, minute: o.minute }
  const btn = useRef(null), pop = useRef(null)
  const close = () => setOpen(false)
  useDismiss(open, [btn, pop], close)
  // 手机上左栏是一排横向页签：把当前那个滚进可见范围
  useEffect(() => {
    const el = open && narrow && pop.current && pop.current.querySelector('.kp-li.cur')
    if (el) el.parentNode.scrollLeft = Math.max(0, el.offsetLeft - 8)
  }, [open, narrow, tab])
  const items = [{ key: 'common', name: '常用指标', sub: [ind.ma.on && '均线', ind.boll.on && '布林'].concat(ind.subs.map((s) => SUB_ROWS.filter((x) => x[0] === s)[0][1])).filter(Boolean).join('、') || '都没开' }]
  // 父子图层（清单 layer.parent，例如买卖点挂在画线下面）：子图层不单独占一行，放进父图层的设置里，各自一个「显示」开关；
  // 没装的子图层在父图层设置里给「去安装」。左侧一行的开关管一家：有一个开着就算开，点一下全关或全开
  const ids = avail.map((p) => p.id)
  const isKid = (p) => !!(p.layer_parent && ids.indexOf(p.layer_parent) >= 0)
  avail.filter((p) => !isKid(p)).forEach((p) => {
    const kids = avail.filter((k) => k.layer_parent === p.id)
    const offers = (o.layerAll || []).filter((k) => k.layer_parent === p.id && !k.installed)
    items.push({ key: p.id, p: p, name: p.name, sub: desc(p) + (kids.length ? '（含' + kids.map((k) => k.name).join('、') + '）' : ''), layer: true, kids: kids, offers: offers })
  })
  items.push({ key: 'mine', name: '我的指标', sub: who ? (inds.filter((id) => myInds.some((f) => f.id === id)).length + ' 个开着') : '登录后可用' })
  const kidTab = avail.filter((p) => p.id === tab && isKid(p))[0]           // 从图下状态行点了子图层的名字：打开父图层那一页
  const cur = items.filter((x) => x.key === (kidTab ? kidTab.layer_parent : tab))[0] || items[0]
  const list = indItems(ind, avail, layers, period, myInds.filter((f) => inds.indexOf(f.id) >= 0))
  const more = list.length - FOLD
  return (
    <span class="kind">
      <button type="button" ref={btn} class={'btn sm kind-btn' + (open ? ' on' : '')} aria-haspopup="dialog" aria-expanded={open} data-ind-open
        title={'指标：' + (list.join('、') || '都没开') + '（点开设置）'} onClick={() => setOpen(!open)}>
        <span class="kind-label">指标</span>
        <span class="kind-full">{list.length ? list.slice(0, FOLD).join(' · ') : <span class="muted">都没开</span>}</span>
        {more > 0 ? <span class="kind-more" data-ind-more={more}>+{more}</span> : null}
        {list.length ? <span class="kind-n" title={list.length + ' 项开着'}>{list.length}</span> : null}
        <span class="ksw-caret" aria-hidden="true">▾</span>
      </button>
      <Pop open={open} narrow={narrow} title="指标" onClose={close} popRef={pop} cls="kind-pop">
        <div class="kp-cols">
          <div class="kp-left" role="tablist" data-ind-tabs>{items.map((it) => {
            const fam = it.layer ? [it.p].concat(it.kids) : []
            const onN = fam.filter((x) => layers.indexOf(x.id) >= 0).length
            const on = onN > 0
            const ok = !it.layer || it.p.periods.indexOf(period) >= 0
            return <div class={'kp-li' + (it.key === cur.key ? ' cur' : '') + (it.layer && !ok ? ' dis' : '')} data-ind-tab={it.key}>
              {it.layer && <input type="checkbox" checked={on} disabled={!ok} data-layer={it.key} aria-label={'开关图层：' + it.name}
                ref={(el) => { if (el) el.indeterminate = on && onN < fam.length }}
                title={ok ? (on ? '关掉' : '打开') + it.name + (it.kids.length ? '（连同' + it.kids.map((k) => k.name).join('、') + '）' : '') : it.name + '不支持这个周期'}
                onChange={() => (it.kids.length ? setFamily(fam.filter((x) => x.periods.indexOf(period) >= 0).map((x) => x.id), !on) : toggleLayer(it.key))} />}
              <button type="button" role="tab" aria-selected={it.key === cur.key} class="kp-lname" onClick={() => setTab(it.key)}>
                <b>{it.name}</b><span class="kp-lsub">{it.sub}</span>
              </button>
            </div>
          })}</div>
          <div class="kp-right">
            {cur.key === 'common' ? <CommonPane ind={ind} setInd={setInd} b={barsProps} />
              : cur.key === 'mine' ? <MinePane who={who} myInds={myInds} inds={inds} setInds={setInds} />
                : <div class="kp-family" data-layer-family={cur.key}>{[cur.p].concat(cur.kids).map((p) => <LayerPane p={p} family={cur.kids.length > 0} kid={p !== cur.p}
                  on={layers.indexOf(p.id) >= 0} supported={p.periods.indexOf(period) >= 0} info={mods[p.id]}
                  status={layerState[p.id]} saved={layerOpts[p.id]} onToggle={() => toggleLayer(p.id)}
                  onChange={(k, v) => setLayerOpt(p.id, k, v)} onReset={() => resetLayer(p.id)} />)}
                  {cur.offers.map((k) => <div class="kp-offer" data-layer-offer={k.id}><b>{k.name}</b><span class="muted small">{desc(k)}</span>
                    <span class="grow" /><a class="btn sm" href={'#/market?id=' + encodeURIComponent(k.id)}>去安装</a></div>)}</div>}
          </div>
        </div>
      </Pop>
    </span>
  )
}
