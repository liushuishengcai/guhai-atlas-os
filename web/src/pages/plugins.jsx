// 开源版加的（O2 第 2 批）：插件页面加载器、「我的插件」。
//
// 拷自平台 web/src/pages/plugins.jsx（提交 2d95cad）的 parsePluginRoute、mountPage、PluginPage、PluginHeader、PluginSettings、KIND，
// 对照平台更新时别覆盖掉下面这些本地版的改动：
// - ctx 去掉计费（billing）、管理员重跑（admin / rerun）、扩展插件的计费状态；data（数据函数）O2 第 2 批后半接上，
//   run / runStatus / lastRun（用户自己运行插件的任务）O2 第 3 批接上；
// - 插件设置抽屉里加了「定时任务」一节（本地版的：怎么排的、最近几次运行、自己点「运行」）；
// - 「我的插件」是本机的：从文件安装 .atlaspkg、逐条同意权限、升级、回滚、停用、卸载（可选连数据一起删）、开发者模式
//   （装没签名的包、关联本机文件夹）；没有市场、价格、购买。安装、卸载这些只能在电脑上做（局域网设备只能看和改设置）。
//   O3 第 3 批：远程插件（runtime: remote，在平台上计算）标「远程」；授权弹窗显示远程插件发给平台什么（need 的 note）。
//
// - mountPage、unmountPage、COMPONENTS 挪到了 pages/plugin-mount.jsx（O2 第 3 批 3c：通达信模式也用，ctx 加了 tdx、symbol、jump）；
// - 「我的插件」里能在通达信里用的页面（清单 page 的 tdx 不是 false）给出通达信网页单元的地址。
//
// 插件页面约定（page 类型）：见 pages/plugin-mount.jsx。
import { render } from 'preact'
import { useEffect, useRef, useState } from 'preact/hooks'
import * as UI from '../ui/index.jsx'
import { authApi } from '../lib/auth.js'
import { ApiError, isLocal } from '../lib/api.js'
import { useReshow } from '../lib/reshow.js'
import { nav, refreshNav } from '../lib/nav.js'
import { NavTitle } from '../lib/nav-title.jsx'
import { mountPage, tdxPageUrl, unmountPage } from './plugin-mount.jsx'

const { Button, Card, Drawer, Empty, ErrorState, Input, Modal, PageHeader, Select, Skeleton, Switch, Tag, toast, confirmDialog } = UI
const DOMAINS = ['overview', 'market', 'trade', 'research', 'create', 'info', 'me']
export const KIND = { engine: '算法', indicator: '指标', layer: '图层', screener: '选股', block: '积木', strategy: '策略', page: '页面', job: '定时任务', ai: 'AI', analysis: '分析方法',
  card: '卡片', data: '数据', column: '表格列', datasource: '数据源', notifier: '推送渠道' }
export const kindNames = (kinds) => (kinds || []).filter((k) => KIND[k]).map((k) => KIND[k])
const ready = () => document.documentElement.setAttribute('data-ready', '1')

// 路由 p/<发布者>/<插件名>/<页面>
export function parsePluginRoute(r) {
  const m = /^p\/([a-z0-9-]+)\/([a-z0-9-]+)\/([a-z0-9-]+)$/.exec(r)
  return m ? { plugin: m[1] + '/' + m[2], page: m[3] } : null
}

