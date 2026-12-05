// 平台页面的标题：和插件页的页头一样，上面一行是导航里这一页所在的分组（左侧色条），标题用导航里的名字
// （管理员在侧栏改了名，页面标题跟着变；用户点的是什么，看到的就是什么）。导航里没有这一页时用 title。
import { useEffect, useState } from 'preact/hooks'
import { nav } from './nav.js'

const DOMAINS = ['overview', 'market', 'trade', 'research', 'create', 'info', 'me']

export function NavTitle({ route, title }) {
  const [, setV] = useState(0)
  useEffect(() => nav.subscribe(() => setV((v) => v + 1)), [])
  const it = route ? nav.find(route) : null
  const g = it ? nav.groups.filter((x) => x.key === it.group)[0] : null
  return (
    <div class="page-h-t">
      {g ? <div class={'sec-label dom-' + (DOMAINS.indexOf(g.key) >= 0 ? g.key : 'me')}><i />{g.title}</div> : null}
      <h1>{(it && it.title) || title}</h1>
    </div>
  )
}
