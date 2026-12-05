// 本地版自己的（O3 第 1 批，方案 5.1、D24）：连接股海星图市场——填市场地址、配对（配对码 + 二维码）、已连接的账号概况、解绑。
// 「本机设置」里的「连接市场」卡片和导航里的「市场」页共用。只限本机的操作（改地址、连接、解绑）网关也会拦。
// O3 第 2 批：「市场」页连上以后是市场目录（社区插件、公开分享的作品），见文件后半。
// O3 第 3 批：目录里还有远程插件（上线的平台插件，装显示包、在平台上算）和收费作品（指标、选股公式，「添加」后在平台上算），
// 带价格和这个账号的状态（会员免费，D28）；按天购买、自动扣费在详情里（购买只限本机）。
// O4 第 2 批：策略作品的详情里有统一账本、订阅开关（盘中推送）和策略战绩（StrategyMarket，接口 /api/v1/signals/works/…）。
// 2026-12-05 产品负责人定：市场内容用卡片（照平台 pages/market.jsx 的 WorkCard、MarketCatalog，样式拷自平台 fix-create.css 的 .mk-*），
// 栏目同平台——策略中心、指标中心、插件中心各有「市场」页签（MarketCatalog scope=strategy / indicator / plugin），没连接时显示连接引导卡片（MarketPromo）；
// 导航里的 market 是「插件中心」（市场 + 我的插件）。
import { useEffect, useRef, useState } from 'preact/hooks'
import qrcode from 'qrcode-generator'
import { Button, Callout, Card, Drawer, Empty, ErrorState, Field, Icon, Input, Segmented, Skeleton, Switch, Tag, confirmDialog, toast } from '../ui/index.jsx'
import { authApi } from '../lib/auth.js'
import { UNIT, UNIT_HINT, newIdem, pts } from '../lib/billing.js'
import { isLocal, token } from '../lib/api.js'
import { noteMarket } from '../lib/market.js'
import { refreshNav } from '../lib/nav.js'
import { MyPluginsPage, kindNames, withGrant } from './plugins.jsx'
import { CenterPage } from './center-shell.jsx'
import { WorkBook } from './book-view.jsx'
import { WorkRecord } from './record-view.jsx'

const SCOPE = { market: '浏览市场', buy: '购买', remote: '远程插件', publish: '发布作品' }
const LEVEL = { normal: '基础版', member: '会员', internal: '内部用户' }
const day = (v) => (v ? String(v).slice(0, 10) : '--')

function useMarket(quiet) {        // quiet：不弹「已连上」（市场页和里面的连接卡片各有一份，只弹一次）
  const [st, setSt] = useState(null)
  const [err, setErr] = useState(null)
  const timer = useRef(0)
  const load = (fresh) => authApi.get('/api/v1/market/account' + (fresh === true ? '?refresh=1' : '')).then((o) => { noteMarket(o); setSt(o); setErr(null); return o }).catch((e) => { setErr(e); return null })
  useEffect(() => { load(); return () => clearTimeout(timer.current) }, [])
  // 等待授权时每 2 秒看一次（电脑上的股海星图在后台按市场给的间隔去问）
  useEffect(() => {
    clearTimeout(timer.current)
    if (st && st.state === 'pending') timer.current = setTimeout(() => load().then((o) => { if (o && o.state === 'connected' && !quiet) toast('已连上股海星图市场') }), 2000)
  }, [st])
  return [st, err, load, setSt]
}

function Countdown({ seconds }) {
  const [left, setLeft] = useState(seconds)
  useEffect(() => {
    const end = Date.now() + seconds * 1000
    const tick = () => setLeft(Math.max(0, Math.round((end - Date.now()) / 1000)))
    tick()
    const iv = setInterval(tick, 1000)
    return () => clearInterval(iv)
  }, [seconds])
  return <span class="tnum">{Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}</span>
}

function Pending({ st, local, onCancel }) {
  const qr = qrcode(0, 'M')
  qr.addData(st.verification)
  qr.make()
  return (
    <div class="row wrap hs-4" data-market-pending>
      <img src={qr.createDataURL(4, 2)} alt="授权二维码" width={qr.getModuleCount() * 4 + 16} style={{ imageRendering: 'pixelated', background: '#fff' }} />
      <div class="vs-2">
        <div class="small">配对码</div>
        <div class="tnum" style={{ fontSize: '28px', fontWeight: 700, letterSpacing: '2px' }} data-market-code>{st.user_code}</div>
        <div class="small">用手机扫二维码，或在已登录的股海星图平台网页打开「账号与设备 → 添加本地客户端」输入配对码，点「授权」。</div>
        <div class="small muted">还剩 <Countdown seconds={st.expires_in} />；授权后这里自动连上。</div>
        {st.last_error ? <div class="small" style={{ color: 'var(--warning)' }}>{st.last_error}（还在接着等）</div> : null}
        {local ? <div><Button size="sm" onClick={onCancel} data-market-cancel>不连了</Button></div> : null}
      </div>
    </div>
  )
}

