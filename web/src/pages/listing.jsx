// 开源版加的（O4 第 1 批；方案 8.2）：拷自平台 pages/listing.jsx——本机的指标、选股公式、策略在「我的」列表里直接看发布状态
// （未发布、审核中、已上架第几版、被退回、已下线），点「发布」在右侧抽屉里填介绍、定价并提交审核，已发布的点「管理」提交新版本、改价、下线。
// 和平台网页版的差别：
// - 接口走本地网关转发的股海星图市场 /publish/v1（/api/v1/publish/…，设备权限 publish；发布、改动只限本机）；
// - 「发布」先在本机预检，再把定义（公式文本 / 积木 JSON）上传成平台账号里的私有公式 / 策略，作品挂在它上面；本机记住对应关系，
//   本机改过的显示「有新改动」，点「提交新版本」先上传新定义再提交；
// - 策略提交时平台没有当前版本的标准回测就先跑（返回 202 还在算）：这里每 5 秒再提交一次，算完自动接着提交；
// - 成为开发者、入驻申请、申诉、停止更新、提现在平台网页上做（链接到平台）。
import { useEffect, useRef, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { isLocal, token } from '../lib/api.js'
import { marketUrl, offlineCode } from '../lib/market.js'
import { Button, Card, Drawer, Empty, ErrorState, Field, Input, Segmented, Skeleton, Switch, Tag, confirmDialog, toast } from '../ui/index.jsx'

const KIND = { indicator: '指标', screen: '选股公式', strategy: '策略' }
const MODE = { share: '公开分享', sell: '上架售卖' }
const RISK = { tool: '工具', analysis: '分析', signal: '信号' }
const RISK_MIN = { indicator: 'tool', screen: 'analysis', strategy: 'signal' }
const ORDER = ['tool', 'analysis', 'signal']
const UNIT = { indicator: '每只股票每天', screen: '每次运行' }
const STATUS = { draft: ['还没提交', ''], reviewing: ['审核中', 'info'], approved: ['已通过', 'success'], rejected: ['被退回', 'error'],
  failed: ['自动检查没过', 'error'], withdrawn: ['已撤回', ''], offline: ['已下线', ''], delisted: ['被平台下架', 'error'], suspended: ['被举报暂停展示', 'warning'] }
const VSTATUS = { checked: ['排队审核', 'info'], approved: ['通过', 'success'], rejected: ['退回', 'error'], failed: ['自动检查没过', 'error'], withdrawn: ['撤回', ''] }
const when = (iso) => { if (!iso) return ''; const d = new Date(new Date(iso).getTime() + 8 * 3600e3); const p = (n) => ('0' + n).slice(-2); return d.getUTCFullYear() + '-' + p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) }
const err = (e) => (e && e.message) || '出错了'
const imgSrc = (id) => '/api/v1/publish/images/' + id + '?token=' + encodeURIComponent(token())
const WebLink = ({ path, children }) => (marketUrl(path) ? <a href={marketUrl(path)} target="_blank" rel="noopener">{children}</a> : <span>{children}</span>)

function readFile(file) {
  return new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = bad; r.readAsDataURL(file) })
}

// ---------------------------------------------------------------- 提交（策略先等平台标准回测）
// 第一次的结果 first（{state: 'backtesting'} 或版本记录）；还在回测就每 5 秒再提交一次。onState({state, backtest?}) 报进度
const POLL_MS = 5000
const POLL_MAX = 60                    // 最多等 5 分钟；再久就让作者稍后再点
export function waitSubmit(wid, first, onState, alive) {
  let n = 0
  const step = (r) => {
    if (!r || r.state !== 'backtesting') return Promise.resolve(r)
    onState && onState(r)
    if (++n > POLL_MAX) return Promise.reject(new Error('平台标准回测还没算完：稍后在「管理」里再点「提交审核」'))
    return new Promise((ok) => setTimeout(ok, POLL_MS)).then(() => {
      if (alive && !alive()) return null
      return authApi.post('/api/v1/publish/works/' + wid + '/submit', {}).then(step)
    })
  }
  return step(first)
}
const submitted = (v) => (v && v.status === 'checked' ? '已提交，排队等审核' : v && v.status ? '自动检查没过，看审核进度里的原因' : '已提交')

