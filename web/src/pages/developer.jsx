// 本地版自己的（O4 第 1、3 批；方案 8.2、8.3）：开发者中心——发布到股海星图市场的作品的审核进度、收入，策略的订阅人数，上传插件包。
// 数据都在平台账号上（/api/v1/publish/… 转发市场 /publish/v1，设备权限 publish）：本机只看、只做发布相关的操作；
// 成为开发者、入驻申请、申诉、提现在平台网页上做（链接到平台）。作品的发布、提交新版本在「指标中心」「策略中心」的列表里（pages/listing.jsx）。
// 插件包：上传 atlas plugin pack 打的 .atlaspkg（或命令行 atlas plugin publish），同网页版的插件审核（自动检查、内容审核、代码审查）。
import { useEffect, useRef, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { isLocal } from '../lib/api.js'
import { marketUrl, offlineCode } from '../lib/market.js'
import { Button, Card, Empty, ErrorState, Skeleton, Tag, toast } from '../ui/index.jsx'
import { NavTitle } from '../lib/nav-title.jsx'

const ready = () => document.documentElement.setAttribute('data-ready', '1')
const fmt = (n) => (n == null ? '--' : Number(n).toLocaleString('zh-CN'))
const when = (iso) => { if (!iso) return ''; const d = new Date(new Date(iso).getTime() + 8 * 3600e3); const p = (n) => ('0' + n).slice(-2); return d.getUTCFullYear() + '-' + p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) }
const KIND = { indicator: '指标', screen: '选股公式', strategy: '策略' }
const STATUS = { draft: ['还没提交', ''], reviewing: ['审核中', 'info'], approved: ['已上架', 'success'], rejected: ['被退回', 'error'],
  failed: ['自动检查没过', 'error'], withdrawn: ['已撤回', ''], offline: ['已下线', ''], delisted: ['被平台下架', 'error'], suspended: ['被举报暂停展示', 'warning'] }
const WHERE = { indicator: '#/indicators?tab=mine', screen: '#/indicators?tab=mine', strategy: '#/strategies?tab=mine' }
const Web = ({ path, children }) => (marketUrl(path) ? <a href={marketUrl(path)} target="_blank" rel="noopener">{children}</a> : <span>{children}</span>)

// ---------------------------------------------------------------- 作品：审核进度（发布、管理在各中心的列表里）
function Works({ d }) {
  const works = d.works || []
  const subs = d.subscribers || {}
  if (!works.length) return <Card title="我的作品"><Empty title="还没有发布过作品">在「<a href="#/indicators?tab=mine">指标中心</a>」「<a href="#/strategies?tab=mine">策略中心</a>」「我的」列表里点「发布」，把自己写的指标、选股公式、策略发布到市场。</Empty></Card>
  return (
    <Card title="我的作品" sub="发布、提交新版本、改价、下线在各中心的列表里点「管理」" flush data-dev-works>
      <div class="tbl-wrap"><table class="tbl"><thead><tr><th>作品</th><th>类型</th><th>状态</th><th>最近一版</th><th class="num">订阅（盘中推送）</th><th>本机</th></tr></thead>
        <tbody>{works.map((w) => {
          const st = STATUS[w.status] || [w.status, '']
          const v = (w.versions || [])[0]
          return <tr data-dev-work={w.id}>
            <td><b>{w.name}</b><div class="small muted">{w.price_text}</div></td>
            <td>{KIND[w.kind] || w.kind}{w.mode === 'share' ? <Tag outline>公开分享</Tag> : null}</td>
            <td><Tag tone={st[1]}>{st[0]}</Tag>{w.live_version != null ? <span class="small muted"> 在线第 {w.live_version} 版</span> : null}</td>
            <td class="small">{v ? <span>第 {v.version} 版 · {when(v.submitted_at)}{v.errors && v.errors.length ? <div class="err-text">{v.errors[0]}</div> : null}{v.note ? <div>审核意见：{v.note}</div> : null}</span> : '--'}</td>
            <td class="num">{w.kind === 'strategy' ? fmt(subs[String(w.id)] || 0) + ' 人' : '--'}</td>
            <td class="small">{w.local ? <a href={WHERE[w.local.kind]}>「{w.local.name}」</a> : <span class="muted" title="不是从这台电脑发布的，或本机的已经删了">--</span>}
              {w.local && w.local.changed ? <Tag tone="warning">有新改动</Tag> : null}</td>
          </tr>
        })}</tbody></table></div>
    </Card>
  )
}

