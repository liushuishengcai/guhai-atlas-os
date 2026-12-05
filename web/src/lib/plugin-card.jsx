// 插件卡片（扩展点「卡片」：今日决策页、我的持仓页……）：平台取卡片声明的数据函数，插件的卡片文件只画。
// 卡片文件：export function mount(el, ctx) { …; return 卸载函数 }。ctx：
//   value（卡片数据函数的结果）、me、ui（h、render、hooks、平台组件库）、navigate(hash)、mobile；
//   data(数据函数 id, 参数) → Promise（同一插件的其他数据函数，要扣费时弹确认）；reload()：重取卡片数据；
//   run(任务 id, 参数) → Promise({id, state})（插件清单 on_demand 的任务：用户自己点「运行」，平台只给他跑一轮）；
//   runStatus(运行 id)、lastRun(任务 id) → Promise（查运行状态；lastRun 没有时 run 为 null）；
//   tone(底色)：按卡片内容的角色给整张卡上底色（primary 结论、info、calm、warn、ai、muted、quiet，见设计规范 3.2），可以随数据变；
//   selection() → 页面上勾选的股票 { symbols: ['sh600519', …], codes: ['600519', …], total: 表里一共几只 }，页面没有勾选框时为 null；
//   onSelection(回调) → 取消订阅函数：勾选变了就用新的 selection 调回调（持仓页、观察池页的诊断卡片「只诊断勾选的」用）。
// 没买的显示「去开通」、要确认扣费的显示「确认使用」，不在卡片上自动扣费。
import { Fragment, h, render } from 'preact'
import { useEffect, useMemo, useRef, useState } from 'preact/hooks'
import { auth, authApi } from './auth.js'
import { loadData } from './billing.js'
import * as UI from '../ui/index.jsx'

const { Button, Card, Empty, ErrorState, Skeleton, Tag } = UI
const COMPONENTS = {}
Object.keys(UI).forEach((k) => { if (/^[A-Z]/.test(k) || k === 'toast' || k === 'confirmDialog' || k === 'tone') COMPONENTS[k] = UI[k] })
const REFRESH_MS = 60000
const RISK_TONE = { tool: 'info', analysis: 'warning', signal: 'error' }
const RISK_TEXT = { tool: '工具', analysis: '分析', signal: '信号' }

function qs(params) {
  return Object.keys(params || {}).filter((k) => params[k] != null && params[k] !== '').map((k) => encodeURIComponent(k) + '=' + encodeURIComponent(params[k])).join('&')
}