// 回测没算成（409 backtest_failed）：说明原因，问要不要重跑（又计一次回测次数）
function retryBacktest(wid, e) {
  return confirmDialog({ title: '平台标准回测没算成', ok: '重新回测', body: err(e) + '。重新跑一次平台标准回测（计入你每天的回测次数）？' })
    .then((y) => (y ? authApi.post('/api/v1/publish/works/' + wid + '/submit', { retry: true }) : null))
}

function BtNote({ bt }) {
  if (!bt) return null
  return <div class="notice small" data-publish-backtesting>平台正在用平台数据给这个策略跑标准回测（审核要看，计入你每天的回测次数，同一版本算过的不再计），通常一两分钟；
    算完自动接着提交，可以先关掉这个抽屉，稍后回来看。{bt.backtest && bt.backtest.status ? <span class="muted">（{bt.backtest.status === 'running' ? '计算中' : '排队中'}）</span> : null}</div>
}

// ---------------------------------------------------------------- 定价（同平台）
function DayTiers({ label, tiers, onChange, bounds, attr }) {
  const days = Object.keys(tiers || {}).map((d) => ({ d: d, p: tiers[d] }))
  const setDays = (rows) => { const o = {}; rows.forEach((r) => { if (r.d) o[r.d] = Number(r.p) || 0 }); onChange(o) }
  return (
    <div class="small" data-tiers={attr}>{label}：{days.map((r, i) => <span class="row hs-1 dev-day" style={{ display: 'inline-flex', marginRight: 10 }}>
      <Input type="number" value={r.d} style={{ width: 64 }} onInput={(e) => setDays(days.map((x, j) => (j === i ? { d: e.currentTarget.value, p: x.p } : x)))} /> 天
      <Input type="number" value={r.p} style={{ width: 90 }} onInput={(e) => setDays(days.map((x, j) => (j === i ? { d: x.d, p: e.currentTarget.value } : x)))} data-price-day={attr === 'per_day' ? r.d : undefined} data-intraday-day={attr === 'intraday' ? r.d : undefined} /> 积分
      <a href="javascript:void 0" onClick={() => setDays(days.filter((_, j) => j !== i))}>删</a></span>)}
      {days.length < 6 && <a href="javascript:void 0" onClick={() => setDays(days.concat([{ d: String([30, 7, 90, 1, 180, 365].find((x) => !(tiers || {})[x]) || 30), p: bounds.per_day.min }]))} data-price-add={attr === 'per_day' ? '' : undefined} data-intraday-add={attr === 'intraday' ? '' : undefined}>加一档</a>}</div>
  )
}

function PriceEditor({ kind, mode, value, onChange, bounds }) {
  const pu = value.per_use
  const sell = mode !== 'share'
  if (kind === 'strategy') return (
    <div class="vs-2" data-price-editor>
      <DayTiers label="盘中推送（按天）" attr="intraday" tiers={value.intraday} bounds={bounds} onChange={(o) => onChange({ per_use: null, per_day: {}, intraday: o })} />
      <div class="small muted">平台规定：每档 {bounds.per_day.min}～{bounds.per_day.max} 积分。策略只按盘中推送定价：订阅的人每个交易日 14:40 前收到当天 14:30 的调仓，会员也要订阅，积分全部给你；
        已经卖出的历史交易：会员免费看；当前持仓、最新调仓：只有订阅了盘中推送的能看（会员也要订阅）。不设就不提供盘中推送（只有会员能在收盘后看）。</div>
    </div>
  )
  return (
    <div class="vs-2" data-price-editor>
      {sell && UNIT[kind] && <div class="row hs-2 wrap"><Switch checked={!!pu} onChange={(v) => onChange(Object.assign({}, value, { per_use: v ? { price: bounds.per_use.min } : null }))} label="按次" />
        {pu && <span class="small">{UNIT[kind]} <Input type="number" value={pu.price} style={{ width: 90 }} onInput={(e) => onChange(Object.assign({}, value, { per_use: { price: Number(e.currentTarget.value) } }))} data-price-use /> 积分</span>}</div>}
      {sell && <DayTiers label="按天" attr="per_day" tiers={value.per_day} bounds={bounds} onChange={(o) => onChange(Object.assign({}, value, { per_day: o }))} />}
      <div class="small muted">平台规定：按次 {bounds.per_use.min}～{bounds.per_use.max} 积分；按天每档 {bounds.per_day.min}～{bounds.per_day.max} 积分。{sell ? '按次、按天都不设就是免费（会员也免费用）。' : ''}</div>
    </div>
  )
}

