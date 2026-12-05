// 导航（平台 2.4、8.3 的本地版）：由本地网关按「基础功能 + 已安装插件」生成（/api/v1/nav），这里只负责取、缓存、通知。
// 本机缓存上一次的导航（取不到时先用它）；没有缓存就用下面的基础功能。
const KEY = 'atlas-os.nav'
export const FALLBACK = [      // 同网关 NAV（栏目和顺序同股海星图平台）
  { key: 'create', title: '策略与创作', items: [
    { key: 'strategies', title: '策略中心', icon: 'chart', kind: 'platform', mobile: true, tdx: false },
    { key: 'indicators', title: '指标中心', icon: 'code', kind: 'platform', mobile: true, tdx: false },
    { key: 'market', title: '插件中心', icon: 'grid', kind: 'platform', mobile: true, tdx: false },
    { key: 'developer', title: '开发者中心', icon: 'code', kind: 'platform', mobile: false, tdx: false }] },
  { key: 'trade', title: '交易管理', items: [
    { key: 'holdings', title: '我的持仓', icon: 'list', kind: 'platform', mobile: true, tdx: true },
    { key: 'watchlist', title: '观察池', icon: 'star', kind: 'platform', mobile: true, tdx: true },
    { key: 'kline', title: 'K线图表', icon: 'chart', kind: 'platform', mobile: true, tdx: true },
    { key: 'screen', title: '条件选股', icon: 'search', kind: 'platform', mobile: true, tdx: true },
    { key: 'holding-log', title: '交易记录', icon: 'code', kind: 'platform', mobile: true, tdx: true }] },
  { key: 'me', title: '本机', items: [
    { key: 'settings', title: '本机设置', icon: 'user', kind: 'platform', mobile: true, tdx: false }] },
]

function cached() {
  try { const v = JSON.parse(localStorage.getItem(KEY) || 'null'); return v && v.groups ? v : null } catch (e) { return null }
}

let state = cached() || { groups: FALLBACK }
let loaded = false
const subs = []
let seq = 0

export const nav = {
  get groups() { return state.groups },
  get loaded() { return loaded },
  get devMode() { return !!state.dev_mode },          // 开发者模式开着（外壳显示红条）
  subscribe(fn) { subs.push(fn); return () => { const i = subs.indexOf(fn); if (i >= 0) subs.splice(i, 1) } },
  // 全部导航项（命令面板、路由用）
  items() { const out = []; state.groups.forEach((g) => g.items.forEach((it) => out.push(Object.assign({ group: g.key }, it)))); return out },
  find(key) { return nav.items().filter((it) => it.key === key)[0] || null },
}

export function refreshNav() {
  const my = ++seq
  return fetch('/api/v1/nav', { headers: { accept: 'application/json' } })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status))))
    .then((v) => {
      if (my !== seq) return state                          // 有更新的请求在路上：以那个为准
      state = v
      loaded = true
      try { localStorage.setItem(KEY, JSON.stringify(v)) } catch (e) { /* 存不了不影响使用 */ }
      subs.slice().forEach((f) => f(state))
      return state
    })
    .catch(() => { loaded = true; subs.slice().forEach((f) => f(state)); return state })
}

// 手机底部 5 个标签：持仓、观察池、K 线、股票池、本机设置。第 5 项是这个标签还要算「当前」的其他路由。
export function mobileTabs() {
  return [['holdings', 'holdings', '持仓', 'briefcase', ['holding-log']], ['watchlist', 'watchlist', '观察池', 'star', []],
    ['kline', 'kline', 'K 线', 'chart', []], ['screen', 'screen', '选股', 'search', ['pools']], ['settings', 'settings', '本机', 'user', []]]
}
