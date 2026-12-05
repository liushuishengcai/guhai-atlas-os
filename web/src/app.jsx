// 本地版工作台外壳（平台 8.3 的本地版）：左侧导航（本地网关按「基础功能 + 已安装插件」生成，见 lib/nav.js）+ 顶栏 + 工作区页签；
// 手机底部 5 个标签。没有登录：本机打开直接用；局域网设备先配对（pages/setup.jsx 的 PairScreen）。
// 第一次打开（还没建 K 线库）先走首次启动向导：选通达信目录 → 建库。
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks'
import { createPortal, memo } from 'preact/compat'
import { savePrefs, loadPrefs } from './lib/prefs.js'
import { Button, Empty, ErrorState, Icon, Logo, Modal, PaneOn, Segmented } from './ui/index.jsx'
import { auth, refreshMe } from './lib/auth.js'
import { isLocal, onUnauthorized, token } from './lib/api.js'
import { mobileTabs, nav, refreshNav } from './lib/nav.js'
import { handleTdxHash } from './lib/tdx.js'
import { Bell } from './pages/notices.jsx'
import { HoldingLogPage, HoldingsPage, WatchlistPage } from './pages/trade.jsx'
import { ChartPage } from './pages/chart.jsx'
import { StockPanel } from './lib/stock-panel.jsx'
import { PairApprover, PairScreen, SettingsPage, SetupWizard, SKIP_SETUP } from './pages/setup.jsx'
import { FormulaDocsPage, IndicatorsPage } from './pages/formulas.jsx'
import { StrategiesPage } from './pages/strategies.jsx'
import { ScreenPage, ScreenPoolsPage } from './pages/screen.jsx'
import { PluginPage, parsePluginRoute } from './pages/plugins.jsx'
import { MarketPage, MyPluginsHubPage } from './pages/market-connect.jsx'
import { marketUrl } from './lib/market.js'
import { DeveloperPage } from './pages/developer.jsx'

const PAGES = { kline: ChartPage, holdings: HoldingsPage, watchlist: WatchlistPage, pools: ScreenPoolsPage, 'holding-log': HoldingLogPage, settings: SettingsPage,
  strategies: StrategiesPage, indicators: IndicatorsPage, screen: ScreenPage, 'formula-docs': FormulaDocsPage, 'my-plugins': MyPluginsHubPage, market: MarketPage, developer: DeveloperPage }
const TITLES = { settings: '本机设置', pools: '自建股票池', strategies: '策略中心', indicators: '指标中心', screen: '条件选股', 'formula-docs': '公式函数说明', 'my-plugins': '我的插件', market: '插件中心', developer: '开发者中心' }
// 不在导航里的页面高亮哪一项（同平台 NAV_ALIAS）：自建股票池在「条件选股」里、「我的插件」在「插件中心」里
const NAV_ALIAS = { pools: 'screen', 'my-plugins': 'market', 'formula-docs': 'indicators' }
const navOf = (r) => NAV_ALIAS[r] || r
const titleOf = (k) => { const it = nav.find(k); return it ? it.title : TITLES[k] || '' }
// 还没有的页面：先说明，不显示「没有这个页面」（「市场」页 O3 第 1 批起是连接引导，见 pages/market-connect.jsx；开发者中心 O4 起有了）
const LATER = { wallet: '积分' }