// ---------------------------------------------------------------- 发布（新作品）、改介绍
function WorkEditor({ work, src, kind, bounds, canSubmit, canSell, sellReason, onDone, onCancel, onBacktest }) {
  const isNew = !work.id
  const [f, setF] = useState({ name: work.name || '', summary: work.summary || '', description: work.description || '',
    risk_level: work.risk_level || RISK_MIN[kind], mode: work.mode || (canSell ? 'sell' : 'share'),
    hide_logic: !!work.hide_logic, images: work.images || [], pricing: work.pricing ? work.pricing : { per_use: null, per_day: {} } })
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setF(Object.assign({}, f, { [k]: v }))
  const upload = (e) => {
    const file = e.currentTarget.files[0]
    e.currentTarget.value = ''
    if (!file) return
    if (file.size > 800 * 1024) { toast('截图最大 800 KB'); return }
    readFile(file).then((data) => authApi.post('/api/v1/publish/images', { data: data })).then((r) => set('images', f.images.concat([r.id]))).catch((x) => toast(err(x)))
  }
  const save = () => {
    setBusy(true)
    const body = { name: f.name, summary: f.summary, description: f.description, risk_level: f.risk_level,
      mode: f.mode, hide_logic: f.mode === 'sell' && f.hide_logic, images: f.images }
    const live = work.live_version != null
    const p = isNew
      // 上传定义 → 建作品 → 提交（策略可能先跑标准回测）
      ? authApi.post('/api/v1/publish/items/' + kind + '/' + src.id, { form: Object.assign(body, { pricing: f.pricing }) }).then((r) => {
        onDone(r.work)
        return waitSubmit(r.work.id, r.submit, onBacktest).then((v) => { onBacktest(null); toast(submitted(v)); onDone(r.work) },
          (x) => { onBacktest(null); if (x.code === 'backtest_failed') return retryBacktest(r.work.id, x).then((v) => v && waitSubmit(r.work.id, v, onBacktest)); toast('已保存，提交没成功：' + err(x)) })
      })
      : authApi.send('PUT', '/api/v1/publish/works/' + work.id, body).then((r) => (live || JSON.stringify(f.pricing) === JSON.stringify(work.pricing) ? r
        : authApi.send('PUT', '/api/v1/publish/works/' + work.id + '/price', { pricing: f.pricing }))).then((r) => { toast('已保存'); onDone(r) })
    p.catch((x) => toast(x.code === 'precheck' ? '本机预检没过：' + err(x) : err(x))).then(() => setBusy(false))
  }
  const minRisk = ORDER.indexOf(RISK_MIN[kind])
  return (
    <Card title={isNew ? '发布' + KIND[kind] + '「' + (src.name || '') + '」' : '编辑「' + work.name + '」'} data-work-editor extra={<Button size="sm" kind="ghost" onClick={onCancel}>{isNew ? '取消' : '返回'}</Button>}>
      <div class="vs-3">
        <div class="row hs-3 wrap">
          <Field label="名称（20 字以内）"><Input value={f.name} maxLength={20} onInput={(e) => set('name', e.currentTarget.value)} data-work-name /></Field>
          <Field label="一句话简介"><Input value={f.summary} maxLength={60} style={{ width: 360 }} onInput={(e) => set('summary', e.currentTarget.value)} data-work-summary /></Field>
        </div>
        <Field label="介绍（功能、用法、适用场景；不能写保本、稳赚、联系方式）">
          <textarea class="input" rows={6} maxLength={3000} value={f.description} onInput={(e) => set('description', e.currentTarget.value)} style={{ width: '100%' }} data-work-desc /></Field>
        <div class="row hs-3 wrap">
          <Field label="风险标签"><Segmented value={f.risk_level} onChange={(v) => set('risk_level', v)} options={ORDER.filter((k, i) => i >= minRisk).map((k) => ({ value: k, label: RISK[k] }))} /></Field>
          <Field label="方式"><Segmented value={f.mode} onChange={(v) => setF(Object.assign({}, f, { mode: v, hide_logic: false, pricing: { per_use: null, per_day: {} } }))}
            options={[{ value: 'sell', label: MODE.sell }, { value: 'share', label: MODE.share }]} /></Field>
          {f.mode === 'sell' && <Field label="逻辑"><Switch checked={f.hide_logic} onChange={(v) => set('hide_logic', v)} label="隐藏公式 / 策略定义（买的人只能用、看不到）" /></Field>}
        </div>
        <div class="small muted">{f.mode === 'share' ? '公开分享：免费，别人能看到完整定义、下载到自己电脑上改。' : kind === 'strategy' ? '上架售卖：策略有一本所有人共用的模拟账，上线就列出回测起点以来的交易记录。会员可以看交易记录和收盘后的调仓，非会员订阅盘中推送后可以看；要 14:40 前收到当天调仓，会员也要订阅。' : '上架售卖：公式不出平台，买的人添加后在平台上算。'}</div>
        {f.mode === 'sell' && !canSell && <div class="notice warning small" data-sell-locked>{sellReason || '上架售卖要先通过入驻审核'}（<WebLink path="/#/developer">在平台网页的开发者中心提交入驻申请</WebLink>）</div>}
        {(f.mode === 'sell' || kind === 'strategy') && (work.live_version == null ? <Field label="定价"><PriceEditor kind={kind} mode={f.mode} value={f.pricing} bounds={bounds} onChange={(v) => set('pricing', v)} /></Field>
          : <div class="small muted">已经对外了：改价在「管理」里（7 天一次，涨价公示 3 天）。</div>)}
        <Field label={'截图（最多 4 张，PNG / JPEG / WebP，每张 800 KB 以内；收益只能用平台回测，不能放自制收益截图）'}>
          <div class="row hs-2 wrap">{f.images.map((id) => <span class="dev-shot"><img src={imgSrc(id)} alt="" /><a href="javascript:void 0" onClick={() => set('images', f.images.filter((x) => x !== id))}>去掉</a></span>)}
            {f.images.length < 4 && <input type="file" accept="image/png,image/jpeg,image/webp" onChange={upload} data-work-image />}</div></Field>
        <div class="row hs-2">
          <Button kind="primary" disabled={busy || !f.name.trim() || !canSubmit || (f.mode === 'sell' && !canSell)} onClick={save} data-work-save>{isNew ? '上传并提交审核' : '保存'}</Button>
          <span class="small muted">{isNew ? '先在本机预检，再把' + KIND[kind] + '当前的定义（不含本机数据和本机回测）上传到你的平台账号、冻结成第 1 版：平台先自动检查'
            + (kind === 'strategy' ? '、用平台数据跑标准回测' : '') + '，再人工审核（目标 2 个工作日内）。' : '保存不会提交；改完点「提交新版本」才上传本机的新定义、开始检查。'}</span>
        </div>
      </div>
    </Card>
  )
}