export function PluginCard({ c, refreshMs, cls, mark, sel }) {     // mark：标题前的小标记（今日总览的板块色块）；sel：勾选的仓库（见 PluginCards）
  const host = useRef(null)
  const [st, setSt] = useState({ value: null, error: null, need: null })
  const [gen, setGen] = useState(0)
  const [mod, setMod] = useState(null)
  const [cardTone, setCardTone] = useState(c.tone || null)
  useEffect(() => {
    let alive = true
    import(/* @vite-ignore */ '/plugins/' + c.plugin + '/' + c.web + '?v=' + encodeURIComponent(c.version))
      .then((m) => { if (alive) setMod(m && typeof m.mount === 'function' ? m : { broken: '卡片文件没有导出 mount(el, ctx)' }) })
      .catch((e) => { if (alive) setMod({ broken: '卡片加载失败：' + (e && e.message || e) }) })
    return () => { alive = false }
  }, [c.plugin, c.version, c.web])
  useEffect(() => {
    let alive = true
    const url = '/api/v1/plugin-data/' + c.plugin + '/' + c.data + (Object.keys(c.params || {}).length ? '?' + qs(c.params) : '')
    const load = () => authApi.get(url).then((o) => { if (alive) setSt({ value: o.value, error: null, need: null }) }).catch((e) => {
      if (!alive) return
      if (e.status === 402) setSt({ value: null, error: null, need: e.code === 'confirm' ? 'confirm' : 'purchase' })
      else setSt({ value: null, error: e, need: null })
    })
    load()
    const t = setInterval(load, refreshMs || REFRESH_MS)
    return () => { alive = false; clearInterval(t) }
  }, [c.plugin, c.data, gen])
  useEffect(() => {
    if (!mod || mod.broken || st.value == null || !host.current) return
    const el = host.current
    let off = null
    const base = '/api/v1/plugin-runs/' + c.plugin + '/'
    try {
      off = mod.mount(el, {
        plugin: { id: c.plugin, name: c.name, version: c.version }, card: { id: c.id, title: c.title },
        value: st.value, me: auth.me,
        ui: { h: h, render: render, Fragment: Fragment, useState: useState, useEffect: useEffect, useRef: useRef, useMemo: useMemo, components: COMPONENTS },
        navigate: (hash) => { location.hash = hash },
        mobile: window.matchMedia ? window.matchMedia('(max-width: 760px)').matches : false,
        data: (id, params) => loadData(c.plugin, id, params).then((o) => (o ? o.value : null)),
        reload: () => setGen((g) => g + 1),
        run: (job, params) => authApi.post(base + job, { params: params || {} }),
        runStatus: (id) => authApi.get('/api/v1/plugin-run/' + id),
        lastRun: (job) => authApi.get(base + job + '/last').then((o) => o.run),
        tone: (t) => setCardTone(UI.TONES.indexOf(t) >= 0 ? t : null),
        selection: () => (sel ? sel.cur : null),
        onSelection: (cb) => { if (!sel) return () => {}; sel.subs.push(cb); return () => { sel.subs = sel.subs.filter((x) => x !== cb) } },
      })
    } catch (e) { el.textContent = '卡片显示出错：' + e.message }
    return () => { try { if (typeof off === 'function') off() } catch (e) { /* 插件自己的卸载出错不影响平台 */ } render(null, el); el.innerHTML = '' }
  }, [mod, st.value])
  const confirm = () => loadData(c.plugin, c.data, c.params).then((o) => { if (o) setSt({ value: o.value, error: null, need: null }) }).catch((e) => setSt({ value: null, error: e, need: null }))
  const risk = c.risk_level
  return (
    <Card tone={cardTone} title={mark ? [mark, c.title] : c.title} class={(cls || 'dec-card') + ' span-' + c.span} data-card={c.plugin + '#' + c.id}
      extra={<span class="row hs-1">{risk && <Tag tone={RISK_TONE[risk]}>{RISK_TEXT[risk]}</Tag>}<span class="small muted">{c.name}</span></span>}>
      {st.need === 'purchase' ? <Empty title={'「' + c.name + '」还没有开通'}>开通后这张卡片会显示。<div style={{ marginTop: 8 }}><Button size="sm" kind="primary" data-open={c.plugin} onClick={() => { location.hash = '#/market?tab=mine' }}>去开通</Button></div></Empty>
        : st.need === 'confirm' ? <Empty title="这张卡片要按次扣费">确认后显示，可以在「插件中心 → 我的」里设自动扣费。<div style={{ marginTop: 8 }}><Button size="sm" kind="primary" onClick={confirm}>确认使用</Button></div></Empty>
          : st.error ? <ErrorState error={st.error} onRetry={() => setGen(gen + 1)} />
            : mod && mod.broken ? <div class="small muted">{mod.broken}</div>
              : st.value == null || !mod ? <Skeleton height={120} />
                : <div ref={host} class="dec-card-body plugin-box" />}
    </Card>
  )
}

// 某个位置（place）的全部插件卡片：装了提供这个位置卡片的插件才有；一张都没有时什么也不画（empty 给了就画它）
// selection：页面上勾选的股票 { symbols, total }（持仓、观察池表格的勾选框），卡片用 ctx.selection() / ctx.onSelection() 读
export function PluginCards({ place, empty, gridClass, selection }) {
  const sel = useRef({ cur: null, subs: [] }).current
  const selKey = selection ? selection.symbols.join(',') + '|' + selection.total : ''
  if (selKey !== (sel.key || '')) {
    sel.key = selKey
    sel.cur = selection ? { symbols: selection.symbols.slice(), codes: selection.symbols.map((s) => s.slice(-6)), total: selection.total } : null
  }
  useEffect(() => { sel.subs.slice().forEach((cb) => { try { cb(sel.cur) } catch (e) { /* 插件回调出错不影响平台 */ } }) }, [selKey])
  const [me, setMe] = useState(auth.me)
  const [cards, setCards] = useState(null)
  const [err, setErr] = useState(null)
  useEffect(() => auth.subscribe(setMe), [])
  useEffect(() => {
    if (!me) return
    authApi.get('/api/v1/cards/' + place).then((o) => { setCards(o.cards); setErr(null) }).catch(setErr)
  }, [me && me.id, place])
  if (!me) return null
  if (err) return <ErrorState error={err} />
  if (!cards) return null
  if (!cards.length) return empty || null
  return <div class={gridClass || 'dec-grid'} data-cards={cards.length} data-place={place}>{cards.map((c) => <PluginCard key={c.plugin + '#' + c.id} c={c} sel={selection ? sel : null} cls={place === 'decision' ? 'dec-card' : 'plugin-card'} />)}</div>
}