// 旧网址转到新位置（同平台：自建股票池并进「条件选股」、我的插件并进「插件中心」），不另开页签
const REDIRECT = { pools: ['screen', 'tab=pools'], 'my-plugins': ['market', 'tab=mine'] }
function route() {
  const raw = location.hash.replace(/^#\/?/, '')
  const h = raw.split('?')[0]
  const go = REDIRECT[h]
  if (go) {
    const q = raw.split('?')[1]
    location.replace('#/' + go[0] + '?' + go[1] + (q ? '&' + q : ''))
    return go[0]
  }
  return h || 'holdings'
}

// 打开过的页面切走时不卸载（平台 2026-11-30 定）：页签里的页面只是藏起来，切回来还是原来的样子。
const SELF_HASH = { kline: 1 }
const Pane = memo(function Pane({ k, on }) {
  const Page = PAGES[k] || (parsePluginRoute(k) ? PluginRoute : LATER[k] ? Later : NotFound)
  return <PaneOn.Provider value={on}><div class={'pane' + (on ? '' : ' pane-off')} data-pane={k}><Page k={k} /></div></PaneOn.Provider>
})

// 插件页面：路由 p/<发布者>/<插件名>/<页面>（O2 第 2 批）
const PluginRoute = ({ k }) => <PluginPage route={k} />

const GROUP_DOM = { trade: 'trade', market: 'market', create: 'create' }
const FOOT_GROUP = 'trade'           // 固定在侧栏左下角的分组
const GROUP_ICON = { trade: 'chart', market: 'grid', create: 'code', me: 'user' }
function loadClosed() { try { const v = JSON.parse(localStorage.getItem('atlas-os.navClosed') || '[]'); return Array.isArray(v) ? v : [] } catch (e) { return [] } }
function saveClosed(v) { try { localStorage.setItem('atlas-os.navClosed', JSON.stringify(v)) } catch (e) { /* 存不了不影响使用 */ } }

// 顶栏：北京时间日期、时刻；数据到哪天（本地 K 线库的最后一个交易日）
function MarketClock({ sys }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 20000); return () => clearInterval(t) }, [])
  const b = new Date(now + 8 * 3600000)                      // 北京时间（用 UTC 字段读）
  const p2 = (x) => (x < 10 ? '0' : '') + x
  const last = sys && sys.panel && sys.panel.ready ? String(sys.panel.last_day) : ''
  return (
    <span class="clock desk tnum" data-clock>
      <span class="clock-date">{p2(b.getUTCMonth() + 1) + '-' + p2(b.getUTCDate())}</span>
      <b class="clock-time">{p2(b.getUTCHours()) + ':' + p2(b.getUTCMinutes())}</b>
      <span class="clock-wk">{'周' + '日一二三四五六'.charAt(b.getUTCDay())}</span>
      {last ? <span class="clock-ph ph-closed" title="本地 K 线库的最后一个交易日（通达信盘后数据下载到哪天）"><i />{'数据到 ' + last.slice(4, 6) + '-' + last.slice(6)}</span> : null}
    </span>
  )
}

// 外观设置（主题、密度、涨跌色）收进一个小弹层，顶栏只留一个按钮
function Appearance({ prefs, set }) {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!open) return undefined
    const off = (e) => { if (!e.target.closest || !e.target.closest('.appear')) setOpen(false) }
    document.addEventListener('mousedown', off)
    return () => document.removeEventListener('mousedown', off)
  }, [open])
  return (
    <span class="appear desk">
      <Button kind="ghost" icon={prefs.theme === 'dark' ? 'moon' : 'sun'} aria-label="外观" title="外观：主题、密度、涨跌色" onClick={() => setOpen(!open)} data-appear />
      {open && <div class="appear-pop" role="dialog" aria-label="外观">
        <div class="appear-row"><span>主题</span><Segmented value={prefs.theme} onChange={(v) => set('theme', v)} options={[{ value: 'auto', label: '跟随系统' }, { value: 'light', label: '浅色' }, { value: 'dark', label: '深色' }]} /></div>
        <div class="appear-row"><span>密度</span><Segmented value={prefs.density} onChange={(v) => set('density', v)} options={[{ value: 'standard', label: '标准' }, { value: 'compact', label: '紧凑' }]} /></div>
        <div class="appear-row"><span>涨跌色</span><Segmented value={prefs.updown} onChange={(v) => set('updown', v)} options={[{ value: 'red-up', label: '红涨绿跌' }, { value: 'green-up', label: '绿涨红跌' }]} /></div>
      </div>}
    </span>
  )
}