// 作品详情：状态、版本和审核进度、提交（本机改过的先上传新定义）、改价、下线
function WorkDetail({ w, src, kind, bounds, bt, onEdit, onChanged, onBack, onBacktest }) {
  const [busy, setBusy] = useState(false)
  const [price, setPrice] = useState(null)
  const st = STATUS[w.status] || [w.status, '']
  const act = (p, ok) => { setBusy(true); return p.then((r) => { if (ok) toast(typeof ok === 'function' ? ok(r) : ok); onChanged() }).catch((x) => toast(err(x))).then(() => setBusy(false)) }
  const changed = !w.local || w.local.changed
  const submit = () => {
    setBusy(true)
    const first = changed ? authApi.post('/api/v1/publish/items/' + kind + '/' + src.id, { form: {} }).then((r) => r.submit)
      : authApi.post('/api/v1/publish/works/' + w.id + '/submit', {})
    first.then((r) => waitSubmit(w.id, r, onBacktest))
      .catch((x) => (x.code === 'backtest_failed' ? retryBacktest(w.id, x).then((v) => v && waitSubmit(w.id, v, onBacktest)) : Promise.reject(x)))
      .then((v) => { onBacktest(null); if (v) toast(submitted(v)); onChanged() })
      .catch((x) => { onBacktest(null); toast(x.code === 'precheck' ? '本机预检没过：' + err(x) : err(x)) }).then(() => setBusy(false))
  }
  const live = w.live_version != null
  return (
    <div class="vs-3" data-work-detail={w.id}>
      <Card title={w.name} extra={<Tag tone={st[1]}>{st[0]}</Tag>}>
        <div class="vs-2">
          <div class="small">{KIND[w.kind]} · {MODE[w.mode]}{w.hide_logic ? '（隐藏逻辑）' : ''} · 风险标签 {RISK[w.risk_level]} · 价格 <b data-work-price>{w.price_text}</b>
            {live ? ' · 在线第 ' + w.live_version + ' 版' : ''}</div>
          {(w.delisted || w.suspended) && <div class="notice warning small" data-work-flag>{w.delisted ? '被平台下架' : '被举报，暂停展示等复审'}{w.flag_reason ? '：' + w.flag_reason : ''}。
            已经添加、购买的{w.delisted ? '按剩余天数退了积分' : '照常用'}。有异议可以<WebLink path="/#/developer">在平台网页上申诉</WebLink>一次（由另一名审核员处理）。</div>}
          {w.rating && <div class="small">评价：{w.rating[0]} 星（{w.rating[1]} 条）</div>}
          {w.price_next && <div class="notice warning small" data-price-next>涨价公示中：{when(w.price_next_at)} 起改为 {w.price_next_text}（之前买的不受影响）</div>}
          <div class="small muted">{w.summary}</div>
          {isLocal() ? <div class="row hs-2 wrap">
            <Button kind="primary" disabled={busy || !!bt || w.status === 'reviewing'} onClick={submit} data-work-submit>{bt ? '平台回测中…' : w.status === 'reviewing' ? '审核中' : live || w.versions.length ? '提交新版本' : '提交审核'}</Button>
            <Button disabled={busy} onClick={onEdit} data-work-edit>改介绍</Button>
            {w.status === 'reviewing' && <Button kind="ghost" disabled={busy} onClick={() => act(authApi.post('/api/v1/publish/works/' + w.id + '/cancel', {}), '已撤回')}>撤回审核</Button>}
            {live && (w.mode === 'sell' || w.kind === 'strategy') && <Button kind="ghost" disabled={busy} onClick={() => setPrice(price ? null : w.pricing)} data-work-reprice>改价</Button>}
            {live && <Button kind="ghost" disabled={busy} onClick={() => act(authApi.post('/api/v1/publish/works/' + w.id + '/offline', { offline: !w.offline }), w.offline ? '已恢复' : '已下线（买过的继续用到期）')}>{w.offline ? '恢复上线' : '下线'}</Button>}
            {(!live || w.offline) && <Button kind="ghost" disabled={busy} data-work-delete onClick={() => confirmDialog({ title: '删除作品', body: '删除平台上的作品「' + w.name + '」？删除后将无法恢复；本机的' + KIND[w.kind] + '不受影响。', ok: '删除', danger: true })
              .then((y) => { if (!y) return; setBusy(true); authApi.del('/api/v1/publish/works/' + w.id).then(() => { toast('已删除'); onChanged(); onBack() }).catch((x) => toast(err(x))).then(() => setBusy(false)) })}>删除</Button>}
          </div> : <div class="small muted">发布、改动只能在电脑上做。</div>}
          {live ? <div class="small muted">停止更新、对退回申诉在<WebLink path="/#/developer">平台网页的开发者中心</WebLink>里做。</div> : null}
          {price && <div class="vs-2 dev-price">
            <PriceEditor kind={w.kind} mode={w.mode} value={price} bounds={bounds} onChange={setPrice} />
            <div class="row hs-2"><Button size="sm" kind="primary" disabled={busy} onClick={() => act(authApi.send('PUT', '/api/v1/publish/works/' + w.id + '/price', { pricing: price }),
              (r) => (r.effective === 'now' ? '新价格已生效' : '涨价已公示，3 天后生效')).then(() => setPrice(null))} data-price-save>保存价格</Button>
              <span class="small muted">7 天内只能改一次{w.next_price_change ? '（下次可改：' + when(w.next_price_change) + '）' : ''}；降价马上生效，涨价公示 3 天后生效；只影响之后的购买。</span></div>
          </div>}
        </div>
      </Card>
      <Card title="版本与审核进度" flush>
        {!w.versions.length ? <Empty title="还没提交过">提交时冻结当时的{KIND[w.kind]}，先自动检查，再人工审核。</Empty>
          : <div class="tbl-wrap"><table class="tbl" data-work-versions><thead><tr><th>版本</th><th>提交时间</th><th>状态</th><th>说明</th></tr></thead>
            <tbody>{w.versions.map((v) => { const s = VSTATUS[v.status] || [v.status, '']
              return <tr data-work-version={v.version}><td class="tnum">第 {v.version} 版<div class="small muted">平台上{KIND[w.kind]}第 {v.source_version} 版</div></td>
                <td class="tnum small">{when(v.submitted_at)}</td><td><Tag tone={s[1]}>{s[0]}</Tag></td>
                <td class="small">{v.errors.map((x) => <div class="err-text">{x}</div>)}{v.warnings.map((x) => <div class="muted">注意：{x}</div>)}
                  {v.note && <div>审核意见：{v.note}</div>}
                  {v.status === 'checked' && !v.errors.length && <div class="muted">自动检查已通过，等审核员审核（目标 2 个工作日内）</div>}</td></tr> })}</tbody></table></div>}
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------- 「我的」列表里的发布状态和抽屉
// 开发者中心的数据（作品和各版本、定价上下限、能不能提交；作品带 local：对应本机哪个、本机改过没有）；
// 没连市场时 { offline }，只用本机记的发布状态（/api/v1/publish/local）
export function useMyWorks() {
  const [d, setD] = useState(null)
  const load = () => Promise.all([
    authApi.get('/api/v1/publish/developer').catch((e) => (offlineCode(e) ? { offline: true, error: e }
      : e.code === 'insufficient_scope' ? { scope: true, error: e } : { failed: true, error: e })),
    authApi.get('/api/v1/publish/local').catch(() => ({})),
  ]).then(([dev, local]) => setD(Object.assign({ works: [] }, dev, { localState: local })))
  const rk = useReshow()
  useEffect(() => { load() }, [rk])
  return [d, load]
}

const worksOf = (d, kind, id) => ((d && d.works) || []).filter((w) => w.local && w.local.kind === kind && w.local.id === id)
  .sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0))
