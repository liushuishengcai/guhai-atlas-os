// 通达信模式轻量入口（需求文档 11.4）：只加载图表，不加载工作台外壳，不注册 Service Worker。
// 通达信每切一只股票都会整页重开，所以这里越小越快：只发一个启动请求（/api/v1/tdx/boot），
// K 线、名称、报价、本机用户和图表设置一次拿全，不出现「验证登录」的过渡画面；之后换周期、复权才单独取 K 线。
// 图表、指标、最后一根实时合成和正式 K 线页共用一份（pages/kline-core.jsx），数值口径完全一样。
// 图表设置（周期、复权、均线 6 条周期、布林、副图和参数）和 K 线页同一份，按账号同步（lib/chart-settings.js）：
// 启动接口按账号设置取 K 线并带回设置，这里改了（主图、副图开关，周期，复权）也存回账号；没登录时存本机。
// 2026-11-28 用户定：通达信里打开的和在 K 线页手动点「全屏」看到的要完全一样——直接用 K 线页（pages/chart.jsx 的 ChartPage，
// 传 tdx），一打开就是铺满的全屏样子，插件图层、图层的显示设置、我的指标都按账号最新的设置显示（原来这里只有均线、布林和副图）。
//
// 开源版加的（O2 第 3 批 3c）：插件页面也能放进通达信版面的网页单元——地址 /tdx?page=<发布者>/<插件名>/<页面>
// （「我的插件」里给出），通达信切股票时同样带 code、sc 整页重开。插件页面的 ctx.tdx 是 true、ctx.symbol 是通达信当前的股票，
// ctx.jump(代码) 让通达信切过去。清单里 page 写了 tdx: false 的页面不在这里打开（提示到工作台用）。
import { render } from 'preact'
import { useEffect, useRef, useState } from 'preact/hooks'
import './styles/tokens.css'
import './styles/ui.css'
import './styles/shell.css'
import './styles/fix-trade.css'
import './styles/kline.css'
import { applyPrefs, loadPrefs } from './lib/prefs.js'
import { fresh, PHASE } from './lib/quotes.js'
import { fromTdx } from './lib/tdx.js'
import { authApi, setMe } from './lib/auth.js'
import { installTokenFetch } from './lib/api.js'
import { mountPage, tdxEnv, unmountPage } from './pages/plugin-mount.jsx'
import './styles/os-plugins.css'
import { loadLocal } from './lib/chart-settings.js'
import { PERIODS } from './pages/kline-core.jsx'
import { ChartPage } from './pages/chart.jsx'
import { Button, Change, Empty, ErrorState, Price, Skeleton, Tag } from './ui/index.jsx'

installTokenFetch()            // /api/ 请求带本机令牌（通达信内嵌网页在本机，网关把令牌嵌在页面里）
const q0 = new URLSearchParams(location.search)
// 配色跟通达信走：通达信版面网页单元的网址里写 tdxbk=##tdxbk##（0 黑色风格、1 白色风格）、
// tdxbkcolor=##tdxbkcolor##（背景色，6 位十六进制），和通达信自带网页的用法一样。网址里明写 theme= 的以 theme 为准。
const ui = loadPrefs()
const tdxbk = q0.get('tdxbk')
if (!q0.get('theme') && (tdxbk === '0' || tdxbk === '1')) ui.theme = tdxbk === '0' ? 'dark' : 'light'
applyPrefs(ui)
const tdxbg = q0.get('tdxbkcolor') || ''
if (/^[0-9a-fA-F]{6}$/.test(tdxbg) && ui.theme === 'dark') {
  document.documentElement.style.setProperty('--chart-bg', '#' + tdxbg)
  document.documentElement.style.setProperty('--bg', '#' + tdxbg)
}
window.__ATLAS_BUILD = __BUILD__

const SYMBOL = (q0.get('symbol') || fromTdx(q0.get('code'), q0.get('sc'))).toLowerCase()
// 启动前还不知道是谁：用上次在这台电脑上用通达信模式的账号的本机设置当后备（没登录时就是本机的），账号设置由服务器定
const UID_KEY = 'atlas.tdx.uid'
let lastUid = 0
try { lastUid = Number(localStorage.getItem(UID_KEY)) || 0 } catch (e) { /* 读不了就当没登录过 */ }
const local0 = loadLocal(lastUid)
const PERIOD_OK = {}
PERIODS.forEach((x) => { PERIOD_OK[x.value] = 1 })

function Bar({ boot, q, qerr, children }) {
  const sec = boot && boot.security
  return (
    <div class="tdx-bar">
      <b data-tdx-name>{sec ? sec.name : SYMBOL.toUpperCase()}</b>
      <span class="muted tnum">{SYMBOL.slice(2)}</span>
      {q && fresh(q) ? [<span class="tdx-price"><Price value={q.price} prev={q.prev_close} /></span>, <Change pct={q.chg_pct} />, <Tag>{PHASE[q.phase] || q.phase}</Tag>]
        : qerr ? <Tag tone="warning" title={qerr.message}>{qerr.code === 'no_trade' ? '今日未成交' : '报价暂不可用'}</Tag> : null}
      <span class="grow" />
      {children}
    </div>
  )
}

