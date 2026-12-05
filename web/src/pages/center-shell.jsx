// 本地版自己的：策略中心、指标中心、插件中心共用的外壳（照平台 pages/market.jsx 的 CenterPage）——页头 + 页签；
// 同平台都分「市场」「我的」（策略中心另有「每天调仓」）。网址 ?tab=<页签> 直接进那一页；切到别的页面时这页只是藏起来，页签保留。
import { useEffect, useState } from 'preact/hooks'
import { Tabs } from '../ui/index.jsx'
import { NavTitle } from '../lib/nav-title.jsx'

function tabOf() {
  const m = /[?&]tab=([a-z]+)(?:&|$)/.exec(location.hash)
  return m ? m[1] : null
}

// tabs：[{ value, label, render }]；routes：这页认的网址（例如插件中心认 market 和 my-plugins）
export function CenterPage({ route, routes, title, sub, tabs, initialTab, pageOf }) {
  const ok = (t) => tabs.some((x) => x.value === t)
  const [tab, setTab] = useState(() => (ok(tabOf()) ? tabOf() : initialTab || tabs[0].value))
  useEffect(() => {
    const own = routes || [route]
    const on = () => {
      const cur = location.hash.replace(/^#\/?/, '').split('?')[0]
      if (own.indexOf(cur) < 0) return
      const t = tabOf()
      if (ok(t)) setTab(t)
    }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  useEffect(() => { document.title = title + ' · 股海星图' }, [title])
  const cur = tabs.filter((x) => x.value === tab)[0] || tabs[0]
  return (
    <div data-page={pageOf ? pageOf(cur.value) : route} data-center={route} data-center-tab={cur.value}>
      <div class="page-h"><NavTitle route={route} title={title} /><span class="muted small">{sub}</span></div>
      <div class="page-tabs mb"><Tabs value={cur.value} onChange={setTab} items={tabs.map((x) => ({ value: x.value, label: x.label }))} /></div>
      {cur.render()}
    </div>
  )
}