function Connected({ st, local, onUnbind, onRefresh }) {
  const a = st.account || {}
  const u = a.user || {}
  return (
    <div class="vs-3" data-market-connected>
      {st.account_error ? <Callout tone="warn" title="现在取不到市场上的账号信息">{st.account_error.message}</Callout> : null}
      <table class="tbl kv"><tbody>
        <tr><td>平台账号</td><td><b>{u.display_name || u.phone || '--'}</b> {u.phone && u.phone !== u.display_name ? <span class="muted small">{u.phone}</span> : null}</td></tr>
        <tr><td>等级</td><td>{u.level ? <Tag tone={u.level === 'normal' ? undefined : 'brand'}>{LEVEL[u.level] || u.level}</Tag> : '--'}
          {u.member_until ? <span class="small muted"> 会员到 {day(u.member_until)}</span> : null}</td></tr>
        <tr><td>积分</td><td class="tnum">{a.points ? a.points.total + '（可用于插件 ' + a.points.plugin_spendable + '）' : '--'}
          <span class="small muted"> 只读，充值到平台网页</span></td></tr>
        <tr><td>这台电脑</td><td>{st.device_name} <span class="small muted">连接于 {day(st.connected_at)}</span>
          <div>{(st.scope || []).map((s) => <Tag>{SCOPE[s] || s}</Tag>)}</div></td></tr>
        <tr><td>市场地址</td><td class="small" style={{ wordBreak: 'break-all' }}>{st.url}</td></tr>
      </tbody></table>
      {local ? <div class="row hs-2"><Button onClick={onRefresh} data-market-refresh>刷新</Button><Button onClick={onUnbind} data-market-unbind>解绑</Button>
        <span class="small muted"> 解绑后远程插件停用，已经下载的免费作品照常能用。</span></div> : null}
    </div>
  )
}

export function MarketConnect({ compact, onState } = {}) {
  const local = isLocal()
  const [st, err, load, setSt] = useMarket()
  useEffect(() => { if (st && onState) onState(st) }, [st])
  const [url, setUrl] = useState(null)
  const [name, setName] = useState(null)
  const [busy, setBusy] = useState(false)
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!st) return <Skeleton height={80} />
  const act = (p) => { setBusy(true); return p.then((o) => { if (o && o.state) setSt(o); return o }).catch((e) => { toast(e.message); return null }).then((o) => { setBusy(false); return o }) }
  const saveSet = (body) => act(authApi.send('PUT', '/api/v1/market/settings', body)).then((o) => { if (o) { setUrl(null); setName(null); toast('已保存') } })
  const connect = () => act(authApi.post('/api/v1/market/connect', {}))
  const cancel = () => act(authApi.del('/api/v1/market/connect?pending=1'))
  const unbind = () => confirmDialog({ title: '解绑股海星图市场', body: '这台电脑和平台账号断开：远程插件停用，要用得重新连接。', ok: '解绑', danger: true })
    .then((ok) => ok && act(authApi.del('/api/v1/market/connect')).then((o) => {
      if (!o) return
      toast(o.cloud_revoked === false ? '本机已解绑；市场没连上，请到平台「账号与设备」里把这台电脑吊销' : '已解绑')
      load()
    }))
  if (st.state === 'connected') return <Connected st={st} local={local} onUnbind={unbind} onRefresh={() => load(true)} />
  if (st.state === 'pending') return <Pending st={st} local={local} onCancel={cancel} />
  if (!local) return <div class="small muted" data-market-remote>{st.state === 'unset' ? '还没设置市场地址。' : '还没连接市场。'}连接市场只能在电脑上做（「本机设置 → 连接市场」）。</div>
  const editingUrl = url !== null || st.state === 'unset'
  return (
    <div class="vs-3" data-market-setup>
      {st.error ? <Callout tone="warn" title="上次没连上">{st.error.message}</Callout> : null}
      {editingUrl ? (
        <Field label="市场地址" hint="股海星图平台的网址（浏览器里打开平台时地址栏的开头，例如 https://… ）">
          <div class="row hs-2"><div class="grow"><Input style={{ width: '100%' }} value={url !== null ? url : st.url} placeholder="https://"
            onInput={(e) => setUrl(e.currentTarget.value)} data-market-url /></div>
            <Button kind="primary" disabled={busy || !(url || '').trim()} onClick={() => saveSet({ url: (url || '').trim() })} data-market-url-save>保存</Button>
            {st.url ? <Button onClick={() => setUrl(null)}>取消</Button> : null}</div>
        </Field>
      ) : <div class="small">市场地址：<span style={{ wordBreak: 'break-all' }}>{st.url}</span> <a href="javascript:void 0" onClick={() => setUrl(st.url)}>改</a></div>}
      {!compact && st.url ? (
        <Field label="这台电脑的名字" hint="平台「账号与设备」里显示这个名字">
          <div class="row hs-2"><div class="grow"><Input style={{ width: '100%' }} value={name !== null ? name : st.device_name} onInput={(e) => setName(e.currentTarget.value)} data-market-name /></div>
            {name !== null && name.trim() !== st.device_name ? <Button onClick={() => saveSet({ device_name: name.trim() })}>保存</Button> : null}</div>
        </Field>
      ) : null}
      {st.url ? <div class="row hs-2"><Button kind="primary" disabled={busy} onClick={connect} data-market-connect>连接</Button>
        <span class="small muted">不用在这里输密码：点「连接」后在平台网页上授权这台电脑。</span></div> : null}
    </div>
  )
}

// 导航里的「市场」（O3 第 2 批，D5、D26、D27）：还没连接时只显示连接引导（市场一律要先授权设备）；
// 连上以后列出现在能用的：签名的社区插件（下载安装，签名用内置公钥验）、公开分享的作品（指标、选股公式、策略，下载存成本地副本）、
// 远程插件（装显示包，计算在平台上）、收费作品（添加后在平台上算）。下载、安装、添加、购买、检查更新只限本机（网关也会拦）。
function useCatalog(connected) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const load = () => authApi.get('/api/v1/market/catalog').then((o) => { setData(o); setErr(null) }).catch(setErr)
  useEffect(() => { if (connected) load() }, [connected])
  return [data, err, load]
}