const newer = (w) => !!(w && w.local && w.local.changed && w.versions && w.versions.length)

// 表格里的「发布」一列
export function ListingCell({ d, kind, src, onOpen }) {
  if (!d) return <span class="muted small">…</span>
  if (src.origin) return <span class="muted small" title="从市场下载的作品不能再发布">--</span>
  const w = worksOf(d, kind, src.id)[0]
  const ls = (d.localState || {})[kind + ':' + src.id]
  if (!w && (d.offline || d.scope || d.failed) && ls) return <span class="list-cell" data-listing="local"><Tag outline>已发布</Tag>{ls.changed ? <Tag tone="warning">有新改动</Tag> : null}
    <Button size="sm" onClick={() => onOpen(src)} data-listing-open={src.name}>管理</Button></span>
  if (!w) return <span class="list-cell" data-listing="none"><span class="muted small">未发布</span>
    {isLocal() ? <Button size="sm" kind="primary" onClick={() => onOpen(src)} data-listing-open={src.name}>发布</Button> : null}</span>
  const st = w.status === 'approved' ? ['已上架 · 第 ' + w.live_version + ' 版', 'success'] : (STATUS[w.status] || [w.status, ''])
  return (
    <span class="list-cell" data-listing={w.status}>
      <Tag tone={st[1]}>{st[0]}</Tag>{w.mode === 'share' ? <Tag outline>公开分享</Tag> : null}
      {newer(w) && w.status !== 'reviewing' ? <Tag tone="warning">有新改动</Tag> : null}
      <Button size="sm" onClick={() => onOpen(src)} data-listing-open={src.name}>管理</Button>
    </span>
  )
}