function CommandPalette({ open, onClose }) {
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const items = nav.items().map((it) => [it.key, it.title]).filter(([k, t]) => !q || t.indexOf(q) >= 0 || k.indexOf(q) >= 0)
  const go = (k) => { location.hash = '#/' + k; onClose() }
  return (
    <Modal open={open} onClose={onClose}>
      <div class="cmdk" style={{ margin: '-16px -24px' }}>
        <input class="input" autoFocus placeholder="搜索页面…" value={q} onInput={(e) => { setQ(e.currentTarget.value); setSel(0) }}
          onKeyDown={(e) => { if (e.key === 'ArrowDown') setSel((s) => Math.min(items.length - 1, s + 1)); if (e.key === 'ArrowUp') setSel((s) => Math.max(0, s - 1)); if (e.key === 'Enter' && items[sel]) go(items[sel][0]) }} />
        <ul>{items.map(([k, t], i) => <li class={i === sel ? 'on' : ''} onClick={() => go(k)}><span>{t}</span><span class="muted small">#/{k}</span></li>)}</ul>
      </div>
    </Modal>
  )
}

// 启动：先看令牌认不认（局域网设备没配对就去配对），再看有没有建好 K 线库（没有就走向导）
export function App() {
  const [boot, setBoot] = useState({ state: 'loading' })     // loading / pair / error / setup / ready
  const load = () => {
    if (!isLocal() && !token()) { setBoot({ state: 'pair' }); return }
    fetch('/api/v1/system/status', { headers: { accept: 'application/json' } })
      .then((r) => r.json().then((b) => ({ r: r, b: b })))
      .then(({ r, b }) => {
        if (r.status === 401) { setBoot({ state: 'pair' }); return }
        if (!r.ok) { setBoot({ state: 'error', error: b.error }); return }
        return refreshMe().then(() => setBoot({ state: (b.panel && b.panel.ready) || sessionStorage.getItem(SKIP_SETUP) ? 'ready' : 'setup', sys: b }))
      })
      .catch(() => setBoot({ state: 'error', error: { code: 'network', message: '连不上本地服务：股海星图开源版可能没在运行' } }))
      .then(() => document.documentElement.setAttribute('data-ready', '1'))
  }
  useEffect(() => {
    load()
    // 令牌不认了：本机的是服务重启换了本机令牌（刷新页面拿新的，10 秒内最多一次）；局域网设备是配对被移除了
    onUnauthorized(() => {
      if (isLocal()) {
        let last = 0
        try { last = Number(sessionStorage.getItem('atlas-os.reload')) || 0 } catch (e) { /* 读不了就当没刷过 */ }
        if (Date.now() - last > 10000) { try { sessionStorage.setItem('atlas-os.reload', String(Date.now())) } catch (e) { /* 无所谓 */ } location.reload() }
      } else setBoot({ state: 'pair' })
    })
  }, [])
  if (boot.state === 'loading') return <div class="login-wrap" />
  if (boot.state === 'pair') return <PairScreen />
  if (boot.state === 'error') return <div class="login-wrap"><div class="card login-card"><ErrorState error={boot.error} onRetry={load} /></div></div>
  if (boot.state === 'setup') return <SetupWizard sys={boot.sys} onDone={load} />
  return <Shell sys={boot.sys} />
}

function Shell({ sys: sys0 }) {
  const [r, setR] = useState(route())
  const [sys, setSys] = useState(sys0)
  const [prefs, setPrefs] = useState(loadPrefs())
  const [collapsed, setCollapsed] = useState(false)
  const [closed, setClosed] = useState(loadClosed())
  const toggleGroup = (k) => { const v = closed.indexOf(k) >= 0 ? closed.filter((x) => x !== k) : closed.concat([k]); setClosed(v); saveClosed(v) }
  const [cmdk, setCmdk] = useState(false)
  const [groups, setGroups] = useState(nav.groups)
  const [devMode, setDevMode] = useState(nav.devMode)
  const [tabs, setTabs] = useState(loadTabs())
  const tabsRef = useRef(tabs)
  tabsRef.current = tabs
  const panes = useRef({ hash: {}, gen: {}, scroll: {}, title: {}, seen: {}, warm: '', cur: r })
  const me = auth.me
  useEffect(() => { const off = nav.subscribe((st) => { setGroups(st.groups); setDevMode(!!st.dev_mode) }); refreshNav(); return off }, [])
  // 开发者模式开着时每 3 秒刷新导航：本地文件夹里的插件改了文件，版本号变了，插件页面重新挂载（热重载）
  useEffect(() => { if (!devMode) return undefined; const t = setInterval(refreshNav, 3000); return () => clearInterval(t) }, [devMode])
  // 系统状态（数据到哪天）每 5 分钟刷新一次：后台每日建库完成后顶栏跟着变
  useEffect(() => {
    const t = setInterval(() => fetch('/api/v1/system/status').then((x) => (x.ok ? x.json() : null)).then((b) => { if (b) setSys(b) }).catch(() => {}), 300000)
    return () => clearInterval(t)
  }, [])
  // 工作区页签：最近打开的 6 个页面（记在本机），可以关掉
  useEffect(() => {
    if (tabs.indexOf(r) >= 0) return
    const next = tabs.concat([r]).slice(-6)
    setTabs(next); saveTabs(next)
  }, [r])
  useEffect(() => {
    const on = (e) => {
      if (handleTdxHash()) return
      const P = panes.current, prev = P.cur, next = route()
      if (prev !== next) {
        const u = (e && e.oldURL) || '', i = u.indexOf('#')
        if (i >= 0) P.hash[prev] = u.slice(i)
        P.scroll[prev] = window.pageYOffset || 0
        P.title[prev] = document.title
        const q = location.hash.split('?')[1] || ''
        const oq = (P.hash[next] || '').split('?')[1] || ''
        const open = tabsRef.current.indexOf(next) >= 0
        const again = open && q && q !== oq && !SELF_HASH[next] && !/^tab=[a-z]+$/.test(q)
        if (again) P.gen[next] = (P.gen[next] || 0) + 1
        P.warm = open && !again ? next : ''
      }
      P.cur = next
      setR(next)
    }
    const key = (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setCmdk(true) } }
    window.addEventListener('hashchange', on)
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('hashchange', on); window.removeEventListener('keydown', key) }
  }, [])
  const set = (k, v) => { const p = Object.assign({}, prefs, { [k]: v }); setPrefs(p); savePrefs(p) }
  useEffect(() => {
    document.title = (panes.current.warm === r && panes.current.title[r]) || (titleOf(r) || '股海星图') + ' · 股海星图开源版'
  }, [r, groups])
  useLayoutEffect(() => {
    const P = panes.current
    try {
      if (P.warm === r) { window.scrollTo(0, P.scroll[r] || 0); window.dispatchEvent(new Event('resize')) } else window.scrollTo(0, 0)
    } catch (e) { /* 无所谓 */ }
  }, [r])

  const closeTab = (k) => {
    const next = tabs.filter((x) => x !== k); setTabs(next); saveTabs(next)
    const P = panes.current; delete P.hash[k]; delete P.scroll[k]; delete P.title[k]; delete P.seen[k]
    if (k === r) location.hash = tabHref(next[0] || 'holdings')
  }
  const tabHref = (k) => panes.current.hash[k] || '#/' + k
  panes.current.seen[r] = 1
  const shown = (tabs.indexOf(r) >= 0 ? tabs : tabs.concat([r])).filter((k) => panes.current.seen[k])
  const navGroup = (g) => {
    const active = g.items.some((it) => it.key === navOf(r))
    const open = active || closed.indexOf(g.key) < 0
    return (
      <div key={g.key} class={'nav-group' + (open ? ' open' : '') + (active ? ' active' : '')} data-group={g.key}>
        <div class="grp-row" title={g.title}>
          <span class="grp-go" role="button" tabIndex={0} onClick={() => { if (!active && g.items[0]) location.hash = '#/' + g.items[0].key }}
            onKeyDown={(e) => { if (e.key === 'Enter' && g.items[0]) location.hash = '#/' + g.items[0].key }}>
            <Icon name={GROUP_ICON[g.key] || 'grid'} size={20} /><span class="grp">{g.title}</span>
          </span>
          <button type="button" class="grp-chev lbl" aria-label={(open ? '收起' : '展开') + g.title} aria-expanded={open ? 'true' : 'false'}
            onClick={() => toggleGroup(g.key)} disabled={active}><Icon name="chev" size={14} /></button>
        </div>
        <div class="nav-children">
          {g.items.map((it) => (
            <a key={it.key} href={'#/' + it.key} class={(navOf(r) === it.key ? 'on ' : '') + 'dom-' + (GROUP_DOM[g.key] || 'none')} title={it.title} data-nav={it.key}>
              <Icon name={it.icon} /><span class="lbl grow ellipsis">{it.title}</span>
            </a>
          ))}
        </div>
      </div>
    )
  }
  return (
    <div class={'shell' + (collapsed ? ' collapsed' : '')}>
      <nav class="nav" aria-label="主导航">
        <div class="nav-brand"><Logo /><span class="lbl">股海星图</span></div>
        <div class="nav-scroll">
          <div class="nav-ws lbl">开源版 · 本机</div>
          {groups.filter((g) => g.key !== FOOT_GROUP).map(navGroup)}
        </div>
        <div class="nav-foot">
          {groups.filter((g) => g.key === FOOT_GROUP).map(navGroup)}
          <a href="javascript:void 0" class="nav-fold" onClick={() => setCollapsed(!collapsed)} title="折叠导航"><Icon name="menu" /><span class="lbl">折叠导航</span></a>
        </div>
      </nav>
      <div class="main">
        <header class="top">
          <MobileMenu groups={groups} route={r} />
          <div class="search" onClick={() => setCmdk(true)} role="button" aria-label="搜索"><Icon name="search" size={16} /><span>页面</span><kbd>Ctrl K</kbd></div>
          <div class="grow" />
          <MarketClock sys={sys} />
          <Bell me={me} />
          <Appearance prefs={prefs} set={set} />
          <a class="avatar" href="#/settings" title={me && me.local ? '本机设置' : '局域网设备 · 本机设置'} aria-label="本机设置"><Icon name="user" size={18} /></a>
        </header>
        {devMode && <div class="dev-bar" role="alert" data-dev-bar><b>开发者模式开着</b><span class="grow">没有签名的插件和本地文件夹里的插件也在加载，用完请关掉。</span><a href="#/market?tab=mine">去关掉</a></div>}
        <div class="ws-tabs">{tabs.map((k) => (
          <span class={'ws-tab' + (k === r ? ' on' : '')}><a href={k === r ? location.hash || '#/' + k : tabHref(k)}>{titleOf(k) || LATER[k] || (parsePluginRoute(k) ? '插件页面' : k)}</a>
            {tabs.length > 1 && <button type="button" class="ws-x" aria-label={'关闭 ' + (titleOf(k) || k)} onClick={() => closeTab(k)}>×</button>}</span>
        ))}</div>
        <main class="page">{shown.map((k) => <Pane key={k + '#' + (panes.current.gen[k] || 0)} k={k} on={k === r} />)}</main>
      </div>
      <MobileTabs />
      <CommandPalette open={cmdk} onClose={() => setCmdk(false)} />
      <StockPanel me={me} />
      {isLocal() ? <PairApprover /> : null}
    </div>
  )
}