export function PluginPage({ route }) {
  const pr = parsePluginRoute(route)
  const [info, setInfo] = useState(null)
  const [error, setError] = useState(null)
  const [hdr, setHdr] = useState({})
  const host = useRef(null)
  const rk = useReshow()
  const [, setNv] = useState(0)
  useEffect(() => nav.subscribe(() => setNv((v) => v + 1)), [])
  // 开发者模式的文件夹插件：导航里的版本号带文件摘要，改了文件导航刷新后版本变了，页面重新挂载（热重载）
  const it = nav.find(route)
  const navVer = it ? it.version : ''
  useEffect(() => {
    setInfo(null); setError(null); setHdr({})
    if (!pr) { setError({ code: 'not_found' }); return }
    authApi.get('/api/v1/me/plugins/' + pr.plugin + '/pages/' + pr.page).then(setInfo).catch(setError)
  }, [route, navVer])
  useEffect(() => {
    if (!info || !host.current) return
    const el = host.current
    const st = { alive: true, subs: [] }
    document.title = info.title + ' · 股海星图'
    mountPage(info, el, st, (o) => setHdr(o || {})).then(ready)
      .catch((e) => { if (st.alive) setError({ code: 'plugin_error', message: '插件页面加载失败：' + (e && e.message || e) }) })
    return () => unmountPage(st, el)
  }, [info, rk])
  useEffect(() => { if (error) ready() }, [error])
  if (error) {
    if (error.status === 404 || error.code === 'not_found') {
      return <div data-page="plugin-missing"><Empty title="这个页面不存在">插件没有安装、没有加载（停用了、开发者模式关了），或者没有这个页面。<div style={{ marginTop: 12 }}><Button onClick={() => { location.hash = '#/market?tab=mine' }}>去「插件中心 → 我的」</Button></div></Empty></div>
    }
    return <ErrorState error={error} />
  }
  return (
    <div data-page="plugin" data-plugin={pr ? pr.plugin : ''}>
      {!info && <Skeleton height={160} />}
      {info && <PluginHeader route={route} info={info} hdr={hdr} />}
      {info && !info.mobile && <div class="notice warning mb mobile-only">这个页面没有为手机设计，建议在电脑上使用。</div>}
      <div class="plugin-host plugin-box" ref={host} />
    </div>
  )
}

// 插件页的页头：板块取导航里这一页所在的分组
function PluginHeader({ route, info, hdr }) {
  const it = nav.find(route)
  const g = it ? nav.groups.filter((x) => x.key === it.group)[0] : null
  const dom = g && DOMAINS.indexOf(g.key) >= 0 ? g.key : 'me'
  return <PageHeader domain={dom} label={g ? g.title : null} title={(it && it.title) || info.title} sub={hdr.sub} extra={hdr.extra} />
}

// ---------------------------------------------------------------- 安装（请求体是插件包原样）、授权
function installRaw(buf, grant) {
  const q = grant ? '?grant=' + encodeURIComponent(grant.join(',')) : ''
  return fetch('/api/v1/plugins/install' + q, { method: 'POST', headers: { accept: 'application/json', 'content-type': 'application/octet-stream' }, body: buf })
    .then((r) => r.json().catch(() => null).then((b) => { if (!r.ok) throw new ApiError(r.status, b); return b }),
      () => { throw new ApiError(0, { error: { code: 'network', message: '连不上本地服务' } }) })
}

// 权限确认：逐条列出（个人数据、发消息、联网），勾了「我已了解」才能同意。返回 Promise<权限列表 | null>
function grantDialog(need, okText) {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const done = (v) => { render(null, host); host.remove(); resolve(v) }
    function GrantDialog() {
      const [ok, setOk] = useState(false)
      return (
        <Modal open title="请确认这个插件要的权限" onClose={() => done(null)} footer={[
          <Button onClick={() => done(null)}>取消</Button>,
          <Button kind="primary" disabled={!ok} data-grant-ok onClick={() => done(need.reduce((a, n) => a.concat(n.perms.map((p) => p.key)), []))}>{okText || '同意并安装'}</Button>]}>
          <div class="vs-2">
            {need.map((n) => (
              <div data-grant-plugin={n.plugin}>
                <div><b>「{n.name}」</b> 需要：</div>
                <ul class="small" style={{ margin: '4px 0 0 18px', padding: 0 }}>{n.perms.map((p) => <li data-grant={p.key}>{p.text}</li>)}</ul>
                {n.note ? <div class="small notice warning" data-grant-remote>{n.note}</div> : null}
              </div>
            ))}
            <div class="small muted">{need.some((n) => n.note) ? '远程插件在平台上计算，本机插件在这台电脑上运行。' : '插件在这台电脑上运行。'}联网只放行上面列出的域名；你的数据只在这个插件里使用，卸载插件即收回授权。</div>
            <label class="row hs-2 small"><input type="checkbox" checked={ok} onChange={(e) => setOk(e.currentTarget.checked)} data-grant-check /> 我已了解上面的权限</label>
          </div>
        </Modal>
      )
    }
    render(<GrantDialog />, host)
  })
}

