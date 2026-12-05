// 顶栏铃铛：站内消息（插件的定时任务发的提醒）。每分钟取一次未读数，页面切回前台时立即取；
// 点开是消息列表（新的在前），点一条标已读并跳到它的页面；signal 类消息末尾是附的风险提示。
// 开源版加的：拷自平台 web/src/pages/notices.jsx（提交 2d95cad），去掉了「待处理的审核」（本机没有审核）和登录跳转；
// 抽屉里加了「推送渠道」入口（本机设置）。对照平台更新时别覆盖掉这几处。
import { useEffect, useState } from 'preact/hooks'
import { tagOf } from '../lib/notice-tag.js'
import { Button, Drawer, Empty, ErrorState, Skeleton, Tag, toast } from '../ui/index.jsx'
import { authApi } from '../lib/auth.js'

const POLL_MS = 60000

// 一律按北京时间显示（和行情、K 线一致），不看浏览器所在时区
function when(iso) {
  const bj = (t) => new Date(t + 8 * 3600e3)
  const d = bj(new Date(iso).getTime())
  const today = bj(Date.now())
  const p = (n) => ('0' + n).slice(-2)
  const same = d.getUTCFullYear() === today.getUTCFullYear() && d.getUTCMonth() === today.getUTCMonth() && d.getUTCDate() === today.getUTCDate()
  return (same ? '' : (d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ') + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes())
}

export function Bell({ me }) {
  const [unread, setUnread] = useState(0)
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!me) { setUnread(0); return undefined }
    let alive = true
    const tick = () => {
      if (document.hidden) return
      authApi.get('/api/v1/me/notifications/unread').then((o) => { if (alive) setUnread(o.unread) }).catch(() => {})
    }
    tick()
    const t = setInterval(tick, POLL_MS)
    document.addEventListener('visibilitychange', tick)
    return () => { alive = false; clearInterval(t); document.removeEventListener('visibilitychange', tick) }
  }, [me && me.id])
  // 别的页面（今日总览「全部消息」）要打开消息抽屉：发 atlas:notices 事件
  useEffect(() => { const f = () => setOpen(true); window.addEventListener('atlas:notices', f); return () => window.removeEventListener('atlas:notices', f) }, [])
  if (!me) return null
  const n = unread
  const label = '消息' + (unread ? '（' + unread + ' 条未读）' : '')
  return (
    <span class="bell" data-bell>
      <Button kind="ghost" icon="bell" aria-label={label} title={label} onClick={() => setOpen(true)} />
      {n > 0 && <span class="bell-n" data-bell-unread>{n > 99 ? '99+' : n}</span>}
      {open && <Notices onClose={() => setOpen(false)} onUnread={setUnread} />}
    </span>
  )
}

function Notices({ onClose, onUnread }) {
  const [list, setList] = useState(null)
  const [error, setError] = useState(null)
  const load = (before) => authApi.get('/api/v1/me/notifications' + (before ? '?before=' + before : '')).then((o) => {
    setList((cur) => (before && cur ? { items: cur.items.concat(o.items), more: o.more } : o))
    onUnread(o.unread)
  }).catch(setError)
  useEffect(() => { load() }, [])
  const read = (ids) => authApi.post('/api/v1/me/notifications/read', ids ? { ids: ids } : {}).then((o) => {
    onUnread(o.unread)
    const at = new Date().toISOString()
    setList((cur) => cur && Object.assign({}, cur, { items: cur.items.map((x) => (!ids || ids.indexOf(x.id) >= 0 ? Object.assign({}, x, { read_at: x.read_at || at }) : x)) }))
  }).catch((e) => toast(e.message))
  const go = (m) => { if (!m.read_at) read([m.id]); if (m.url) { location.hash = m.url.slice(1); onClose() } }
  const items = list ? list.items : []
  return (
    <Drawer open title="消息" onClose={onClose}>
      <div class="row hs-2" style={{ marginBottom: 8 }}>
        <span class="grow muted small">插件和市场（策略调仓、下架通知）发的提醒；只保留最近 180 天。<a href="#/settings" onClick={onClose}>推送到手机</a></span>
        <Button size="sm" kind="ghost" data-read-all onClick={() => read(null)} disabled={!items.some((x) => !x.read_at)}>全部已读</Button>
      </div>
      {error ? <ErrorState error={error} onRetry={() => load()} /> : !list ? <Skeleton height={120} /> : !items.length ? <Empty title="还没有消息">装了会发提醒的插件，并在「插件中心 → 我的」里打开它的自动运行后，提醒会出现在这里。</Empty> : (
        <div class="notices" data-notices>
          {items.map((m) => (
            <div class={'notice' + (m.read_at ? '' : ' unread')} data-notice={m.id} onClick={() => go(m)} role="button">
              <div class="row hs-2"><b class="grow">{m.title}</b>{m.tag || m.kind === 'signal' ? <span class={'ov-kind ' + tagOf(m).cls}>{tagOf(m).text}</span> : null}<span class="muted small tnum">{when(m.created_at)}</span></div>
              {m.lines.map((l) => <div class="small">{l}</div>)}
              {m.footer && <div class="small muted">{m.footer}</div>}
              {m.risk && <div class="small muted" data-risk>{m.risk}</div>}
            </div>
          ))}
          {list.more && <Button size="sm" kind="ghost" onClick={() => load(items[items.length - 1].id)}>更早的消息</Button>}
        </div>
      )}
    </Drawer>
  )
}