// 右侧抽屉：没发布的填介绍、定价，「上传并提交审核」；已有作品的看审核进度、提交新版本、改价、下线
export function ListingDrawer({ d, kind, src, onClose, onChanged }) {
  const [edit, setEdit] = useState(false)
  const [bt, setBt] = useState(null)
  const alive = useRef(true)
  useEffect(() => () => { alive.current = false }, [])
  const onBacktest = (x) => { if (alive.current) setBt(x) }
  const w = worksOf(d, kind, src.id)[0]
  const bounds = (d && d.bounds) || { per_use: { min: 1, max: 1000 }, per_day: { min: 1, max: 100000 } }
  const cs = (d && d.can_submit) || {}
  let body
  if (!d) body = <Skeleton height={200} />
  else if (d.offline) body = <Empty title="先连接股海星图市场" action={<a class="btn primary" href="#/market" onClick={onClose}>去连接</a>}>
    发布要把这台电脑连到你的平台账号（{err(d.error)}）。</Empty>
  else if (d.scope) body = <Empty title="这台电脑没有授权发布">{err(d.error)}</Empty>
  else if (d.failed) body = <ErrorState error={d.error || new Error('读不到发布信息')} onRetry={onChanged} />
  else if (!d.developer) body = <Empty title="先成为开发者" action={<Button onClick={onChanged} data-dev-refresh>已经办好了，刷新</Button>}>
    在<WebLink path="/#/developer">平台网页的开发者中心</WebLink>签署开发者协议、成为开发者，马上可以公开分享（免费）；上架售卖（付费）还要提交入驻申请，管理员审核通过后才能上架。</Empty>
  else if (!w || edit) body = <WorkEditor work={w || { name: String(src.name || '').slice(0, 20) }} src={src} kind={kind} bounds={bounds}
    canSubmit={cs.ok} canSell={cs.sell} sellReason={cs.sell_reason} onBacktest={onBacktest}
    onCancel={() => (w ? setEdit(false) : onClose())} onDone={() => { setEdit(false); onChanged() }} />
  else body = <WorkDetail w={w} src={src} kind={kind} bounds={bounds} bt={bt} onEdit={() => setEdit(true)} onChanged={onChanged} onBack={onClose} onBacktest={onBacktest} />
  return (
    <Drawer open wide title={(w ? '管理发布 · ' : '发布到市场 · ') + src.name} onClose={onClose}>
      <div class="vs-3" data-listing-drawer={src.name}>
        {d && d.developer && !cs.ok && cs.reason ? <div class="notice warning small">{cs.reason}</div> : null}
        <BtNote bt={bt} />
        {w && !edit && newer(w) && w.status !== 'reviewing' ? <div class="notice small" data-listing-newer>本机的{KIND[kind]}改过了（现在第 {src.version} 版）：
          点「提交新版本」把改动上传到平台、交给审核{kind === 'strategy' ? '（策略要先给新版本跑一次平台标准回测）' : ''}。</div> : null}
        {body}
      </div>
    </Drawer>
  )
}
