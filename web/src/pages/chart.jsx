// K 线页（需求文档 2.2「K 线图表核心」、9.2）：多周期（5 分、30 分、日、周、月、季）、8 个指数和任意股票、
// 常规指标（均线 6 条可改周期、布林、成交量、MACD、KDJ、RSI，参数可调）、前复权 / 不复权、最后一根实时更新、不限次。
// 图上方只留一行：左边股票（‹ 名称 换股 › 点开切换面板）和现价涨跌，中间「指标 ▾」（固定宽度，开的多了折叠成「前两项 +N」），右边周期、复权、全屏；指数、持仓、观察池、自建池在切换面板里，
// 图层开关和显示设置、常用指标参数、我的指标在「指标 ▾」面板里（见 kline-panels.jsx）。设置按账号保存并同步服务器（lib/chart-settings.js）。
// 通达信模式（2026-11-28 用户定）：tdx-main.jsx 用同一个页面（传 tdx = { symbol, boot }），一打开就是铺满窗口的全屏样子，
// 和在 K 线页手动点「全屏」看到的完全一样（图层、图层的显示设置、我的指标都按账号最新的设置）；股票由通达信决定，
// K 线、报价、账号设置用启动接口带回来的，不再取一次；不能退出全屏（通达信里的网页单元本来就是一整块）。
import { useEffect, useRef, useState } from 'preact/hooks'
import { bindFullscreen } from '../chart/fullscreen.js'
import { getJSON } from '../lib/api.js'
import { fresh, PHASE, priceDigits, useQuotes } from '../lib/quotes.js'   // priceDigits：基金价格到厘（开源版加的）
import { tdxJump } from '../lib/tdx.js'
import { auth, authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { loadFacts } from '../lib/billing.js'
import { useFormulaLayer } from '../lib/formula.js'
import { useChartSettings } from '../lib/chart-settings.js'
import { readTheme } from '../chart/kline.js'
import { Button, Change, ErrorState, Price, Segmented, Skeleton, Tag } from '../ui/index.jsx'
import { ADJUSTS, MINUTE, PERIODS, Readout, fmt, useKline } from './kline-core.jsx'
import { IndPanel, StockSwitcher, groupOf, optionValues, stepIn, useNarrow, useStockGroups } from './kline-panels.jsx'

function hashParams() {
  const q = location.hash.split('?')[1] || ''
  const o = {}
  q.split('&').forEach((kv) => { const p = kv.split('='); if (p[0]) o[p[0]] = decodeURIComponent(p[1] || '') })
  return o
}
function setHash(p) {
  const q = Object.keys(p).filter((k) => p[k]).map((k) => k + '=' + encodeURIComponent(p[k])).join('&')
  history.replaceState(null, '', '#/kline?' + q)
}

// 图层插件的前端文件（只负责画）：同一个版本只加载一次；指标面板打开时也要用它读显示设置（options）
const modCache = {}
function loadLayerMod(p) {
  const v = p.web_version || p.version     // 开源版加的：开发者模式文件夹插件的版本带文件摘要，改了 layer.js 就重新加载
  const k = p.id + '@' + v
  if (!modCache[k]) modCache[k] = import(/* @vite-ignore */ '/plugins/' + p.id + '/' + p.layer + '?v=' + encodeURIComponent(v))
  return modCache[k]
}
const PERIOD_OK = {}
PERIODS.forEach((x) => { PERIOD_OK[x.value] = 1 })

export function ChartPage({ tdx }) {
  const boot = tdx ? tdx.boot : null
  const hp = useRef(tdx ? { symbol: tdx.symbol, period: boot.bars.period, name: boot.security ? boot.security.name : '' } : hashParams()).current
  const [who, setWho] = useState(tdx ? (boot.user ? boot.user.id : 0) : auth.me ? auth.me.id : 0)
  useEffect(() => auth.subscribe((me) => setWho(me ? me.id : 0)), [])
  const [cfg, upd] = useChartSettings(who, tdx ? { symbol: tdx.symbol, period: boot.bars.period, adjust: boot.bars.adjust, bars: boot.bars.limit }
    : { symbol: (hp.symbol || '').toLowerCase(), period: PERIOD_OK[hp.period] ? hp.period : '', ind: hp.ind ? Number(hp.ind) : 0 }, boot ? boot.chart_settings || null : undefined)
  const symbol = cfg.symbol || 'sh600519'
  const period = PERIOD_OK[cfg.period] ? cfg.period : '1d'
  const adjust = cfg.adjust, ind = cfg.ind, layers = cfg.layers, layerOpts = cfg.layerOpts, inds = cfg.inds
  const [name, setName] = useState(hp.name || '')
  const [avail, setAvail] = useState([])                         // 已安装、带图层的插件
  const [layerAll, setLayerAll] = useState([])                   // 全部带图层的插件（含没装的：父图层设置里提示「去安装」子图层）
  const [layerState, setLayerState] = useState({})               // 每个图层的状态：loading / ok / 出错原因
  const [full, setFull] = useState(false)
  const [indOpen, setIndOpen] = useState(false)
  const [indTab, setIndTab] = useState('common')
  const [prefer, setPrefer] = useState('')                        // 从哪个分组点进来的（‹ › 在这一组里循环）
  const narrow = useNarrow()
  const stage = useRef(null)
  const fs = useRef(null)
  const host = useRef(null)
  const qseed = useRef(boot && boot.quote ? { [tdx.symbol]: boot.quote } : null)
  const { quotes, errors } = useQuotes([symbol], qseed.current)
  const q = quotes[symbol]
  const [allBars, setAllBars] = useState(false)                  // 点了「全部」：这次加载全部历史（不存，刷新后回到设定的根数）
  const k = useKline({ host: host, symbol: symbol, period: period, adjust: adjust, bars: allBars ? 'all' : cfg.bars, ind: ind, q: q, initial: boot ? boot.bars : undefined })
  const state = k.state, chart = k.chart
  const sg = useStockGroups(who)
  // 用户在这里换股票时，通达信主界面也切过去（只在通达信内嵌浏览器里有效；双向联动的「工作台 → 通达信」）
  const pick = (s, n, gk) => { if (gk !== undefined) setPrefer(gk); if (s === symbol) return; upd({ symbol: s }); setName(n || ''); tdxJump(s) }
  const setPeriod = (p) => upd({ period: p })

  useEffect(() => { if (!tdx) setHash({ symbol: symbol, period: period }) }, [symbol, period])
  useEffect(() => { document.title = (name || symbol) + ' · K 线 · 股海星图' }, [name, symbol])
  // 已在 K 线页时点了别处的 K 线链接（地址变了但页面没重新挂载）：跟着换股票、周期
  useEffect(() => {
    const on = () => {
      if (!/^#\/kline(\?|$)/.test(location.hash)) return   // 切到别的页面时 K 线页只是藏起来（页签保留），不跟着变
      const p = hashParams()
      const patch = {}
      if (p.symbol && p.symbol.toLowerCase() !== symbol) { patch.symbol = p.symbol.toLowerCase(); setName(p.name || '') }
      if (p.period && p.period !== period && PERIOD_OK[p.period]) patch.period = p.period
      if (Object.keys(patch).length) upd(patch)
    }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [symbol, period])
  // 名称：分组里有就直接用，没有再查
  useEffect(() => {
    const g = groupOf(sg.groups, symbol, '')
    const it = g && g.items.filter((x) => x.symbol === symbol)[0]
    if (it && it.name && it.name !== symbol) { setName(it.name); return }
    if (name) return
    getJSON('/api/v1/securities/search?q=' + symbol + '&limit=1').then((o) => { if (o.items && o.items[0] && o.items[0].symbol === symbol) setName(o.items[0].name) }).catch(() => {})
  }, [symbol, sg.loaded])
  // PageUp / PageDown：在当前分组里换上一只、下一只（↑↓ 留给图表缩放；输入框里不响应）
  const cur = groupOf(sg.groups, symbol, prefer)
  useEffect(() => {
    const on = (e) => {
      if (e.key !== 'PageUp' && e.key !== 'PageDown') return
      if (!/^#\/kline(\?|$)/.test(location.hash)) return   // K 线页藏在页签里时不抢翻页键
      const t = e.target, tag = t && t.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (t && t.isContentEditable)) return
      if (!cur || cur.items.length < 2) return
      e.preventDefault()
      const it = stepIn(cur, symbol, e.key === 'PageUp' ? -1 : 1)
      pick(it.symbol, it.name, cur.key)
    }
    window.addEventListener('keydown', on)
    return () => window.removeEventListener('keydown', on)
  }, [cur && cur.key, cur && cur.items.length, symbol])

  // 插件图层（需求文档 9.2「已安装的算法图层可以切换」、7.9）：结果由服务器算（全站共享），插件的前端文件只负责画
  const held = Object.keys(sg.held)          // 我的持仓（图层的卖点只在持仓股票上显示，和旧系统一样）
  const rk = useReshow()           // 切回这页时别的页面改过数据（买、装、订阅……）就重取，界面状态不变
  useEffect(() => {
    if (!who) { setAvail([]); setLayerAll([]); return }
    authApi.get('/api/v1/plugins').then((o) => {
      const all = o.plugins.filter((p) => p.layer && p.periods.length)
      setLayerAll(all); setAvail(all.filter((p) => p.installed))
    }).catch(() => { setAvail([]); setLayerAll([]) })
  }, [who, rk])
  // 图层前端文件（读显示设置用）：指标面板打开时把所有图层的都加载上（只是画图的脚本，不取结果、不扣费）
  const [mods, setMods] = useState({})
  useEffect(() => {
    if (!indOpen) return
    avail.forEach((p) => {
      if (mods[p.id] && mods[p.id].version === p.version) return
      loadLayerMod(p).then((mod) => setMods((m) => Object.assign({}, m, { [p.id]: { mod: mod, version: p.version } })),
        (e) => setMods((m) => Object.assign({}, m, { [p.id]: { error: e.message || '加载失败', version: p.version } })))
    })
  }, [indOpen, avail])
  // 我的指标（需求文档 5.2）：服务器按图上这段 K 线算，按根对齐画；最后一根随报价变时节流重算
  const [myInds, setMyInds] = useState([])
  useEffect(() => {
    if (!who) { setMyInds([]); return }
    Promise.all([authApi.get('/api/v1/me/formulas?kind=indicator').then((o) => o.items).catch(() => []),
      authApi.get('/api/v1/me/work-installs?kind=indicator').then((o) => o.items.map((w) => ({ id: 'w' + w.work_id, work: w.work_id, plugin_id: w.plugin_id,
        name: w.name, pane: w.pane, version: w.version, author: w.author, price_text: w.price_text, mine: w.mine }))).catch(() => [])])
      .then((x) => setMyInds(x[0].concat(x[1])))
  }, [who, rk])
  const onInds = myInds.filter((f) => inds.indexOf(f.id) >= 0)
  const indStatus = useFormulaLayer(chart, state.data, onInds, period, !MINUTE[period] && q && fresh(q) ? q.price + '|' + q.source_at : 0, symbol)
  // 两步：先取结果（计费、等计算），再画；改图层设置、持仓变了只重画，不再取
  const [fetched, setFetched] = useState([])     // [{ id, facts, mod, symbol, period, adjust } | { id, error }]
  useEffect(() => {
    let alive = true
    const on = avail.filter((p) => layers.indexOf(p.id) >= 0 && p.periods.indexOf(period) >= 0)
    // 等这只、这个周期、这个复权的 K 线到位再取（否则换股票时会按旧 K 线先取一次、新 K 线到了又取一次，弹两个确认框）
    const m = state.meta
    if (!state.data || !m || m.symbol !== symbol || m.period !== period || m.adjust !== adjust) return
    if (!on.length) { setFetched([]); setLayerState({}); return }
    const st = {}
    on.forEach((p) => { st[p.id] = { loading: true } })
    setLayerState(st)
    Promise.all(on.map((p) => loadFacts(p.id, period, symbol, adjust).then((r) => {
      if (!r) return { id: p.id, error: '没有扣费，未显示' }
      return loadLayerMod(p).then((mod) => ({ id: p.id, facts: r.facts, mod: mod, symbol: symbol, period: period, adjust: adjust, note: remoteNote(r) }))
    }).catch((e) => ({ id: p.id, error: e.code === 'need_purchase' ? '需要购买（市场）' : e.code === 'remote_offline' ? '远程插件：先连接市场' : e.message || '取不到' })))).then((list) => {
      if (alive) setFetched(list)
    })
    return () => { alive = false }
  }, [layers.join(), avail, state.data])
  useEffect(() => {
    if (!state.data) return
    const s2 = {}, ovs = []
    fetched.forEach((x) => {
      if (x.error) { s2[x.id] = { error: x.error }; return }
      const options = optionValues(x.mod.options, layerOpts[x.id])
      try {
        const ov = x.mod.draw(x.facts, { theme: readTheme(host.current), period: x.period, holding: held.indexOf(x.symbol) >= 0,
          t: Array.prototype.slice.call(state.data.t), options: options })
        ovs.push(Object.assign({ id: x.id, symbol: x.symbol, period: x.period, adjust: x.adjust }, ov))
        s2[x.id] = { ok: true, legend: ov.legend || [], note: x.note }
      } catch (e) { s2[x.id] = { error: '画不出来：' + e.message } }
    })
    if (chart.current) chart.current.setOverlays(ovs)
    if (fetched.length || Object.keys(layerState).length) setLayerState(s2)
  }, [fetched, held.join(), JSON.stringify(layerOpts)])
  // 全屏：浏览器全屏并锁横屏，不支持就铺满窗口（竖着拿手机时转 90 度）
  useEffect(() => {
    fs.current = bindFullscreen(stage.current, { forcePseudo: hp.fs === 'pseudo' || !!tdx, start: !!tdx, fixed: !!tdx, rotate: !tdx, onChange: (on) => {
      setFull(on)
      if (chart.current) { chart.current.syncTouch(); chart.current.redraw() }
    } })
    return () => fs.current.destroy()
  }, [])

  const toggleLayer = (id) => upd((c) => ({ layers: c.layers.indexOf(id) >= 0 ? c.layers.filter((x) => x !== id) : c.layers.concat([id]) }))
  const setLayerOpt = (id, key, v) => upd((c) => ({ layerOpts: Object.assign({}, c.layerOpts, { [id]: Object.assign({}, c.layerOpts[id], { [key]: v }) }) }))
  const resetLayer = (id) => upd((c) => { const o = Object.assign({}, c.layerOpts); delete o[id]; return { layerOpts: o } })
  const openLayer = (id) => { setIndTab(id); setIndOpen(true) }
  const err = errors[symbol]
  // 「指标」按钮：宽屏在页头中间；手机上放在第三行最后（第二行整行给周期）
  const indPanel = <IndPanel open={indOpen} setOpen={setIndOpen} tab={indTab} setTab={setIndTab} narrow={narrow} ind={ind} setInd={(v) => upd({ ind: v })}
    avail={avail} layerAll={layerAll} layers={layers} toggleLayer={toggleLayer} mods={mods} layerState={layerState} layerOpts={layerOpts}
    setLayerOpt={setLayerOpt} resetLayer={resetLayer} period={period} who={who} myInds={myInds} inds={inds} setInds={(v) => upd({ inds: v })}
    bars={cfg.bars} setBars={(v) => { setAllBars(false); upd({ bars: v }) }} allBars={allBars} setAllBars={setAllBars}
    loaded={state.data ? state.data.close.length : 0} minute={!!MINUTE[period]} />
  return (
    <div data-page={tdx ? 'tdx' : 'kline'} class="kline-page kfs-stage" ref={stage}>
      <div class="kline-head" data-kline-head>
        <div class="row kline-info">
          <StockSwitcher who={who} symbol={symbol} name={name} groups={sg.groups} held={sg.held} prefer={prefer} narrow={narrow}
            onPick={pick} onOpen={sg.reload} />
          <span class="row hs-2 kline-quote">
            {q && fresh(q) ? [<span class="kline-price"><Price value={q.price} prev={q.prev_close} digits={priceDigits(q.s)} /></span>, <Change pct={q.chg_pct} />, <span class="kline-phase"><Tag>{PHASE[q.phase] || q.phase}</Tag></span>]
              : err ? <Tag tone="warning" title={err.message}>{err.code === 'no_trade' ? '今日未成交' : '报价暂不可用'}</Tag> : <span class="muted small">报价加载中</span>}
          </span>
        </div>
        {!narrow && <span class="kline-mid">{indPanel}</span>}
        <span class="row kline-ctl">
          <span class="kline-period"><Segmented value={period} onChange={setPeriod} options={PERIODS} /></span>
          <span class="kline-adjust"><Segmented value={adjust} onChange={(v) => upd({ adjust: v })} options={ADJUSTS} /></span>
          <button type="button" class="btn sm kline-adjust-m" title="切换复权方式" onClick={() => upd({ adjust: adjust === 'qfq' ? 'none' : 'qfq' })}>{adjust === 'qfq' ? '前复权' : '不复权'}</button>
          {tdx ? [!who ? <a class="btn sm" href="/#/login" data-tdx-login title="登录后按你的账号显示图层和设置">登录</a> : null,
            <a class="btn sm ghost" href={'/#/kline?symbol=' + symbol} data-tdx-workbench title="在完整工作台里打开">工作台</a>]
            : <Button size="sm" kind="ghost" icon={full ? 'shrink' : 'expand'} aria-label={full ? '退出全屏' : '全屏'} title={full ? '退出全屏（Esc）' : '全屏'} aria-pressed={full} data-fs onClick={() => fs.current && fs.current.toggle()} />}
          {narrow && <span class="kline-mid">{indPanel}</span>}
        </span>
      </div>
      <Readout k={k} period={period} />
      <div class="kline-box">
        {state.loading && <Skeleton height="100%" style={{ position: 'absolute', top: 0, left: 0 }} />}
        {state.error ? <ErrorState error={state.error} /> : <div class="kchart" ref={host} data-symbol={symbol} data-period={period} />}
        <LayerHover chart={chart} hover={k.hover} />
        {/* 图层还在算、或出错（例如要购买）时浮在图的左下角说一句，点名字打开它的设置。
            不能放在图下面单占一行：K 线区是定高的，这一行一出一收图就缩一下再撑回来，整个图闪一下（2026-11-28） */}
        {(() => {
          const ids = Object.keys(layerState).filter((id) => layerState[id].loading || layerState[id].error || layerState[id].note)
          return ids.length > 0 && <div class="row wrap hs-3 small kline-layers" data-layer-state>{ids.map((id) => {
            const p = avail.filter((x) => x.id === id)[0], st = layerState[id]
            return <span data-layer-status={id}><button type="button" class="link-btn" data-layer-opts={id} onClick={() => openLayer(id)}><b>{p ? p.name : id}</b></button>{' '}
              {st.loading ? <span class="muted">计算中…</span> : st.error ? <Tag tone="warning">{st.error}</Tag> : <span class="muted" data-layer-note>{st.note}</span>}</span>
          })}</div>
        })()}
      </div>
      {/* 有「我的指标」就一直留这一行（没开的时候写一句），开关指标时 K 线区高度不变、不闪 */}
      {myInds.length > 0 && <div class="row wrap hs-3 small kline-subvals" data-ind-values>{!onInds.length ? <span class="muted">我的指标：没有开启（在「指标」里勾选）</span> : null}{onInds.map((f) => {
        const st = indStatus[f.id] || {}, vals = (k.values.f || {})[f.id] || {}
        return <span data-ind-status={f.name}><b>{f.name}</b>{st.loading ? <span class="muted">计算中…</span> : st.error ? <Tag tone="warning">{st.error}</Tag>
          : Object.keys(vals).map((n) => <span class="tnum">{n} {fmt(vals[n])}</span>)}</span>
      })}</div>}
      {/* 图下面原来三行（副图读数、复权和来源、图层图例和「设置」）都去掉了：副图读数画在图里各副图上方，复权在页头，
          图层的图例和设置在「指标」面板里 */}
    </div>
  )
}

// 开源版加的（O3 第 3 批）：远程插件的图层在平台上算——连不上市场时用的是上次的结果（stale），
// 平台 K 线最后一根和本机不一样时（mismatch，例如本机盘后数据还没下载）提示可能对不上
const barDay = (t) => { const d = new Date((t < 1e11 ? t * 1000 : t) + 8 * 3600e3); return (d.getUTCMonth() + 1) + '-' + d.getUTCDate() }
function remoteNote(r) {
  if (r.stale) return (r.stale_reason && r.stale_reason.indexOf('秒没有回复') > 0 ? '平台算得慢' : '离线') + '：显示的是 '
    + String(r.stale).replace('T', ' ').slice(5, 16) + ' 的结果'
  if (r.mismatch) return '平台 K 线到 ' + barDay(r.mismatch.remote) + '，本机到 ' + barDay(r.mismatch.local) + '，位置可能对不上'
  return ''
}

// 图层标记的悬停明细（买卖点、入场、力度减弱……）：十字线所在那根 K 线上的全部标记，含合并进「+N」的
function LayerHover({ chart, hover }) {
  const list = chart.current && hover >= 0 ? chart.current.markersAt(hover) : []
  if (!list.length) return null
  return <div class="kline-marks small" data-layer-hover>{list.map((m) => <div class="kline-mark">
    <i style={{ background: m.color }} /><b>{m.info[0]}</b>{m.info.slice(1).map((x) => <span class="muted">{x}</span>)}
  </div>)}</div>
}