const WHERE = { formula: { indicator: '#/indicators?tab=mine', screen: '#/screen' }, strategy: '#/strategies?tab=mine' }
const where = (x) => (x.type === 'strategy' ? WHERE.strategy : WHERE.formula[x.kind] || '#/indicators?tab=mine')
const stars = (x) => (x.rating ? '★ ' + x.rating + '（' + x.reviews + '）' : '还没有评价')

// 价格和这个账号的状态（平台 device_market._price / plugin_status 的 mode）
const MODE = { member: '会员免费', internal: '内部用户免费', free: '免费', author: '自己的作品', unavailable: '暂不可用' }
function priceText(p) {
  if (!p) return ''
  if (MODE[p.mode]) return MODE[p.mode]
  if (p.mode === 'entitled') return '已购买到 ' + day(p.entitled_until)
  const a = []
  if (p.per_use) a.push(p.per_use.price + ' 积分/' + (UNIT[p.per_use.unit] || p.per_use.unit))
  if ((p.per_day || []).length) a.push('按天 ' + pts(p.per_day[0].points) + ' 积分/' + p.per_day[0].days + ' 天起')
  return a.join('，') || '收费'
}

const RISK_NAME = { tool: '工具', analysis: '分析', signal: '信号' }      // 作品、插件的风险等级（和 ui 的 RiskNote 一致）

function ItemTags({ x }) {
  const remote = x.delivery === 'remote'
  if (x.type === 'plugin') {
    return [x.revoked ? <Tag tone="error">已下架</Tag> : null, x.update ? <Tag tone="warning">有新版本</Tag> : null,
      x.installed && !x.update ? <Tag tone="success">已安装 {x.installed.version}</Tag> : null, x.license ? <Tag outline>{x.license}</Tag> : null,
      remote ? <span data-remote-tag title="在股海星图平台上计算，本机只装显示部分"><Tag tone="info">远程</Tag></span> : null,
      remote && x.price ? <Tag outline>{priceText(x.price)}</Tag> : null]
  }
  if (remote && x.subscribe) return <span title="策略定义不出平台；订阅盘中推送后每个交易日 14:40 前收到当天 14:30 的调仓" data-sub-tag><Tag tone="info">订阅推送</Tag></span>   // 开源版加的（O4 第 2 批）
  if (remote) return [<span title="公式不出平台，添加后在平台上算"><Tag tone="info">收费</Tag></span>, x.price ? <Tag outline>{priceText(x.price)}</Tag> : null,
    x.added ? <Tag tone="success">已添加</Tag> : null]
  return (x.copies || []).length ? <Tag tone="success">已下载</Tag> : null
}

// 远程插件、收费作品的价格和购买（详情里）：会员、免费的只写一句；要付费的列按天的档（买）和按次价格，自动扣费开关和每天上限
function BillingBox({ pid, b, local, onDone }) {
  const [busy, setBusy] = useState(false)
  const [cap, setCap] = useState(String((b && b.prefs && b.prefs.daily_cap) || ((b && b.per_use && b.per_use.price * 10) || 0)))
  if (!b) return null
  if (MODE[b.mode]) return <div class="small" data-billing={b.mode}><Tag tone="success">{MODE[b.mode]}</Tag>{b.mode === 'member' ? ' 会员使用全部插件和作品不扣费。' : ''}</div>
  const buy = (o) => confirmDialog({ title: '按天购买', ok: '购买', body: '花 ' + pts(o.points) + ' 积分买 ' + o.days + ' 天（期间不限次）？积分从你的平台账号扣。' })
    .then((ok) => {
      if (!ok) return
      setBusy(true)
      authApi.post('/api/v1/me/plugins/' + pid + '/buy', { days: o.days, idem: newIdem() })
        .then((r) => { toast('已购买' + (r.until ? '，到 ' + day(r.until) : '')); onDone() })
        .catch((e) => toast(e.code === 'insufficient' ? '积分不足：请先在平台上充值或获取积分' : e.message)).then(() => setBusy(false))
    })
  const prefs = (auto) => authApi.post('/api/v1/me/plugins/' + pid + '/billing-prefs', { auto: auto, daily_cap: parseInt(cap, 10) || 0 })
    .then(() => { toast(auto ? '已打开自动扣费' : '已关闭自动扣费'); onDone() }).catch((e) => toast(e.message))
  const auto = !!(b.prefs && b.prefs.auto)
  return (
    <div class="vs-2" data-billing={b.mode}>
      {b.mode === 'entitled' ? <div class="small"><Tag tone="success">已购买</Tag> 到 {day(b.entitled_until)}，期间不限次。</div> : null}
      {b.per_use ? <div class="small">按次：{b.per_use.price} 积分 / {UNIT[b.per_use.unit] || b.per_use.unit}{b.ai_points ? '（另加 AI 算力 ' + b.ai_points + ' 积分）' : ''}，用的时候才扣，默认每次先确认。
        <div class="muted">{UNIT_HINT[b.per_use.unit] || ''}</div></div> : null}
      {(b.per_day || []).length ? <div class="row wrap hs-2 small"><span>按天（期间不限次）：</span>
        {b.per_day.map((o) => <Button size="sm" disabled={busy || !local || b.sellable === false} data-buy-days={o.days} onClick={() => buy(o)}>买 {o.days} 天 · {pts(o.points)} 积分</Button>)}</div> : null}
      {b.sellable === false ? <div class="small muted">暂时不能购买：{(b.problems || []).join('；')}</div> : null}
      {b.per_use ? <div class="row wrap hs-2 small"><Switch checked={auto} label="自动扣费（默认关）" onChange={prefs} />
        <span class="row hs-1">每天最多<Input type="number" min="1" value={cap} style={{ width: 90 }} onInput={(e) => setCap(e.currentTarget.value)} />积分</span>
        {b.spent_today ? <span class="muted">今天已扣 {b.spent_today} 积分</span> : null}</div> : null}
      <div class="small muted">计费按平台的规则，积分在平台账号上；会员使用全部插件和作品不扣费。{!local ? '购买只能在电脑上做。' : ''}</div>
    </div>
  )
}