function MobileTabs() {
  const r = route()
  return <nav class="tabbar" aria-label="底部导航">{mobileTabs().map(([id, k, t, i, also]) => <a href={'#/' + k} class={r === k || also.indexOf(r) >= 0 ? 'on' : ''} data-tab={id}><Icon name={i} /><span>{t}</span></a>)}</nav>
}

// 手机顶栏左上角的全局菜单：点开从左边滑出完整导航（和电脑侧栏同一份）
function MobileMenu({ groups, route: r }) {
  const [open, setOpen] = useState(false)
  useEffect(() => { setOpen(false) }, [r])
  useEffect(() => {
    if (!open) return undefined
    const key = (e) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', key)
    document.documentElement.classList.add('mnav-lock')
    return () => { window.removeEventListener('keydown', key); document.documentElement.classList.remove('mnav-lock') }
  }, [open])
  const drawer = open && createPortal([
    <div class="mnav-scrim" onClick={() => setOpen(false)} />,
    <nav class="mnav" aria-label="全部栏目" data-mnav>
      <div class="mnav-h"><Logo /><b class="grow">股海星图</b>
        <button type="button" class="btn ghost icon" aria-label="关闭菜单" onClick={() => setOpen(false)}><Icon name="x" size={18} /></button></div>
      <div class="mnav-body">{groups.map((g) => (
        <section class={'mnav-group' + (g.items.some((it) => it.key === navOf(r)) ? ' active' : '')} data-mnav-group={g.key}>
          <div class="mnav-grp"><Icon name={GROUP_ICON[g.key] || 'grid'} size={16} /><span>{g.title}</span></div>
          {g.items.map((it) => (
            <a href={'#/' + it.key} class={'mnav-item' + (it.key === navOf(r) ? ' on' : '')} data-mnav-item={it.key} onClick={() => setOpen(false)}>
              <span class="grow ellipsis">{it.title}</span>
            </a>
          ))}
        </section>
      ))}</div>
    </nav>,
  ], document.body)
  return [
    <button type="button" class={'btn ghost icon top-icon mnav-btn' + (open ? ' on' : '')} aria-label="全部栏目" aria-expanded={open ? 'true' : 'false'} title="全部栏目"
      data-mnav-open onClick={() => setOpen(!open)}><Icon name="menu" size={20} /></button>,
    drawer,
  ]
}