// 先不带授权试一次；要授权就弹窗，同意后带上再调一次（市场页装插件也用，O3 第 2 批）
export function withGrant(call, okText) {
  return call(null).catch((e) => {
    const need = e.code === 'grant_required' && e.detail && e.detail.need
    if (!need) throw e
    return grantDialog(need, okText).then((g) => (g ? call(g) : null))
  })
}

const SOURCE = { package: '插件包', dev: '本地文件夹' }

// 能在通达信里用的页面（清单 page 的 tdx 不是 false）：给出通达信版面网页单元的地址（开源版加的，O2 第 3 批 3c）
function TdxLinks({ p }) {
  const pages = (p.pages || []).filter((pg) => pg.tdx !== false)
  if (!pages.length) return null
  const copy = (u) => {
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(u).then(() => toast('已复制'), () => toast('复制不了：手动选中复制'))
    else toast('复制不了：手动选中复制')
  }
  return (
    <div class="plg-tdx" data-tdx-links={p.id}>
      {pages.map((pg) => {
        const u = tdxPageUrl(location.origin, p.id, pg.id)
        return <div title="在通达信版面里加一个网页单元，地址填这个；通达信切股票时页面跟着切">
          通达信里用「{pg.title}」 <a href="javascript:void 0" onClick={() => copy(u)}>复制地址</a><code class="sel" data-tdx-url={pg.id}>{u}</code></div>
      })}
    </div>
  )
}