// 从市场装插件（卡片上一键装、详情里装共用）：要同意权限时先弹框；装好后马上刷新左边的栏目（插件的页面出现在导航里）
function installPlugin(id, name) {
  return withGrant((g) => authApi.post('/api/v1/market/plugins/' + id + '/install', g ? { grant: g } : {}), '同意并安装')
    .then((r) => {
      if (!r) return null                      // 权限框点了取消
      toast(r.upgraded_from ? '「' + name + '」已更新到 ' + r.version : r.unchanged ? '已经是这个版本' : '已安装「' + name + '」')
      refreshNav()
      return r
    })
}

function PluginDetail({ id, local, onDone }) {
  const [d, setD] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = () => authApi.get('/api/v1/market/plugins/' + id).then(setD).catch((e) => toast(e.message))
  useEffect(() => { load() }, [id])
  if (!d) return <Skeleton height={120} />
  const install = () => {
    setBusy(true)
    installPlugin(id, d.name || id)
      .then((r) => { if (r) { load(); onDone() } })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const inst = d.installed
  const remote = d.delivery === 'remote'
  return (
    <div class="vs-3" data-market-plugin={id}>
      <div class="row hs-2 wrap"><span class="small muted">{d.author} · {d.id} · 版本 {d.version}</span><ItemTags x={Object.assign({ type: 'plugin', price: d.billing }, d)} /></div>
      {d.revoked ? <Callout tone="warn" title="市场已下架这个插件">{d.revoked}。装了的已停用，建议到「插件中心 → 我的」里卸载。</Callout> : null}
      {d.description ? <div class="small" style={{ whiteSpace: 'pre-wrap' }}>{d.description}</div> : null}
      <table class="tbl kv small"><tbody>
        <tr><td>放在哪</td><td>{(d.places || []).length ? d.places.join('、') : '--'}</td></tr>
        <tr><td>要的权限</td><td>{(d.permissions || []).length ? d.permissions.map((p) => <div>{p.text}</div>) : '不要个人数据、不联网'}</td></tr>
        {remote ? <tr><td>发给平台</td><td data-remote-inputs>计算时发股票代码、周期和参数{(d.inputs || []).map((x) => <div>{x.text}</div>)}<div class="muted">平台算完即丢、不保存；结果和插件数据存在你的电脑上</div></td></tr>
          : <tr><td>许可证</td><td>{d.license || '--'}（开源，在你自己的电脑上运行）</td></tr>}
        <tr><td>系统要求</td><td>{d.requires && d.requires.os ? d.requires.os.join('、') : '不限'}{d.requires && d.requires.plugins ? ' · 依赖 ' + Object.keys(d.requires.plugins).join('、') : ''}</td></tr>
        <tr><td>评价</td><td>{stars(d)} · {d.downloads || 0} 台电脑下载过</td></tr>
        <tr><td>版本</td><td>{(d.versions || []).slice(0, 5).map((v) => <div>{v.version} <span class="muted">{v.reviewed_at ? '审查于 ' + v.reviewed_at.slice(0, 10) : ''}</span></div>)}</td></tr>
      </tbody></table>
      {remote ? <BillingBox pid={id} b={d.billing} local={local} onDone={load} /> : null}
      <div class="small muted">{remote ? '远程插件在股海星图平台上计算（要连着市场），本机装的是平台签名的显示部分；装之前用开源版内置的公钥验签。'
        : '社区插件经过平台人工代码审查和签名；装之前用开源版内置的公钥验签，包被改过就不装。'}</div>
      {local && !d.revoked ? <div class="row hs-2">
        <Button kind="primary" disabled={busy || (inst && !d.update && inst.source === 'package')} onClick={install} data-market-install>
          {inst && inst.source === 'dev' ? '本地文件夹关联中' : d.update ? '更新到 ' + d.version : inst ? '已安装' : '安装'}</Button>
        {inst ? <a href="#/market?tab=mine" class="small">到「插件中心 → 我的」里设置</a> : null}</div> : null}
      {!local ? <div class="small muted">安装只能在电脑上做。</div> : null}
    </div>
  )
}

function WorkDetail({ x, local, onDone }) {
  const [d, setD] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = () => authApi.get('/api/v1/market/works/' + x.work_id).then(setD).catch((e) => toast(e.message))
  useEffect(() => { load() }, [x.work_id])
  if (!d) return <Skeleton height={120} />
  const download = () => {
    setBusy(true)
    authApi.post('/api/v1/market/works/' + x.work_id + '/download', {})
      .then((r) => { toast(r.existing ? '这个版本已经下载过：「' + r.name + '」' : '已存成「' + r.name + '」，可以随便改'); load(); onDone() })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  if (d.delivery === 'remote' && x.kind === 'strategy') return <PaidStrategy x={x} d={d} />
  if (d.delivery === 'remote') return <PaidWork x={x} d={d} local={local} onDone={() => { load(); onDone() }} />
  const copies = d.copies || []
  const def = d.definition || {}
  const src = d.source || (typeof def.source === 'string' ? def.source : x.kind === 'strategy' && def.definition && def.definition.formula ? def.definition.formula : '')   // 平台作品详情：公式 {source…}，策略 {definition}
  return (
    <div class="vs-3" data-market-work={x.work_id}>
      <div class="row hs-2 wrap"><span class="small muted">{d.author} · 第 {d.version} 版</span>{d.risk_level ? <Tag outline>{RISK_NAME[d.risk_level] || d.risk_level}</Tag> : null}</div>
      {d.summary ? <div class="small"><b>{d.summary}</b></div> : null}
      {d.description ? <div class="small" style={{ whiteSpace: 'pre-wrap' }}>{d.description}</div> : null}
      {(d.images || []).length ? <div class="mk-imgs">{d.images.map((i) => <img src={'/api/v1/market/work-images/' + i + '?token=' + encodeURIComponent(token())} alt="作品截图" loading="lazy" />)}</div> : null}
      {src ? <pre class="mk-src small" data-market-src>{src}</pre> : <div class="small muted">作者隐藏了公式源码；下载后可以在本机用，看不到写法。</div>}
      {d.report && d.report.summary ? <div class="small muted">平台标准回测见平台网页；本地下载后可以自己回测。</div> : null}
      {copies.length ? <div class="small">已下载：{copies.map((c) => <a href={where(c)} class="act">「{c.name}」（第 {c.version} 版）</a>)}</div> : null}
      {local ? <div class="row hs-2"><Button kind="primary" disabled={busy} onClick={download} data-market-download>下载到本机</Button>
        <span class="small muted">存成你自己的{x.kind === 'strategy' ? '策略' : x.kind === 'screen' ? '选股公式' : '指标'}，记着来源，可以随便改。</span></div>
        : <div class="small muted">下载只能在电脑上做。</div>}
      {x.kind === 'strategy' ? <StrategyMarket x={x} d={d} /> : null}
    </div>
  )
}

// 收费作品（指标、选股公式）：公式不出平台；「添加」记在平台账号上，添加后指标出现在 K 线页的「指标」里、选股公式出现在条件选股里
function PaidWork({ x, d, local, onDone }) {
  const [busy, setBusy] = useState(false)
  const toggle = () => {
    setBusy(true)
    const url = '/api/v1/market/works/' + x.work_id + '/add'
    ;(d.added ? authApi.del(url) : authApi.post(url, {}))
      .then((r) => { toast(r.added ? '已添加' : '已移除'); onDone() }).catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  return (
    <div class="vs-3" data-market-work={x.work_id} data-paid>
      <div class="row hs-2 wrap"><span class="small muted">{d.author} · 第 {d.version} 版</span>{d.risk_level ? <Tag outline>{RISK_NAME[d.risk_level] || d.risk_level}</Tag> : null}<ItemTags x={Object.assign({}, x, { added: d.added })} /></div>
      {d.summary ? <div class="small"><b>{d.summary}</b></div> : null}
      {d.description ? <div class="small" style={{ whiteSpace: 'pre-wrap' }}>{d.description}</div> : null}
      {(d.images || []).length ? <div class="mk-imgs">{d.images.map((i) => <img src={'/api/v1/market/work-images/' + i + '?token=' + encodeURIComponent(token())} alt="作品截图" loading="lazy" />)}</div> : null}
      <div class="small muted">收费作品的公式不出平台：添加后{x.kind === 'screen' ? '在「条件选股」里选它，' : '在 K 线页「指标」里打开，'}在股海星图平台上算（K 线也用平台的），按作品定价计费。</div>
      <BillingBox pid={d.plugin_id} b={d.billing} local={local} onDone={onDone} />
      {local ? <div class="row hs-2"><Button kind={d.added ? undefined : 'primary'} disabled={busy} onClick={toggle} data-work-add>{d.added ? '移除' : '添加'}</Button>
        {d.added ? <a href={x.kind === 'screen' ? '#/screen?work=' + x.work_id : '#/kline'} class="small">去用</a> : null}</div>
        : <div class="small muted">添加只能在电脑上做。</div>}
    </div>
  )
}

// 开源版加的（O4 第 2 批）：策略作品的统一账本、订阅开关和战绩（规则同网页版作品页）
function StrategyMarket({ x, d }) {
  return (
    <div class="vs-3" data-market-strategy={x.work_id}>
      <WorkBook wid={x.work_id} name={d.name || x.name} slots={d.slots} mine={d.mine} />
      <WorkRecord wid={x.work_id} />
      <div class="small muted">战绩里的回测段和上架后的账本都是按规则在虚拟资金上模拟的，历史表现不代表未来收益，不构成投资建议；开源版不连券商、不代客下单。</div>
    </div>
  )
}

// 收费策略（上架售卖的）：定义不出平台，不能下载；订阅盘中推送、看账本和战绩
function PaidStrategy({ x, d }) {
  return (
    <div class="vs-3" data-market-work={x.work_id} data-paid>
      <div class="row hs-2 wrap"><span class="small muted">{d.author} · 第 {d.version} 版</span>{d.risk_level ? <Tag outline>{RISK_NAME[d.risk_level] || d.risk_level}</Tag> : null}</div>
      {d.summary ? <div class="small"><b>{d.summary}</b></div> : null}
      {d.description ? <div class="small" style={{ whiteSpace: 'pre-wrap' }}>{d.description}</div> : null}
      {(d.images || []).length ? <div class="mk-imgs">{d.images.map((i) => <img src={'/api/v1/market/work-images/' + i + '?token=' + encodeURIComponent(token())} alt="作品截图" loading="lazy" />)}</div> : null}
      <div class="small muted">上架售卖的策略定义不出平台，不能下载；订阅盘中推送后每个交易日 14:40 前收到当天 14:30 的调仓（本机消息，按「消息推送」里的渠道推），在「策略中心 → 每天调仓」里看。</div>
      <StrategyMarket x={x} d={d} />
    </div>
  )
}

function ManifestBar({ m, local, onCheck }) {
  const revoked = (m.revoked || []).filter((r) => r.installed)
  return (
    <div class="vs-2" data-market-manifest>
      {revoked.map((r) => <Callout tone="warn" title={'「' + (r.name || r.id) + '」已被市场下架，已停用'}>{r.reason}。建议到「<a href="#/market?tab=mine">插件中心 → 我的</a>」里卸载。</Callout>)}
      {(m.updates || []).length ? <Callout tone="info" title="有插件可以更新">{m.updates.map((u) => <div>「{u.name}」{u.installed} → {u.latest}</div>)}</Callout> : null}
      <div class="small muted">插件签名清单：{m.seq ? '第 ' + m.seq + ' 份，' + (m.checked_at || '').replace('T', ' ').slice(0, 16) + ' 检查' : '还没检查过'}
        {local ? <a href="javascript:void 0" class="act" onClick={onCheck} data-market-check> 检查更新</a> : null}</div>
    </div>
  )
}

// ---------------------------------------------------------------- 市场卡片
const SCOPE_NAME = { plugin: '插件', indicator: '指标', strategy: '策略' }
const inScope = (scope, x) => (scope === 'plugin' ? x.type === 'plugin'
  : x.type !== 'plugin' && (scope === 'indicator' ? x.kind === 'indicator' || x.kind === 'screen' : x.kind === scope))
// 分类同平台（热门、最新、全部；指标另分主图、副图、选股）；插件另分本机运行、远程
const CATS = {
  strategy: [['hot', '热门'], ['new', '最新'], ['all', '全部']],
  indicator: [['hot', '热门'], ['new', '最新'], ['all', '全部'], ['main', '主图'], ['sub', '副图'], ['screen', '选股']],
  plugin: [['hot', '热门'], ['new', '最新'], ['all', '全部'], ['local', '本机运行'], ['remote', '远程']],
}
const HOT_MAX = 12                                        // 热门：有人用过的，按使用人数取前 12 个
const NEW_DAYS = 30                                       // 最新：30 天内上架的
const used = (x) => (x.installs || 0) + (x.downloads || 0)
function inCat(cat, x) {
  if (cat === 'hot') return used(x) > 0
  if (cat === 'new') return !!x.listed_at && Date.now() - Date.parse(x.listed_at) < NEW_DAYS * 86400000
  if (cat === 'main' || cat === 'sub') return x.kind === 'indicator' && (x.pane || 'sub') === cat
  if (cat === 'screen') return x.kind === 'screen'
  if (cat === 'local') return x.delivery !== 'remote'
  if (cat === 'remote') return x.delivery === 'remote'
  return true
}
// 卡片的类型和颜色（.mk-* 拷自平台）：策略、主图指标、副图指标、选股指标；本机运行的社区插件、平台的远程插件
function cardKind(x) {
  if (x.type === 'plugin') return x.delivery === 'remote' ? ['g-research', x.ai ? 'star' : 'globe', x.ai ? '远程 AI 插件' : '远程插件'] : ['g-create', 'plug', '本机插件']
  if (x.kind === 'strategy') return ['strategy', 'pulse', '策略']
  if (x.kind === 'screen') return ['screen', 'search', '选股指标']
  return x.pane === 'main' ? ['main', 'chart', '主图指标'] : ['sub', 'flow', '副图指标']
}
const signPct = (v) => (v > 0 ? '+' : '') + (v * 100).toFixed(1) + '%'
const toneOf = (v) => (v > 0 ? 'rise' : v < 0 ? 'fall' : '')
// 策略卡片的数字块（同平台 WorkKpis：年化收益最大，年均回撤；下面一行回测累计收益、最大回撤）
function WorkKpis({ bt }) {
  if (!bt || (bt.annual_return == null && bt.total_return == null)) return null
  const cell = (label, value, cls, attr) => <div class={'mk-kpi' + (cls ? ' ' + cls : '')} {...attr}><span class="mk-kpi-l">{label}</span><b class="tnum">{value}</b></div>
  return <div class="mk-kpis-wrap"><div class="mk-kpis">
    {bt.annual_return != null ? cell('年化收益', signPct(bt.annual_return), 'big ' + toneOf(bt.annual_return), { 'data-market-annual': '', title: '平台标准回测按年复利折算的收益' })
      : cell('标准回测', (bt.total_return * 100).toFixed(0) + '%', 'big ' + toneOf(bt.total_return))}
    {bt.avg_year_drawdown != null ? cell('年均回撤', Math.abs(bt.avg_year_drawdown * 100).toFixed(0) + '%', '', { title: '每个自然年里从高点回落最多的幅度，取各年平均' }) : null}
  </div>{bt.annual_return != null && bt.total_return != null ? <div class="small muted mk-kpi-foot">回测累计收益 <b class={'tnum ' + toneOf(bt.total_return)}>{(bt.total_return * 100).toFixed(0)}%</b>
    {bt.max_drawdown != null ? <span> · 最大回撤 <b class="tnum">{Math.abs(bt.max_drawdown * 100).toFixed(0)}%</b></span> : null}</div> : null}</div>
}
function cardPrice(x) {
  if (x.type === 'plugin') return x.delivery === 'remote' ? (x.price ? priceText(x.price) : '') : '免费 · 开源' + (x.license ? '（' + x.license + '）' : '')
  if (x.subscribe) return '上架售卖 · 订阅盘中推送'
  if (x.delivery === 'remote') return (x.price && MODE[x.price.mode] ? MODE[x.price.mode] : '收费' + (x.price ? ' · ' + priceText(x.price) : '')) + ' · 在平台上算'
  return '免费 · 公开分享，下载到本机'
}

// 卡片底部只标状态（价格、许可证在价格那一行）
function CardState({ x }) {
  if (x.type === 'plugin') {
    return [x.revoked ? <Tag tone="error">已下架</Tag> : null, x.update ? <Tag tone="warning">有新版本</Tag> : null,
      x.installed && !x.update ? <Tag tone="success">已安装</Tag> : null,
      x.delivery === 'remote' ? <span title="在股海星图平台上计算，本机只装显示部分"><Tag tone="info">远程</Tag></span> : null]
  }
  if (x.subscribe) return <span title="定义不出平台；订阅盘中推送后每个交易日 14:40 前收到当天 14:30 的调仓" data-sub-tag><Tag tone="info">订阅推送</Tag></span>
  if (x.delivery === 'remote') return x.added ? <Tag tone="success">已添加</Tag> : null
  return (x.copies || []).length ? <Tag tone="success">已下载</Tag> : null
}

// 卡片上的一键安装 / 更新（只在电脑上；下架的、本地文件夹关联中的、已经是最新版的不显示）
function CardInstall({ x, onDone }) {
  const [busy, setBusy] = useState(false)
  const inst = x.installed
  if (x.type !== 'plugin' || x.revoked || (inst && (inst.source === 'dev' || !x.update))) return null
  const go = (e) => {
    e.stopPropagation()
    setBusy(true)
    installPlugin(x.id, x.name).then((r) => { if (r) onDone() }).catch((er) => toast(er.message)).then(() => setBusy(false))
  }
  return <Button size="sm" kind="primary" disabled={busy} onClick={go} data-card-install={x.id}>{busy ? '正在装…' : x.update ? '更新' : '安装'}</Button>
}

function MarketCard({ x, onOpen, local, onDone }) {
  const k = cardKind(x)
  return (
    <Card class={'market-card mk mk-' + k[0]} data-market-item={x.id} data-card-kind={k[0]}>
      <div class="row hs-2"><span class="mk-ico" title={k[2]}><Icon name={k[1]} size={18} /></span>
        <span class="grow mk-head"><b class="mk-name" title={x.name}>{x.name}</b><span class="mk-kind">{k[2]}</span></span>
        {x.risk_level ? <Tag outline>{RISK_NAME[x.risk_level] || x.risk_level}</Tag> : null}</div>
      <div class="small muted">{x.author || ''}{x.type === 'plugin' ? ' · v' + x.version : ' · 第 ' + x.version + ' 版'}</div>
      {x.kind === 'strategy' ? <WorkKpis bt={x.backtest} /> : null}
      <div class="market-desc small" title={x.summary || ''}>{x.summary || '（暂无介绍）'}</div>
      {x.type === 'plugin' && (x.provides || []).length ? <div class="row wrap hs-1">{kindNames(x.provides).map((t) => <Tag outline>{t}</Tag>)}</div> : null}
      <div class="small market-price">{cardPrice(x)}{x.rating ? <span style={{ marginLeft: 8 }} title={x.reviews + ' 条评价'}>★ {x.rating}</span> : null}</div>
      <div class="row hs-2 small muted market-foot"><span>{x.type === 'plugin' ? (x.downloads || 0) + ' 台电脑装过' : (x.installs || 0) + ' 人添加'}</span><span class="grow" />
        <span class="row hs-1"><CardState x={x} /></span>
        <Button size="sm" onClick={() => onOpen(x)} data-market-open={x.id}>详情</Button>
        {local ? <CardInstall x={x} onDone={onDone} /> : null}</div>
    </Card>
  )
}

// 没连接市场时：三个中心的「市场」页签、首次向导里的连接引导（突出连上以后能用什么；不连也能用本机的功能）
export const MARKET_GAINS = [
  ['plug', '插件中心', '安装其他开发者做的插件：K 线图层、选股条件、数据源、消息推送……经平台审核、签名，装在这台电脑上运行'],
  ['pulse', '策略中心', '订阅别人的策略，每个交易日 14:40 前把当天 14:30 的调仓推给你；看实盘账本和战绩'],
  ['chart', '指标中心', '下载别人公开分享的指标、选股公式，存成你自己的、随便改；收费作品添加后在平台上算'],
  ['globe', '远程插件', '用股海星图平台上的插件（研究、诊断、选股器），计算在平台上，结果显示在你的电脑上'],
  ['coin', '发布作品', '把自己写的指标、策略、插件发布到市场，审核通过后别人能用，你赚积分'],
]
export function MarketGains({ only }) {
  const rows = only ? MARKET_GAINS.filter((g) => only.indexOf(g[1]) >= 0).concat(MARKET_GAINS.filter((g) => only.indexOf(g[1]) < 0)) : MARKET_GAINS
  return (
    <div class="mk-gains" data-market-gains>
      {rows.map((g, i) => <div class={'mk-gain' + (only && i < only.length ? ' on' : '')}><span class="mk-gain-ico"><Icon name={g[0]} size={18} /></span>
        <div><b>{g[1]}</b><div class="small muted">{g[2]}</div></div></div>)}
    </div>
  )
}
const PROMO_HEAD = { plugin: '插件中心', indicator: '指标中心', strategy: '策略中心' }
function MarketPromo({ scope, onState }) {
  return (
    <Card class="mk-promo" title={'连接股海星图市场，使用其他开发者的' + SCOPE_NAME[scope]} sub="不用在这里输密码：填平台网址、点「连接」，再在平台网页上确认这台电脑" data-market-promo={scope}>
      <div class="vs-3">
        <MarketGains only={[PROMO_HEAD[scope]]} />
        <MarketConnect compact onState={onState} />
        <div class="small muted">不连也能用：K 线、持仓、观察池、条件选股、自己写的指标和策略、本机回测都在这台电脑上。也可以以后在「本机设置 → 连接市场」里连。</div>
      </div>
    </Card>
  )
}

function Catalog({ scope, local, st }) {
  const [data, err, load] = useCatalog(true)
  const [cat, setCat] = useState('all')
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(null)
  useEffect(() => { if (data || err) document.documentElement.setAttribute('data-ready', '1') }, [data, err])
  // 网址 ?id=<作品或插件> 直接打开详情（图表里「去安装」、站内消息带过来的）
  useEffect(() => {
    if (!data) return
    const m = /[?&]id=([^&]+)/.exec(location.hash)
    const id = m ? decodeURIComponent(m[1]) : ''
    const hit = id && data.items.filter((x) => x.id === id)[0]
    if (hit) setOpen(hit)
  }, [data])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!data) return <Skeleton height={200} />
  const check = () => authApi.post('/api/v1/market/manifest', {}).then((o) => { toast(o.changed ? '已更新签名清单' : '没有变化'); load(); if (o.changed) refreshNav() }).catch((e) => toast(e.message))
  const kw = q.trim().toLowerCase()
  const mine = data.items.filter((x) => inScope(scope, x))
  const counts = {}
  CATS[scope].forEach((c) => { counts[c[0]] = mine.filter((x) => inCat(c[0], x)).length })
  let shown = mine.filter((x) => inCat(cat, x) && (!kw || (x.name + ' ' + (x.summary || '') + ' ' + (x.author || '')).toLowerCase().indexOf(kw) >= 0))
    .sort((a, b) => (cat === 'new' ? Date.parse(b.listed_at || 0) - Date.parse(a.listed_at || 0) : 0) || used(b) - used(a)
      || (scope === 'strategy' ? ((b.backtest && b.backtest.annual_return) || 0) - ((a.backtest && a.backtest.annual_return) || 0) : 0))
  if (cat === 'hot') shown = shown.slice(0, HOT_MAX)
  const who = (st.account && st.account.user && (st.account.user.display_name || st.account.user.phone)) || st.device_name
  return (
    <div class="vs-3" data-market-catalog={scope}>
      {scope === 'plugin' ? <ManifestBar m={data.manifest} local={local} onCheck={check} /> : null}
      <div class="row wrap hs-2" data-market-types>
        <Segmented value={cat} onChange={setCat} options={CATS[scope].map((c) => ({ value: c[0], label: c[1] + ' ' + (c[0] === 'hot' ? Math.min(HOT_MAX, counts.hot) : counts[c[0]]) }))} />
        <span class="grow" />
        <Input placeholder="搜名称、介绍、作者" value={q} onInput={(e) => setQ(e.currentTarget.value)} style={{ width: 220 }} data-market-search />
      </div>
      {scope === 'strategy' ? <div class="notice small" data-market-strategy-tip>策略：每个交易日 14:30 按规则在虚拟资金上自动调仓。公开分享的可以下载到本机改着用；上架售卖的定义不出平台，订阅盘中推送后 14:40 前收到当天的调仓（「每天调仓」页签里看）。</div> : null}
      {shown.length ? <div class="market-grid" data-market-list={scope}>{shown.map((x) => <MarketCard x={x} onOpen={setOpen} local={local} onDone={load} />)}</div>
        : <Empty title={kw ? '没有搜到' : '这里还没有' + SCOPE_NAME[scope]}>{cat === 'hot' ? '还没有人用过，看看「全部」。' : cat === 'new' ? NEW_DAYS + ' 天内没有新上架的，看看「全部」。'
          : scope === 'plugin' ? '社区插件经平台审核、签名后出现在这里；平台插件在这里远程使用。' : '作者公开分享的作品（下载到本机）和收费作品（添加后在平台上算）会出现在这里。'}</Empty>}
      <div class="small muted" data-market-bar>已连接股海星图市场：{who}<a href="#/settings" class="act"> 连接设置</a></div>
      {open ? <Drawer open title={open.name} onClose={() => setOpen(null)} cls="mk-drawer">
        {open.type === 'plugin' ? <PluginDetail id={open.id} local={local} onDone={load} /> : <WorkDetail x={open} local={local} onDone={load} />}
      </Drawer> : null}
    </div>
  )
}

// 三个中心的「市场」页签：连上了列卡片，没连显示连接引导
export function MarketCatalog({ scope }) {
  const local = isLocal()
  const [st, err, load] = useMarket(true)
  useEffect(() => { if (err || (st && st.state !== 'connected')) document.documentElement.setAttribute('data-ready', '1') }, [st, err])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!st) return <Skeleton height={200} />
  if (st.state !== 'connected') return <MarketPromo scope={scope} onState={(s) => { if (s.state === 'connected' && st.state !== 'connected') load() }} />
  return <Catalog scope={scope} local={local} st={st} />
}

// 导航里的「插件中心」（同平台）：市场 + 我的插件；旧网址 #/my-plugins 进「我的」
export function MarketPage({ initialTab } = {}) {
  return <CenterPage route="market" routes={['market', 'my-plugins']} title="插件中心" initialTab={initialTab}
    pageOf={(t) => (t === 'mine' ? 'my-plugins' : 'market')}
    sub="社区插件装在这台电脑上运行（经平台审核、签名），远程插件在股海星图平台上计算；装了才会出现在导航和图表里"
    tabs={[{ value: 'market', label: '市场', render: () => <MarketCatalog scope="plugin" /> },
      { value: 'mine', label: '我的', render: () => <MyPluginsPage embedded /> }]} />
}

export function MyPluginsHubPage() {
  return <MarketPage initialTab="mine" />
}