// ---------------------------------------------------------------- 收入（只看；提现在平台网页上）
function Income({ d }) {
  const inc = d.income || {}
  const stats = d.stats || {}
  const nameOf = {}
  ;(d.works || []).forEach((w) => { nameOf[w.plugin_id] = w.name })
  const month = (stats.by_item || []).reduce((a, x) => a + x.month, 0)
  const daily = []
  const got = {}
  ;(stats.daily || []).forEach((x) => { got[x.day] = x.points })
  for (let i = 29; i >= 0; i--) { const t = new Date(Date.now() + 8 * 3600e3 - i * 86400e3).toISOString().slice(0, 10); daily.push({ day: t, v: got[t] || 0 }) }
  const top = Math.max.apply(null, daily.map((x) => x.v).concat([1]))
  return (
    <Card title="收入" sub="积分在平台账号上；提现在平台网页的开发者中心里申请" extra={<Web path="/#/developer">去平台提现</Web>} data-dev-income>
      <div class="vs-3">
        <div class="grid dev-tiles" data-dev-tiles>
          {[['本月收入（积分）', fmt(month)], ['累计收入', fmt(inc.total)], ['冻结·待结算', fmt(inc.frozen), '按天售出的，使用期结束后结算'],
            ['可提现', fmt(inc.withdrawable), inc.frozen_withdraw ? '提现中 ' + fmt(inc.frozen_withdraw) : '']]
            .map((t) => <div class="bt-tile"><div class="label">{t[0]}</div><div class="value tnum">{t[1]}</div>{t[2] && <div class="small muted">{t[2]}</div>}</div>)}
        </div>
        <div class="grid cols-2">
          <div class="vs-1"><b class="small">近 30 天收入（积分）</b>
            {daily.some((x) => x.v) ? <div>
              <div class="dev-bars" data-dev-daily>{daily.map((x) => <i title={x.day + '：' + x.v} style={{ height: Math.max(1, x.v / top * 100) + '%' }} class={x.v ? 'on' : ''} />)}</div>
              <div class="row between small muted"><span>{daily[0].day}</span><span>{daily[daily.length - 1].day}</span></div>
            </div> : <div class="small muted">近 30 天还没有收入。非会员按天购买、按次使用你的作品，或订阅你的策略时产生收入；会员使用作品不产生收入（订阅策略会员也要付）。</div>}
          </div>
          <div class="vs-1"><b class="small">按作品 / 插件</b>
            {!(stats.by_item || []).length ? <div class="small muted">还没有收入。</div>
              : <div class="tbl-wrap" style={{ maxHeight: 240 }}><table class="tbl"><thead><tr><th>作品 / 插件</th><th class="num">本月</th><th class="num">累计</th><th class="num">笔数</th></tr></thead>
                <tbody>{stats.by_item.map((x) => <tr><td class="small">{nameOf[x.id] || x.id}</td><td class="num">{fmt(x.month)}</td><td class="num">{fmt(x.points)}</td><td class="num">{x.orders}</td></tr>)}</tbody></table></div>}
          </div>
        </div>
        {(inc.items || []).length > 0 && <details><summary class="small">收入明细（最近 {inc.items.length} 笔）</summary>
          <div class="tbl-wrap" style={{ maxHeight: 320 }}><table class="tbl"><thead><tr><th>时间</th><th>作品 / 插件</th><th>方式</th><th class="num">积分</th><th>状态</th></tr></thead>
            <tbody>{inc.items.map((i) => <tr><td class="tnum">{when(i.created_at)}</td><td>{nameOf[i.plugin] || i.plugin}</td><td>{i.kind === 'per_day' ? '按天' : '按次'}</td>
              <td class="num">{fmt(i.amount)}</td><td>{i.frozen ? '冻结中，' + i.settle_on + ' 结算' : '已结算'}</td></tr>)}</tbody></table></div></details>}
        <div class="small muted">按次的收入用完就结算；按天的要等买方的使用期结束才结算，之前算「冻结中」。</div>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- 插件包（第 3 批；拷自平台 pages/plugin-packages.jsx，接口改成本地转发）
const PST = { queued: ['排队中', 'info'], checking: ['自动检查中', 'info'], submitted: ['已提交', 'success'], failed: ['没收下', 'error'] }
const REVIEW = { checked: ['等审核', 'warning'], failed: ['自动检查没过', 'error'], approved: ['已通过', 'success'], rejected: ['退回', 'error'], content_ok: ['等代码审查', 'warning'] }
const PKG_MAX = 8 * 1024 * 1024

function toBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result).replace(/^data:[^,]*,/, ''))
    r.onerror = () => reject(new Error('读不了这个文件'))
    r.readAsDataURL(file)
  })
}