function NotFound() {
  useEffect(() => { document.documentElement.setAttribute('data-ready', '1') }, [])
  return <div data-page="not-found"><Empty title="没有这个页面">地址可能写错了，或者这个功能还没安装。<div style={{ marginTop: 12 }}><a href="#/kline">去 K 线</a></div></Empty></div>
}

function Later({ k }) {
  useEffect(() => { document.documentElement.setAttribute('data-ready', '1') }, [])
  if (k === 'wallet') {            // 积分在平台账号上（O3 起）：充值、明细在平台网页上看
    const url = marketUrl('/#/wallet')
    return <div data-page="later"><Empty title="积分在你的股海星图平台账号上">购买、订阅花的积分和作品收入都记在平台账号上：充值、明细在平台网页的「积分」页里看；这台电脑连接市场后，「本机设置 → 连接市场」里显示余额。
      <div style={{ marginTop: 12 }}>{url ? <a href={url} target="_blank" rel="noopener">打开平台网页的积分页</a> : <a href="#/market">先连接市场</a>}</div></Empty></div>
  }
  return <div data-page="later"><Empty title={(LATER[k] || '这个功能') + '还没开放'}>现在可以用的是 K 线、持仓、观察池、自建股票池、台账，自己写指标、选股公式和策略回测，以及连接股海星图市场。<div style={{ marginTop: 12 }}><a href="#/kline">去 K 线</a></div></Empty></div>
}

const KNOWN = /^(kline|holdings|watchlist|pools|holding-log|settings|strategies|indicators|screen|my-plugins|market|developer|p\/[a-z0-9-]+\/[a-z0-9-]+\/[a-z0-9-]+)$/
function loadTabs() { try { const v = JSON.parse(localStorage.getItem('atlas-os.tabs') || '[]'); return Array.isArray(v) ? v.filter((k) => KNOWN.test(k)).slice(0, 6) : [] } catch (e) { return [] } }
function saveTabs(v) { try { localStorage.setItem('atlas-os.tabs', JSON.stringify(v)) } catch (e) { /* 存不了不影响使用 */ } }