// ---------------------------------------------------------------- 「我的插件」
export function MyPluginsPage({ embedded } = {}) {      // embedded：放在「插件中心 → 我的」页签里，不要自己的页头
  const [st, setSt] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState('')
  const [setting, setSetting] = useState(null)
  const [link, setLink] = useState(false)
  const file = useRef(null)
  const local = isLocal()
  const rk = useReshow()
  const load = () => authApi.get('/api/v1/plugins').then((o) => { setSt(o); setError(null) }).catch(setError)
  useEffect(() => { if (!embedded) document.title = '我的插件 · 股海星图'; load().then(ready) }, [rk])
  const done = () => { setBusy(''); load(); refreshNav() }
  const fail = (e) => toast(e.message)

  const pick = () => { if (file.current) { file.current.value = ''; file.current.click() } }
  const onFile = (e) => {
    const f = e.currentTarget.files && e.currentTarget.files[0]
    if (!f) return
    setBusy('install')
    f.arrayBuffer().then((buf) => withGrant((g) => installRaw(buf, g)))
      .then((o) => {
        if (!o) return
        toast(o.unchanged ? '已经装了这个版本' : o.upgraded_from ? '已升级「' + o.installed + '」：' + o.upgraded_from + ' → ' + o.version : '已安装「' + o.installed + '」' + o.version)
      }).catch(fail).then(done)
  }
  const act = (p, what) => {
    const url = '/api/v1/me/plugins/' + p.id
    if (what === 'rollback') {
      return confirmDialog({ title: '换回上一个版本', body: '「' + p.name + '」从 ' + p.version + ' 换回 ' + p.previous + '？以后还可以再换回来。', ok: '换回' })
        .then((ok) => { if (!ok) return; setBusy(p.id); authApi.post(url + '/rollback').then((o) => toast('已换回 ' + o.version)).catch(fail).then(done) })
    }
    if (what === 'enable') { setBusy(p.id); return authApi.post(url + '/enabled', { enabled: !p.enabled }).then((o) => toast(o.enabled ? '已启用' : '已停用')).catch(fail).then(done) }
    if (what === 'grant') {
      const need = [{ plugin: p.id, name: p.name, perms: p.grants.filter((g) => p.missing_grants.indexOf(g.key) >= 0) }]
      return grantDialog(need, '同意').then((g) => { if (!g) return; setBusy(p.id); authApi.post(url + '/grant', { grant: g }).then(() => toast('已授权')).catch(fail).then(done) })
    }
    if (what === 'remove') {
      let purge = false
      const body = <div class="vs-2"><div>{p.source === 'dev' ? '取消关联后，它的页面会从导航里消失；你的文件夹不会动。' : '卸载后，它的页面会从导航里消失，插件文件删掉。'}</div>
        <label class="row hs-2 small"><input type="checkbox" onChange={(e) => { purge = e.currentTarget.checked }} data-purge /> 连这个插件存的数据和设置一起删（不勾就保留，重新安装可以接着用）</label></div>
      return confirmDialog({ title: p.source === 'dev' ? '取消关联' : '卸载插件', body: body, ok: p.source === 'dev' ? '取消关联' : '卸载', danger: true })
        .then((ok) => { if (!ok) return; setBusy(p.id); authApi.del(url + (purge ? '?purge=1' : '')).then(() => toast('已卸载「' + p.name + '」')).catch(fail).then(done) })
    }
  }
  const setDev = (on) => {
    const go = () => authApi.post('/api/v1/plugins/dev', { on: on }).then(() => { toast(on ? '已打开开发者模式' : '已关闭开发者模式'); done() }).catch(fail)
    if (!on) return go()
    return confirmDialog({ title: '打开开发者模式', ok: '打开', danger: true,
      body: '开发者模式下可以安装没有签名的插件包、关联本机文件夹里正在写的插件。这些插件没人审核过，能读写它申请的数据、连它申请的网址。只装你自己写的、或者你信得过的人给的。' })
      .then((ok) => ok && go())
  }

  const rows = st ? st.plugins : null
  return (
    <div data-page="my-plugins">
      <div class={embedded ? 'row hs-2 mb' : 'page-h'}>{embedded ? null : <NavTitle route="my-plugins" title="我的插件" />}<span class="muted small">本机插件在这台电脑上运行，远程插件在股海星图平台上计算；装了才会出现在导航和图表里</span><span class="grow" />
        {local && <span class="row hs-2">
          <input type="file" accept=".atlaspkg" ref={file} style={{ display: 'none' }} onChange={onFile} data-pkg-file />
          {st && st.dev_mode && <Button onClick={() => setLink(true)} data-dev-link>关联本地文件夹</Button>}
          <Button kind="primary" onClick={pick} disabled={busy === 'install'} data-install>{busy === 'install' ? '正在安装…' : '从文件安装'}</Button></span>}
      </div>
      {!local && <div class="notice warning mb">安装、卸载、升级插件只能在电脑上做；这台设备可以使用插件、改插件设置。</div>}
      {st && st.dev_mode && <div class="notice error mb" data-dev-on>开发者模式开着：没有签名的插件和本地文件夹里的插件也会加载。不用时请关掉。</div>}
      <Card flush>
        {error ? <ErrorState error={error} onRetry={load} /> : !rows ? <div style={{ padding: 16 }}><Skeleton height={80} /></div> : !rows.length
          ? <Empty title="还没有装插件">插件是 .atlaspkg 文件。拿到以后点右上角「从文件安装」；装之前会列出它要的权限，同意了才装。</Empty> : (
          <div class="tbl-wrap fit">
            <table class="tbl plg-tbl" data-plugins>
              <thead><tr><th>插件</th><th>类型</th><th>出现在</th><th>来源</th><th>状态</th><th class="acts">操作</th></tr></thead>
              <tbody>{rows.map((p) => (
                <tr data-plugin-id={p.id}>
                  <td><div><b>{p.name}</b> <span class="muted small tnum">v{p.version}</span></div><div class="muted small">{p.id}{p.license ? ' · ' + p.license : ''}</div></td>
                  <td class="plg-kinds">{kindNames(p.kinds).map((t) => <Tag>{t}</Tag>)}</td>
                  <td class="small plg-wrap">{(p.places || []).join('、') || '--'}{local && p.loaded ? <TdxLinks p={p} /> : null}</td>
                  <td class="small plg-wrap">{SOURCE[p.source] || p.source}{p.source === 'dev' ? <div class="muted ellipsis" title={p.dev_path}>{p.dev_path}</div> : null}
                    <div>{p.signed ? <Tag tone="success">已签名</Tag> : p.source === 'package' ? <Tag tone="warning">没有签名</Tag> : null}
                      {p.runtime === 'remote' ? <span data-remote title="在股海星图平台上计算，要连着市场；计费按平台的规则（会员免费）"><Tag tone="info">远程</Tag></span> : null}</div></td>
                  <td class="plg-wrap" data-state>{p.loaded ? <Tag tone="success">在用</Tag> : <Tag tone={p.enabled ? 'error' : undefined}>{p.enabled ? '没有加载' : '已停用'}</Tag>}
                    {p.problem && p.enabled && <div class="small muted" data-problem>{p.problem}</div>}
                    {(p.missing_grants || []).length > 0 && <div class="small"><Tag tone="warning">有权限没同意</Tag> {local && <a href="javascript:void 0" data-regrant={p.id} onClick={() => act(p, 'grant')}>查看并同意</a>}</div>}
                    {(p.required_by || []).length > 0 && <div class="small muted">被 {p.required_by.join('、')} 依赖</div>}</td>
                  <td class="acts">{p.loaded && ((p.settings || []).length > 0 || (p.jobs || []).length > 0) && <button type="button" class="act" data-settings={p.id} onClick={() => setSetting(p)}>设置</button>}
                    {local && p.previous && p.source === 'package' && <button type="button" class="act" disabled={busy === p.id} data-rollback={p.id} onClick={() => act(p, 'rollback')}>换回 {p.previous}</button>}
                    {local && <button type="button" class="act" disabled={busy === p.id} data-enable={p.id} onClick={() => act(p, 'enable')}>{p.enabled ? '停用' : '启用'}</button>}
                    {local && <button type="button" class="act danger" disabled={busy === p.id} data-remove={p.id} onClick={() => act(p, 'remove')}>{p.source === 'dev' ? '取消关联' : '卸载'}</button>}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Card>
      {local && st && <Card title="开发者模式" class="mt-4">
        <div class="vs-2">
          <span data-dev-switch><Switch checked={st.dev_mode} label="开发者模式" onChange={setDev} /></span>
          <div class="small muted">写插件时用：可以安装没有签名的插件包，可以关联本机文件夹（改了文件马上生效）。正式发布的插件都有签名，平时不用打开。
            本机插件接口版本 {st.core}，系统 {st.os}。</div>
        </div>
      </Card>}
      {setting && <PluginSettings p={setting} onClose={() => setSetting(null)} />}
      {link && <LinkDialog onClose={() => setLink(false)} onDone={() => { setLink(false); done() }} />}
    </div>
  )
}

function LinkDialog({ onClose, onDone }) {
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const go = () => {
    setBusy(true)
    withGrant((g) => authApi.post('/api/v1/plugins/dev/link', { path: path, grant: g || undefined }), '同意并关联')
      .then((o) => { if (o) { toast('已关联「' + o.linked + '」'); onDone() } }).catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  return (
    <Modal open title="关联本地文件夹" onClose={onClose} footer={[<Button onClick={onClose}>取消</Button>,
      <Button kind="primary" disabled={!path.trim() || busy} onClick={go} data-link-ok>关联</Button>]}>
      <div class="vs-2">
        <div class="small">填插件文件夹的完整路径（里面有 manifest.yaml）。文件留在原处，改了马上生效，不用重新打包。</div>
        <Input value={path} placeholder={'例如 D:\\my-plugins\\hello'} onInput={(e) => setPath(e.currentTarget.value)} data-link-path />
      </div>
    </Modal>
  )
}

const TIME_SLOTS = []
for (let hh = 6; hh < 23; hh++) for (let mm = 0; mm < 60; mm += 5) { const t = (hh < 10 ? '0' : '') + hh + ':' + (mm < 10 ? '0' : '') + mm; TIME_SLOTS.push({ value: t, label: t }) }
// 插件设置（清单 settings 和列的 options，按声明生成）：单选、开关、运行时间；改了立即保存，插件下次计算时用
function PluginSettings({ p, onClose }) {
  const [st, setSt] = useState(null)
  const [error, setError] = useState(null)
  const url = '/api/v1/me/plugins/' + p.id + '/options'
  useEffect(() => { authApi.get(url).then(setSt).catch(setError) }, [p.id])
  const save = (key, value) => authApi.send('PUT', url, { key: key, value: value })
    .then((o) => { setSt(Object.assign({}, st, { options: o.options })); toast('已保存') }).catch((e) => toast(e.message))
  return (
    <Drawer open title={'「' + p.name + '」设置'} onClose={onClose}>
      {error ? <ErrorState error={error} /> : !st ? <Skeleton height={80} /> : (
        <div class="vs-3" data-plugin-settings={p.id}>
          {st.settings.map((o) => (
            <div class="field" data-setting={o.key}>
              {o.type === 'bool'
                ? <Switch checked={!!st.options[o.key]} label={o.label} onChange={(v) => save(o.key, v)} />
                : o.type === 'time'
                  ? [<label>{o.label}</label>, <Select value={st.options[o.key]} data-time={o.key} onChange={(e) => save(o.key, e.currentTarget.value)}
                      options={TIME_SLOTS} />]
                  : [<label>{o.label}</label>, <Select value={st.options[o.key]} onChange={(e) => save(o.key, e.currentTarget.value)}
                    options={Object.keys(o.choices).map((k) => ({ value: k, label: o.choices[k] }))} />]}
              {o.help && <div class="hint">{o.help}</div>}
            </div>
          ))}
          {(p.jobs || []).length > 0 && <PluginJobs pid={p.id} gen={st.options} />}
        </div>
      )}
    </Drawer>
  )
}

// 开源版加的：插件的定时任务（怎么排的、最近几次运行；能自己运行的有「运行」按钮）。gen 变了（改了自动运行、时间）就重取
const RUN_STATE = { queued: ['排队', 'neutral'], running: ['运行中', 'info'], done: ['成功', 'success'], failed: ['失败', 'error'] }
const bjTime = (sec) => { if (!sec) return ''; const d = new Date(sec * 1000 + 8 * 3600e3); const p = (n) => ('0' + n).slice(-2); return (d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) }

function PluginJobs({ pid, gen }) {
  const [o, setO] = useState(null)
  const [error, setError] = useState(null)
  const load = () => authApi.get('/api/v1/me/plugins/' + pid + '/jobs').then((x) => { setO(x); setError(null) }).catch(setError)
  useEffect(() => { load() }, [pid, gen])
  const busy = o && o.jobs.some((j) => j.runs.some((r) => r.state === 'queued' || r.state === 'running'))
  useEffect(() => { if (!busy) return undefined; const t = setInterval(load, 2000); return () => clearInterval(t) }, [busy])
  const run = (j) => authApi.post('/api/v1/plugin-runs/' + pid + '/' + j.id, { params: {} })
    .then(() => { toast('开始运行'); load() }).catch((e) => toast(e.message))
  if (error) return <ErrorState error={error} />
  if (!o) return <Skeleton height={60} />
  return (
    <div class="plugin-jobs" data-plugin-jobs={pid}>
      <h4>定时任务</h4>
      {o.jobs.map((j) => (
        <div class="plugin-job" data-job={j.id}>
          <div class="row hs-2"><b class="grow">{j.title}</b>
            {j.on_demand && <Button size="sm" data-job-run={j.id} onClick={() => run(j)} disabled={j.runs.some((r) => r.trigger === 'manual' && (r.state === 'queued' || r.state === 'running'))}>运行</Button>}</div>
          <div class="small muted">{j.schedule ? (j.user_job && !j.auto ? '自动运行关着（打开上面的「自动运行」才按时运行）' : j.schedule + (j.after ? '，K 线库更新到当天以后' : '')) : '只在你点「运行」时运行'}</div>
          {j.runs.length > 0 && <div class="job-runs small">{j.runs.map((r) => (
            <div class="row hs-2" data-run={r.id}><span class="tnum muted">{bjTime(r.queued_at)}</span><span>{r.trigger === 'manual' ? '手动' : '定时'}</span>
              <Tag tone={RUN_STATE[r.state][1]}>{RUN_STATE[r.state][0]}</Tag>
              <span class="grow muted" title={r.error || ''}>{r.error ? r.error.slice(0, 60) : r.seconds != null ? r.seconds + ' 秒' : ''}</span></div>))}</div>}
        </div>
      ))}
    </div>
  )
}