function Report({ rep }) {
  return <div class="vs-2 small" data-upload-detail>
    {rep.errors.length ? <div><b class="err">没通过的（{rep.errors.length} 条，改好后升版本号重新上传）</b>
      <ul style={{ margin: '4px 0 0 18px' }}>{rep.errors.map((e) => <li>{e}</li>)}</ul></div> : <div class="muted">自动检查没有错误</div>}
    {rep.tests ? <div><b>测试：</b>{rep.tests_ok === false ? <span class="err">{rep.tests}</span> : rep.tests}</div> : null}
    {rep.tests_tail ? <pre class="upload-tail">{rep.tests_tail}</pre> : null}
    {rep.warnings.length ? <div><b>提醒（审核员会看）</b><ul style={{ margin: '4px 0 0 18px' }}>{rep.warnings.map((e) => <li class="muted">{e}</li>)}</ul></div> : null}
    {rep.notes.length ? <div><b>审核意见：</b>{rep.notes.join('；')}</div> : null}
  </div>
}

export function PluginPackages() {
  const [d, setD] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(null)
  const file = useRef(null)
  const load = () => authApi.get('/api/v1/publish/plugin-packages').then((o) => { setD(o); setErr(null) }).catch(setErr)
  useEffect(() => { load() }, [])
  useEffect(() => {                                  // 有排队、检查中的：每 10 秒刷新
    if (!d || !d.uploads.some((u) => u.status === 'queued' || u.status === 'checking')) return undefined
    const t = setTimeout(load, 10000)
    return () => clearTimeout(t)
  }, [d])
  const upload = () => {
    const f = file.current && file.current.files[0]
    if (!f) { toast('先选一个插件包（atlas plugin pack 打的 .atlaspkg）'); return }
    if (f.size > PKG_MAX) { toast('插件包不能超过 8 MB'); return }
    setBusy(true)
    toBase64(f).then((b64) => authApi.post('/api/v1/publish/plugin-packages', { filename: f.name, data: b64 }))
      .then((r) => { toast('已收下 ' + r.plugin_id + ' ' + r.version + '，排队自动检查'); file.current.value = ''; load() })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const sub = '开源版的本地插件（runtime: local）：atlas plugin pack 打包后在这里上传，或在插件目录里运行 atlas plugin publish。要用开源许可证，一律经过平台代码审查，通过后签名、出现在市场里'
  if (err) return <Card title="上传插件包" sub={sub}><ErrorState error={err} onRetry={load} /></Card>
  if (!d) return <Card title="上传插件包" sub={sub}><Skeleton height={80} /></Card>
  const closed = d.can_upload && !d.can_upload.ok
  return (
    <Card title="上传插件包" sub={sub} data-plugin-upload>
      <div class="vs-3">
        <div class="small">你能用的发布者：{d.publishers.length ? d.publishers.map((p) => <Tag outline>{p}</Tag>) : <span class="muted">还没有——第一次上传时，清单里写的发布者 id 自动登记给你（小写字母、数字、连字符；被别人用了就换一个）</span>}
          <span class="muted">（清单里 id 写成「发布者/插件名」，publisher 写同一个；写法见 docs/插件开发者文档.md）</span></div>
        {closed ? <div class="notice warning small" data-upload-closed>{d.can_upload.reason}</div> : null}
        {isLocal() ? <div class="row wrap hs-2">
          <input ref={file} type="file" accept=".atlaspkg,.zip,application/zip" aria-label="选择插件包" data-upload-file disabled={!!closed} />
          <Button kind="primary" size="sm" disabled={busy || !!closed} onClick={upload} data-upload-go>{busy ? '上传中…' : '上传'}</Button>
          <span class="small muted">最大 8 MB；同一版本号内容变了要升版本号</span>
        </div> : <div class="small muted">上传只能在电脑上做。</div>}
        {!d.uploads.length ? <Empty title="还没有上传过插件包" /> : <div class="tbl-wrap"><table class="tbl" data-upload-list>
          <thead><tr><th>插件</th><th>上传</th><th>状态</th><th>说明</th><th class="acts">操作</th></tr></thead>
          <tbody>{d.uploads.map((u) => {
            const s = PST[u.status] || [u.status, '']
            const r = u.review_status ? (u.live ? ['已上线', 'success'] : REVIEW[u.review_status] || [u.review_status, '']) : null
            const rep = u.report
            return [<tr data-upload={u.id}><td><b>{u.plugin_id}</b> <span class="muted small">{u.version}</span><div class="small muted">{u.filename}</div></td>
              <td class="small tnum">{u.created_at.slice(0, 16).replace('T', ' ')}</td>
              <td><Tag tone={s[1]}>{s[0]}</Tag>{r ? <Tag tone={r[1]}>{r[0]}</Tag> : null}</td>
              <td class="small">{u.message}{u.version_id ? <span class="muted">（审核编号 #{u.version_id}）</span> : null}</td>
              <td class="acts">{rep ? <button type="button" class="act" data-upload-report={u.id} onClick={() => setOpen(open === u.id ? null : u.id)}>{open === u.id ? '收起' : '查看原因'}</button> : null}</td></tr>,
              open === u.id && rep ? <tr><td colSpan={5}><Report rep={rep} /></td></tr> : null]
          })}</tbody></table></div>}
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- 页面
export function DeveloperPage() {
  const [d, setD] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { document.title = '开发者中心 · 股海星图' }, [])
  const load = () => authApi.get('/api/v1/publish/developer').then((o) => { setD(o); setError(null) }).catch(setError).then(ready)
  const rk = useReshow()
  useEffect(() => { load() }, [rk])
  const head = <div class="page-h"><NavTitle route="developer" title="开发者中心" /><span class="muted small">发布到股海星图市场的作品、插件和收入；发布在指标中心、策略中心的列表里</span></div>
  if (error && offlineCode(error)) return <div data-page="developer">{head}<Card><Empty title="先连接股海星图市场" action={<a class="btn primary" href="#/market">去连接</a>}>
    发布作品和插件、看审核进度和收入，要把这台电脑连到你的平台账号。</Empty></Card></div>
  if (error && error.code === 'insufficient_scope') return <div data-page="developer">{head}<Card><Empty title="这台电脑没有授权发布">{error.message}</Empty></Card></div>
  if (error) return <div data-page="developer">{head}<Card><ErrorState error={error} onRetry={load} /></Card></div>
  if (!d) return <div data-page="developer">{head}<Card><Skeleton height={200} /></Card></div>
  if (!d.developer) return <div data-page="developer">{head}<Card><Empty title="还不是开发者" action={<Button onClick={load} data-dev-refresh>已经办好了，刷新</Button>}>
    在<Web path="/#/developer">平台网页的开发者中心</Web>签署开发者协议后成为开发者，马上可以公开分享（免费）；上架售卖（付费）作品还要提交入驻申请、添加管理员微信，管理员审核通过后才能上架。</Empty></Card></div>
  const cs = d.can_submit || {}
  const app = d.application
  return (
    <div data-page="developer" class="vs-3">
      {head}
      {cs.sell ? <div class="notice small dev-status" data-dev-approved><Tag tone="success">可以上架售卖</Tag>
        <span>可以公开分享（免费）和上架售卖（付费）作品、插件{app && app.status === 'approved' && app.reviewed_at ? '（' + when(app.reviewed_at).slice(0, 10) + ' 通过入驻审核）' : ''}。</span></div> : null}
      {!cs.ok && cs.reason ? <div class="notice warning small" data-dev-closed>{cs.reason}</div> : null}
      {cs.ok && !cs.sell ? <div class="notice small" data-dev-share-only>现在可以公开分享（免费）作品；{cs.sell_reason}
        {app && app.status === 'pending' ? '（入驻申请审核中）' : <span>（<Web path="/#/developer">在平台网页上提交入驻申请</Web>）</span>}</div> : null}
      <Works d={d} />
      <Income d={d} />
      <PluginPackages />
    </div>
  )
}