function Tdx() {
  const [boot, setBoot] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    if (!SYMBOL) { setError({ code: 'bad_request', message: '缺少股票代码（链接里要有 code=）' }); document.documentElement.setAttribute('data-ready', '1'); return }
    // 网址写明的周期优先；否则服务器按账号设置定，本机的当后备（没登录时）
    const qp = q0.get('period')
    fetch('/api/v1/tdx/boot?symbol=' + SYMBOL + (qp ? '&period=' + encodeURIComponent(qp) : '') +
      '&dperiod=' + (PERIOD_OK[local0.period] ? local0.period : '1d') + '&dadjust=' + local0.adjust + '&dbars=' + local0.bars,
      { headers: { accept: 'application/json' } })
      .then((r) => {
        // 令牌不认（股海星图重启过、页面是旧的）：刷新一次拿新令牌；10 秒内刷过还不行就如实报错
        if (r.status === 401 && reloadOnce()) return new Promise(() => {})
        return r.json().then((b) => { if (!r.ok) { const e = new Error((b.error && b.error.message) || 'HTTP ' + r.status); e.status = r.status; e.boot = b; throw e } return b })
      })
      .then((b) => { setMe(b.user); try { localStorage.setItem(UID_KEY, String(b.user ? b.user.id : 0)) } catch (e) { /* 存不了下次多取一次而已 */ } setBoot(b) })
      .catch((e) => { setError(e.boot ? Object.assign({}, e.boot.error, { status: e.status, security: e.boot.security }) : { code: 'network', message: '连不上本地服务：股海星图开源版可能没在运行' }) })
      .then(() => document.documentElement.setAttribute('data-ready', '1'))
  }, [])
  if (boot) return <ChartPage tdx={{ symbol: SYMBOL, boot: boot }} />
  return (
    <div class="tdx compact" data-page="tdx">
      <Bar boot={error && error.security ? { security: error.security } : null} />
      <div class="tdx-chart">{error ? <ErrorState error={error} /> : <Skeleton height="100%" style={{ position: 'absolute', top: 0, left: 0 }} />}</div>
    </div>
  )
}

// 令牌不认（股海星图重启过、页面是旧的）：刷新一次拿新令牌；10 秒内刷过还不行就如实报错。刷了返回 true
function reloadOnce() {
  let last = 0
  try { last = Number(sessionStorage.getItem('atlas-os.reload')) || 0 } catch (e) { /* 读不了就当没刷过 */ }
  if (Date.now() - last <= 10000) return false
  try { sessionStorage.setItem('atlas-os.reload', String(Date.now())) } catch (e) { /* 无所谓 */ }
  location.reload()
  return true
}

// ---------------------------------------------------------------- 插件页面（开源版加的）
const PAGE = /^([a-z0-9-]+\/[a-z0-9-]+)\/([a-z0-9-]+)$/.exec(q0.get('page') || '')
const done = () => document.documentElement.setAttribute('data-ready', '1')

function TdxPluginPage() {
  const [info, setInfo] = useState(null)
  const [error, setError] = useState(null)
  const [hdr, setHdr] = useState({})
  const host = useRef(null)
  useEffect(() => {
    if (!PAGE) { setError({ code: 'bad_request', message: '地址里的 page 要写成 发布者/插件名/页面（在「插件中心 → 我的」里复制）' }); done(); return }
    Promise.all([authApi.get('/api/v1/auth/me'), authApi.get('/api/v1/me/plugins/' + PAGE[1] + '/pages/' + PAGE[2])])
      .then((r) => { setMe(r[0]); setInfo(r[1]); if (r[1].tdx === false) done() })
      .catch((e) => { if (e.status === 401 && reloadOnce()) return; setError(e); done() })
  }, [])
  useEffect(() => {
    if (!info || info.tdx === false || !host.current) return
    const el = host.current
    const st = { alive: true, subs: [] }
    document.title = info.title + ' · 股海星图'
    mountPage(info, el, st, (o) => setHdr(o || {}), tdxEnv(SYMBOL)).then(done)
      .catch((e) => { if (st.alive) { setError({ code: 'plugin_error', message: '插件页面加载失败：' + (e && e.message || e) }); done() } })
    return () => unmountPage(st, el)
  }, [info])
  const work = PAGE ? '/#/p/' + PAGE[1] + '/' + PAGE[2] : '/'
  return (
    <div class="tdx-plugin" data-page="tdx-plugin">
      <div class="tdx-bar">
        <b>{info ? info.title : '插件页面'}</b>
        {SYMBOL ? <span class="muted tnum" data-tdx-symbol>{SYMBOL.toUpperCase()}</span> : null}
        {hdr.sub ? <span class="muted small ellipsis">{hdr.sub}</span> : null}
        <span class="grow" />
        {hdr.extra || null}
        <a class="btn sm ghost" href={work} title="在完整工作台里打开">工作台</a>
      </div>
      <div class="tdx-plugin-body">
        {error ? (error.status === 404 || error.code === 'not_found'
          ? <Empty title="这个页面不存在">插件没有安装、没有加载（停用了、开发者模式关了），或者没有这个页面。<div style={{ marginTop: 12 }}><Button onClick={() => { location.href = '/#/market?tab=mine' }}>去「插件中心 → 我的」</Button></div></Empty>
          : <ErrorState error={error} />)
          : info && info.tdx === false
            ? <Empty title="这个页面不在通达信里用">插件作者把它设成只在工作台里用（清单 page 的 tdx: false）。<div style={{ marginTop: 12 }}><Button onClick={() => { location.href = work }}>在工作台里打开</Button></div></Empty>
            : [!info ? <Skeleton height={160} /> : null, <div class="plugin-host plugin-box" ref={host} />]}
      </div>
    </div>
  )
}

render(PAGE || q0.get('page') ? <TdxPluginPage /> : <Tdx />, document.getElementById('app'))
