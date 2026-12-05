// 本地版独有的页面（方案 5.3、6）：首次启动向导、局域网配对、配对确认弹窗、本机设置（含 O2 第 3 批的消息推送渠道、数据源插件，O3 第 1 批的连接市场）。
// 只限本机的操作（改通达信目录、建库、局域网开关、配对确认、二维码、设备管理）只在本机打开时显示，网关也会拦。
import { useEffect, useRef, useState } from 'preact/hooks'
import qrcode from 'qrcode-generator'
import { Button, Callout, Card, Empty, ErrorState, Field, Input, Logo, Modal, Progress, Select, Skeleton, Steps, Switch, Tag, confirmDialog, toast } from '../ui/index.jsx'
import { authApi } from '../lib/auth.js'
import { isLocal, setDeviceToken } from '../lib/api.js'
import { NavTitle } from '../lib/nav-title.jsx'
import { MarketConnect, MarketGains } from './market-connect.jsx'

const ready = () => document.documentElement.setAttribute('data-ready', '1')
const fmtDay = (v) => { const s = String(v || ''); return s.length === 8 ? s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6) : '--' }
const Yes = ({ ok, children }) => <Tag tone={ok ? 'success' : 'warning'}>{(ok ? '✓ ' : '✗ ') + children}</Tag>

// 通达信目录检查结果
function TdxCheck({ chk }) {
  if (!chk) return null
  return (
    <div class="vs-2" data-tdx-check>
      <div class="row wrap hs-2">
        <Yes ok={chk.vipdoc}>日线</Yes><Yes ok={chk.gbbq}>除权数据</Yes><Yes ok={chk.names}>证券名称</Yes><Yes ok={chk.minute5}>5 分钟线</Yes>
      </div>
      {chk.vipdoc ? <div class="small muted">日线下载到 {fmtDay(chk.last_day)}{chk.gbbq ? '' : '；没有除权数据时只能看不复权的 K 线'}{chk.minute5 ? '' : '；没有 5 分钟线就看不了 5、30 分钟 K 线'}</div>
        : <div class="small">这个目录里没有通达信日线（vipdoc\sh\lday）。请填通达信的安装目录，并在通达信里做一次「盘后数据下载」。</div>}
    </div>
  )
}

// 选目录（本机网关列目录，浏览器拿不到本机文件夹的路径）：一层层点进去，通达信目录标出来
function FolderPicker({ open, start, onPick, onClose }) {
  const [cur, setCur] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const go = (path, fallback) => {
    setBusy(true)
    return authApi.get('/api/v1/setup/dirs?path=' + encodeURIComponent(path || '')).then((d) => { setCur(d); setErr(null) })
      .catch((e) => { if (fallback) go(''); else setErr(e) }).then(() => setBusy(false))
  }
  useEffect(() => { if (open) { setCur(null); go(start || '', true) } }, [open])
  const pick = (path) => { onPick(path); onClose() }
  const here = cur && cur.path
  return (
    <Modal open={open} wide title="选择通达信安装目录" onClose={onClose} footer={[
      <Button onClick={onClose}>取消</Button>,
      <Button kind="primary" disabled={!here} onClick={() => pick(cur.path)} data-folder-ok>选这个目录</Button>,
    ]}>
      <div class="vs-2" data-folder-picker>
        <div class="row hs-2">
          <Button size="sm" disabled={!cur || cur.parent == null || busy} onClick={() => go(cur.parent)} data-folder-up>上一级</Button>
          <Button size="sm" disabled={busy || (cur && cur.path === '')} onClick={() => go('')}>此电脑</Button>
          <div class="grow folder-path" data-folder-path>{here ? cur.path : '此电脑'}</div>
        </div>
        {err ? <div class="small" style={{ color: 'var(--error)' }}>{err.message}</div> : null}
        {cur && cur.tdx ? <div class="small" style={{ color: 'var(--success)' }}>这就是通达信目录（里面有 vipdoc），点「选这个目录」。</div>
          : <div class="small muted">找到通达信的安装文件夹（里面有 vipdoc、T0002，标了「通达信」），点进去或者直接点「选这个」。</div>}
        {!cur ? <Skeleton height={200} /> : (
          <div class="folder-list" data-folder-list>
            {cur.dirs.length ? cur.dirs.map((d) => (
              <div class={'folder-row' + (d.tdx ? ' is-tdx' : '')} key={d.path} onClick={() => !busy && go(d.path)} title={d.path} data-folder={d.name}>
                <span class="name">{d.name}</span>
                {d.tdx ? [<Tag tone="success">通达信</Tag>,
                  <Button size="sm" kind="primary" onClick={(e) => { e.stopPropagation(); pick(d.path) }} data-folder-pick>选这个</Button>] : null}
              </div>
            )) : <div class="small muted" style={{ padding: 'var(--sp-3)' }}>这里没有子文件夹</div>}
          </div>
        )}
        {cur && cur.more ? <div class="small muted">文件夹太多，只列了前 1000 个。</div> : null}
      </div>
    </Modal>
  )
}

const HOW = { guess: '常见位置', registry: '安装记录', scan: '硬盘里找到' }

// 通达信目录输入框 + 「选择目录」「自动查找」（开源版自己的）；onPicked(path) 选好后由页面去检查
function TdxRootField({ value, onInput, onPicked, autoFind, children }) {
  const [open, setOpen] = useState(false)
  const [found, setFound] = useState(null)
  const [finding, setFinding] = useState(false)
  const val = useRef(value)
  val.current = value
  const find = (auto) => {
    setFinding(true)
    return authApi.get('/api/v1/setup/tdx/find').then((r) => {
      setFound(r)
      if (auto && r.found.length && !val.current.trim()) onPicked(r.found[0].root)     // 自动查找时没填就用日线最新的那个
    }).catch((e) => toast(e.message)).then(() => setFinding(false))
  }
  useEffect(() => { if (autoFind) find(true) }, [])
  return (
    <div class="vs-2">
      <div class="row hs-2">
        <div class="grow"><Input style={{ width: '100%' }} value={value} placeholder="D:\new_tdx" onInput={(e) => onInput(e.currentTarget.value)} data-tdx-root /></div>
        <Button onClick={() => setOpen(true)} data-tdx-browse>选择目录…</Button>
        <Button onClick={() => find(false)} disabled={finding} data-tdx-find>{finding ? '正在查找…' : '自动查找'}</Button>
        {children}
      </div>
      {finding ? <div class="small muted" data-tdx-finding>正在查找这台电脑上的通达信（常见位置、安装记录，再把各个硬盘往下找几层，最多约 20 秒）…</div> : null}
      {!finding && found ? (found.found.length ? (
        <div class="tdx-found" data-tdx-found>
          {found.found.map((f) => (
            <div class={'folder-row' + (f.ok ? ' is-tdx' : '')} key={f.root}>
              <span class="name folder-path" title={f.root}>{f.root}</span>
              <span class="small muted">{f.ok ? '日线到 ' + fmtDay(f.last_day) : '没有日线（要在通达信里做盘后数据下载）'} · {HOW[f.how] || f.how}</span>
              {f.root === value ? <Tag tone="success">正在用</Tag>
                : <Button size="sm" kind="primary" disabled={!f.ok} onClick={() => onPicked(f.root)} data-tdx-use>用这个</Button>}
            </div>
          ))}
        </div>
      ) : <div class="small" data-tdx-found-none>没找到通达信{found.complete ? '' : '（没找完，硬盘里文件夹太多）'}。请点「选择目录…」自己找到通达信的安装文件夹；还没装的话先装通达信并做一次「盘后数据下载」。</div>) : null}
      <FolderPicker open={open} start={value.trim()} onPick={onPicked} onClose={() => setOpen(false)} />
    </div>
  )
}

// 建库进度：轮询 /api/v1/data/build，完成或失败时回调
function useBuild(onFinish) {
  const [job, setJob] = useState(null)
  const timer = useRef(0)
  const poll = () => authApi.get('/api/v1/data/build').then((j) => {
    setJob(j)
    if (j.state === 'running') timer.current = setTimeout(poll, 1000)
    else if (onFinish) onFinish(j)
  }).catch((e) => setJob({ state: 'failed', error: e.message }))
  useEffect(() => () => clearTimeout(timer.current), [])
  const start = () => authApi.post('/api/v1/data/build').then((j) => { setJob(j); timer.current = setTimeout(poll, 800) })
    .catch((e) => { if (e.code === 'busy') poll(); else toast(e.message) })
  return [job, start, poll]
}

function BuildState({ job }) {
  if (!job || job.state === 'idle') return null
  if (job.state === 'running') return <div class="vs-2" data-build="running"><div class="small">{job.trigger === 'auto' ? '正在自动更新 K 线' : '正在建库'}：{job.step || '准备'}…（全市场约 1 分钟，后台低优先级，期间可以照常用电脑）</div><Progress value={60} /></div>
  if (job.state === 'failed') return <Callout tone="warn" title="建库失败" data-build="failed">{job.error}</Callout>
  return <div class="small" data-build="done">建库完成{job.finished ? '（' + job.finished.replace('T', ' ') + '）' : ''}{job.securities ? '，证券 ' + job.securities + ' 只' : ''}</div>
}

// ---------------------------------------------------------------- 首次启动向导
// 2026-12-05 产品负责人定：设置好通达信目录（开始建库）后就提示连接股海星图市场，可以跳过，突出连上以后能用其他开发者的插件、策略、指标
function MarketStep({ job, onBack, onFinish }) {
  const [st, setSt] = useState(null)
  const connected = st && st.state === 'connected'
  const building = job && job.state === 'running'
  return (
    <div class="vs-3" data-setup-market>
      <BuildState job={job} />
      <div class="row hs-2"><b>连接股海星图市场</b><Tag>可以跳过</Tag></div>
      <div class="small">连上以后就能用<b>其他开发者</b>做的插件、指标和策略，也能把自己的作品发布出去：</div>
      <MarketGains />
      <MarketConnect compact onState={setSt} />
      <div class="row hs-2">
        {connected ? <Button kind="primary" onClick={onFinish} data-setup-finish>进入股海星图</Button>
          : <Button onClick={onFinish} data-setup-skip-market>跳过，先用起来</Button>}
        {building ? <span class="small muted">K 线库在后台继续建，不用等</span> : null}
        <span class="grow" /><a href="javascript:void 0" class="small" onClick={onBack}>回到上一步</a>
      </div>
      <div class="small muted">不连也能用这台电脑上的全部功能；以后可以在「本机设置 → 连接市场」，或者策略中心、指标中心、插件中心的「市场」页签里连。</div>
    </div>
  )
}

export const SKIP_SETUP = 'atlas-os-skip-setup'
export function SetupWizard({ sys, onDone }) {
  const local = isLocal()
  const ds = sys.data_source && sys.data_source.source !== 'tdx' ? sys.data_source : null   // 开源版加的：插件数据源（O2 第 3 批）
  const skip = () => { sessionStorage.setItem(SKIP_SETUP, '1'); onDone() }
  const [root, setRoot] = useState(sys.tdx_root || '')
  const [chk, setChk] = useState(null)
  const [err, setErr] = useState(null)
  const [saved, setSaved] = useState(!!sys.tdx_root)
  const [job, start] = useBuild()
  const [mk, setMk] = useState(false)                     // 第 2 步：连接市场（开始建库后就到这一步，建库在后台继续）
  const build = () => { start(); setMk(true) }
  const finish = skip                                      // 跳过或连好了都直接进主页（建库没完在后台接着建）
  useEffect(() => {
    ready()
    if (!local) return
    authApi.get('/api/v1/setup/tdx').then((c) => { if (c.root) { setChk(c); setRoot((r) => r || c.root) } }).catch(setErr)
  }, [])
  const check = (r) => authApi.get('/api/v1/setup/tdx?root=' + encodeURIComponent((r == null ? root : r).trim())).then((c) => { setChk(c); setErr(null); setSaved(false) }).catch(setErr)
  const picked = (r) => { setRoot(r); check(r) }
  const save = () => authApi.post('/api/v1/setup/tdx', { root: root.trim() }).then((o) => { setChk(o.check); setSaved(true); setErr(null); build() }).catch(setErr)
  return (
    <div class="login-wrap" data-page="setup">
      <div class="card login-card" style={{ width: 560 }}>
        <div class="login-brand"><Logo size={40} /><h2>股海星图开源版</h2><div class="small muted">第一次使用：读你电脑上通达信的盘后数据，建本地 K 线库</div></div>
        {!local ? <Empty title="请在电脑上完成首次设置">这台电脑上的股海星图还没建 K 线库。请到电脑上打开 http://127.0.0.1:{sys.port}/ 完成设置，再回来刷新。</Empty> : mk ? (
          <div class="vs-3" style={{ marginTop: 20 }}>
            <Steps items={[ds ? '数据源建库' : '通达信目录', '连接市场', '开始使用']} current={1} />
            <MarketStep job={job} onBack={() => setMk(false)} onFinish={finish} />
          </div>
        ) : ds ? (
          <div class="vs-3" style={{ marginTop: 20 }} data-setup-plugin>
            <div class="small">数据来源：<b>{ds.title}</b>{ds.loaded ? '' : '（插件没有加载，先到「插件中心 → 我的」里看原因）'}</div>
            <div><Button kind="primary" onClick={build} disabled={!ds.loaded || (job && job.state === 'running')} data-build-start>从数据源建库</Button></div>
            <BuildState job={job} />
            <div class="small muted">数据源插件给的是不复权的价格，K 线按不复权显示。账号、令牌在「本机设置 · 数据源插件」里填。　<a href="javascript:void 0" onClick={skip}>先进去设置</a></div>
          </div>
        ) : (
          <div class="vs-3" style={{ marginTop: 20 }}>
            <Steps items={['通达信目录', '连接市场', '开始使用']} current={0} />
            <Field label="通达信安装目录" hint="里面有 vipdoc 文件夹的那个目录，例如 D:\new_tdx：点「选择目录…」找到它，或者点「自动查找」">
              <TdxRootField value={root} onInput={setRoot} onPicked={picked} autoFind={!sys.tdx_root}>
                <Button onClick={() => check()} disabled={!root.trim()}>检查</Button>
              </TdxRootField>
            </Field>
            <TdxCheck chk={chk} />
            {err && <ErrorState error={err} />}
            {!saved ? <div><Button kind="primary" onClick={save} disabled={!chk || !chk.ok} data-tdx-save>用这个目录，开始建库</Button></div> : (
              <div class="vs-2">
                <div class="small">通达信目录：{root}　<a href="javascript:void 0" onClick={() => setSaved(false)}>改</a></div>
                <div class="row hs-2"><Button kind="primary" onClick={build} disabled={job && job.state === 'running'} data-build-start>开始建库</Button>
                  {job && job.state !== 'idle' ? <Button onClick={() => setMk(true)}>下一步：连接市场</Button> : null}</div>
                <BuildState job={job} />
              </div>
            )}
            <div class="small muted">数据只在这台电脑上：K 线库从通达信目录读，持仓、观察池存在本机。以后每天收盘后在通达信里做「盘后数据下载」，股海星图会自动更新 K 线（可在「本机设置」里关掉）。</div>
            <div class="small muted" data-setup-skip>没有通达信？<a href="javascript:void 0" onClick={skip}>先进去装数据源插件</a>，装好后在「本机设置 · K 线数据」里选它建库。</div>
          </div>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 局域网设备：配对
const guessName = () => {
  const ua = navigator.userAgent
  return /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? (/Mobile/.test(ua) ? 'Android 手机' : 'Android 平板')
    : /Macintosh/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows 电脑' : '局域网设备'
}

export function PairScreen() {
  const ticket = new URLSearchParams(location.search).get('ticket') || ''
  const [name, setName] = useState(guessName())
  const [req, setReq] = useState(null)        // { request, code }
  const [state, setState] = useState(ticket ? 'ticket' : 'idle')     // idle / ticket / waiting / denied / expired
  const [err, setErr] = useState(null)
  const timer = useRef(0)
  const finish = (tok) => { setDeviceToken(tok); location.replace(location.pathname + location.hash) }
  useEffect(() => {
    ready()
    if (ticket) authApi.post('/api/v1/pair/ticket', { ticket: ticket, name: guessName() }).then((o) => finish(o.token)).catch((e) => { setErr(e); setState('idle') })
    return () => clearTimeout(timer.current)
  }, [])
  const poll = (rid) => authApi.get('/api/v1/pair/status/' + rid).then((o) => {
    if (o.status === 'approved') finish(o.token)
    else if (o.status === 'pending') timer.current = setTimeout(() => poll(rid), 2000)
    else setState(o.status)
  }).catch(() => { timer.current = setTimeout(() => poll(rid), 4000) })
  const ask = () => authApi.post('/api/v1/pair/request', { name: name }).then((o) => { setReq(o); setState('waiting'); setErr(null); poll(o.request) }).catch(setErr)
  return (
    <div class="login-wrap" data-page="pair">
      <div class="card login-card">
        <div class="login-brand"><Logo size={40} /><h2>连接到电脑上的股海星图</h2><div class="small muted">这台设备还没有配对。配对后才能看持仓、K 线这些数据。</div></div>
        <div class="vs-3" style={{ marginTop: 20 }}>
          {state === 'ticket' ? <Skeleton height={60} /> : state === 'waiting' && req ? (
            <div class="vs-2" style={{ textAlign: 'center' }} data-pair-code={req.code}>
              <div class="small muted">配对码</div>
              <div class="tnum" style={{ fontSize: 40, fontWeight: 700, letterSpacing: 6 }}>{req.code}</div>
              <div class="small">请到电脑上的股海星图里核对这 6 位数字，然后点「允许」。5 分钟内有效。</div>
            </div>
          ) : [
            state === 'denied' ? <Callout tone="warn" title="电脑上拒绝了这次配对" /> : state === 'expired' ? <Callout tone="warn" title="配对申请过期了，请重新申请" /> : null,
            <Field label="这台设备的名字" hint="电脑上会显示这个名字，方便你认出来"><Input value={name} maxLength={30} onInput={(e) => setName(e.currentTarget.value)} /></Field>,
            <Button kind="primary" block onClick={ask} data-pair-request>申请配对</Button>,
            <div class="small muted">也可以在电脑上打开「本机设置 → 扫码配对」，用这台设备扫二维码。</div>,
          ]}
          {err && <ErrorState error={err} />}
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 本机：有设备申请配对时弹窗确认
export function PairApprover() {
  const [items, setItems] = useState([])
  useEffect(() => {
    let alive = true, t = 0
    const tick = () => {
      if (document.visibilityState === 'hidden') { t = setTimeout(tick, 3000); return }
      authApi.get('/api/v1/pair/pending').then((o) => { if (alive) setItems(o.items) }).catch(() => {})
        .then(() => { if (alive) t = setTimeout(tick, 3000) })
    }
    tick()
    return () => { alive = false; clearTimeout(t) }
  }, [])
  const decide = (it, ok) => authApi.post('/api/v1/pair/decide', { id: it.id, approve: ok })
    .then(() => { setItems(items.filter((x) => x.id !== it.id)); toast(ok ? '已允许「' + it.name + '」连接' : '已拒绝') }).catch((e) => toast(e.message))
  const it = items[0]
  if (!it) return null
  return (
    <Modal open title="有设备请求连接" onClose={() => decide(it, false)} footer={[
      <Button onClick={() => decide(it, false)} data-pair-deny>拒绝</Button>,
      <Button kind="primary" onClick={() => decide(it, true)} data-pair-allow>允许</Button>]}>
      <div class="vs-2" data-pair-pending={it.id}>
        <div><b>{it.name}</b>　<span class="muted small">{it.ip}</span></div>
        <div class="small muted ellipsis" title={it.ua}>{it.ua}</div>
        <div class="small">核对设备屏幕上的配对码和这里一样再允许：</div>
        <div class="tnum" style={{ fontSize: 32, fontWeight: 700, letterSpacing: 6, textAlign: 'center' }}>{it.code}</div>
        <div class="small muted">允许后，这台设备能看和改你的持仓、观察池等全部数据。不认识的设备请拒绝。{items.length > 1 ? '（还有 ' + (items.length - 1) + ' 个申请）' : ''}</div>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------- 本机设置
function QrTicket() {
  const [t, setT] = useState(null)
  const [left, setLeft] = useState(0)
  useEffect(() => {
    if (!t) return undefined
    const end = Date.now() + t.expires_in * 1000
    const tick = () => { const s = Math.max(0, Math.round((end - Date.now()) / 1000)); setLeft(s); if (!s) setT(null) }
    tick()
    const iv = setInterval(tick, 1000)
    return () => clearInterval(iv)
  }, [t])
  const make = () => authApi.post('/api/v1/pair/new-ticket').then(setT).catch((e) => toast(e.message))
  if (!t) return <Button onClick={make} data-qr-make>扫码配对</Button>
  if (!t.urls || !t.urls.length) return <Callout tone="warn" title="没找到这台电脑的局域网地址">请确认电脑连着 WiFi 或网线，再试一次。</Callout>
  const url = t.urls[0] + '/?ticket=' + encodeURIComponent(t.ticket)
  const qr = qrcode(0, 'M')
  qr.addData(url)
  qr.make()
  return (
    <div class="row hs-3" data-qr>
      <img src={qr.createDataURL(5, 2)} alt="配对二维码" width={qr.getModuleCount() * 5 + 20} style={{ imageRendering: 'pixelated', background: '#fff' }} />
      <div class="vs-2 small">
        <div>用手机相机或浏览器扫这个二维码，直接配对（不用再输配对码）。</div>
        <div class="muted">一次性，{Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')} 后失效。手机要和电脑在同一个局域网。</div>
        <div class="muted" style={{ wordBreak: 'break-all' }}>{t.urls[0]}</div>
        <div><Button size="sm" onClick={() => setT(null)}>收起</Button></div>
      </div>
    </div>
  )
}

function Devices() {
  const [items, setItems] = useState(null)
  const [err, setErr] = useState(null)
  const load = () => authApi.get('/api/v1/devices').then((o) => { setItems(o.items); setErr(null) }).catch(setErr)
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t) }, [])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!items) return <Skeleton height={40} />
  if (!items.length) return <div class="small muted">还没有配对的设备。</div>
  const revoke = (d) => confirmDialog({ title: '移除设备', body: '移除「' + d.name + '」后它就不能再访问，要用得重新配对。', ok: '移除', danger: true })
    .then((ok) => ok && authApi.del('/api/v1/devices/' + d.id).then(load).catch((e) => toast(e.message)))
  return (
    <div class="tbl-wrap"><table class="tbl" data-devices={items.length}>
      <thead><tr><th>设备</th><th>地址</th><th>配对时间</th><th>最近使用</th><th class="acts">操作</th></tr></thead>
      <tbody>{items.map((d) => (
        <tr><td title={d.ua}>{d.name}</td><td class="tnum">{d.ip}</td><td class="tnum">{(d.created_at || '').replace('T', ' ').slice(0, 16)}</td>
          <td class="tnum">{(d.last_seen || '').replace('T', ' ').slice(0, 16) || '--'}</td>
          <td class="acts"><a href="javascript:void 0" class="danger" onClick={() => revoke(d)}>移除</a></td></tr>
      ))}</tbody>
    </table></div>
  )
}

const PHASE_CN = { pre: '开盘前', auction: '集合竞价', live: '盘中', break: '午间休市', closing: '收盘竞价', closed: '休市', calendar_unknown: '日历未知' }

// 实时行情来源（D15）：都由这台电脑自己去取，不经过股海星图平台
function QuoteSources({ local }) {
  const [d, setD] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [hl, setHl] = useState({})
  const load = () => authApi.get('/api/v1/quotes/sources').then((o) => { setD(o); setErr(null) }).catch(setErr)
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t) }, [])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!d) return <Skeleton height={80} />
  const isLit = (s) => s.on && (s.name !== 'tq' || s.enabled)          // TQ 还要有锚点文件才算打开
  const on = d.sources.filter((s) => s.on).map((s) => s.name)
  const lits = d.sources.filter(isLit).map((s) => s.name)
  const act = (p, msg) => { setBusy(true); return p.then((o) => { setD((x) => ({ ...x, sources: o.sources })); if (msg) toast(msg) }).catch((e) => toast(e.message)).then(() => setBusy(false)) }
  const setOn = (s, v) => {
    if (s.name === 'tq') return act(authApi.post('/api/v1/setup/tq', { enable: v }), v ? '已启用通达信 TQ' : '已停用通达信 TQ')
    return act(authApi.post('/api/v1/setup/quotes', { sources: v ? [...on, s.name] : on.filter((x) => x !== s.name) }))
  }
  const up = (name) => {                                              // 排到前一个在用的来源前面
    const prev = lits[lits.indexOf(name) - 1]
    const o = on.filter((x) => x !== name)
    o.splice(o.indexOf(prev), 0, name)
    act(authApi.post('/api/v1/setup/quotes', { sources: o }))
  }
  const check = (name) => { setHl((h) => ({ ...h, [name]: { loading: true } })); authApi.get('/api/v1/quotes/health/' + encodeURIComponent(name)).then((r) => setHl((h) => ({ ...h, [name]: r }))).catch((e) => setHl((h) => ({ ...h, [name]: { ok: false, message: e.message } }))) }
  const t = d.tick || {}
  return (
    <div class="vs-3" data-quote-sources>
      <div class="small muted">打开的来源按先后顺序取，前一个取不到再问下一个；都取不到时，收盘后显示本地 K 线的收盘价，盘中如实显示「取不到」。</div>
      {d.sources.map((s) => {
        const st = s.stats || {}
        const h = hl[s.name]
        const lit = isLit(s)
        const state = !s.available ? <Tag tone="muted">不能用</Tag> : lit && s.active ? <Tag tone="primary">在用</Tag> : lit ? <Tag tone="warn">已打开，未连上</Tag> : <Tag tone="quiet">没打开</Tag>
        return (
          <div class="vs-2" data-source={s.name} style={{ paddingBottom: 10, borderBottom: '1px solid var(--border)' }}>
            <div class="row hs-2" style={{ alignItems: 'center', flexWrap: 'wrap' }}>
              <b>{s.title}</b>{state}
              {lit && lits.indexOf(s.name) > 0 && local ? <Button size="sm" disabled={busy} onClick={() => up(s.name)}>往前排</Button> : null}
              <span class="grow" />
              {local && s.available ? <Switch checked={lit} onChange={(v) => setOn(s, v)} label={s.name === 'tq' ? (lit ? '已启用' : '启用通达信 TQ') : (lit ? '已打开' : '打开')} /> : null}
              {s.active ? <Button size="sm" onClick={() => check(s.name)}>检查</Button> : null}
            </div>
            <div class="small muted">{s.name === 'tq' ? '连这台电脑上正在运行的通达信（要先打开并登录通达信）。启用时会在通达信的 PYPlugins\\user 里放一个说明文件，停用时删掉。'
              : s.plugin ? '数据源插件提供的报价（在插件进程里取，只连插件声明了、你同意了的地址）。账号、令牌在下面「数据源插件」里填。'
              : '这台电脑直接从腾讯的公开行情接口取，不需要账号。'}</div>
            {s.message ? <div class="small">{s.message}</div> : null}
            {st.calls ? <div class="small muted tnum">调用 {st.calls} 次，失败 {st.failures} 次{st.p50_ms != null ? '，中位耗时 ' + st.p50_ms + ' ms' : ''}{st.backoff_s ? '，暂停重试 ' + st.backoff_s + ' 秒' : ''}{st.last_error ? '；最近的错误：' + st.last_error : ''}</div> : null}
            {h ? <div class="small" data-health>{h.loading ? '检查中…' : h.ok ? '正常' + (h.latency_ms != null ? '（' + h.latency_ms + ' ms）' : '') + (h.hq_date ? '，行情日 ' + h.hq_date + (h.hq_time ? ' ' + h.hq_time : '') : '')
                + (h.subscribed != null ? '，订阅 ' + h.subscribed + ' 只' + (h.pinned_ago != null ? '，上证指数 ' + Math.round(h.pinned_ago) + ' 秒前推送过' : '，还没收到推送') : '')
                + (h.restarts ? '，推送断过、重连 ' + h.restarts + ' 次' : '')
              : '不正常：' + (h.message || h.error || '没有回应')}</div> : null}
          </div>
        )
      })}
      {t.at ? <div class="small muted tnum" data-tick>最近一轮刷新 {t.at.slice(11, 19)}（{PHASE_CN[t.phase] || t.phase}），在看 {t.wanted} 只，有变化 {t.changed} 只{t.errors ? '，取不到 ' + t.errors + ' 只' : ''}</div> : null}
      {!local ? <div class="small muted">只能在电脑上改。</div> : null}
    </div>
  )
}

// 备份与迁移（O1 第 6 项）：只备业务库（持仓、台账、观察池、笔记、设置），K 线库随时能从通达信重建
const TAG_CN = { auto: '每日自动', manual: '手动', 'before-restore': '恢复前自动' }
const tagCn = (t) => TAG_CN[t] || (/^before-upgrade/.test(t) ? '升级前自动' : /^manual-/.test(t) ? '手动' : t || '手动')
const fmtAt = (a) => a ? a.slice(0, 4) + '-' + a.slice(4, 6) + '-' + a.slice(6, 8) + ' ' + a.slice(9, 11) + ':' + a.slice(11, 13) : '--'
const fmtSize = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB'

function Backups() {
  const [d, setD] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const file = useRef(null)
  const load = () => authApi.get('/api/v1/backup').then((o) => { setD(o); setErr(null) }).catch(setErr)
  useEffect(() => { load() }, [])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!d) return <Skeleton height={60} />
  const make = () => { setBusy(true); authApi.post('/api/v1/backup').then((o) => { toast('已备份：' + o.name); load() }).catch((e) => toast(e.message)).then(() => setBusy(false)) }
  const download = (name) => fetch('/api/v1/backup/file/' + encodeURIComponent(name))
    .then((r) => { if (!r.ok) return r.json().then((b) => { throw new Error((b.error && b.error.message) || '下载失败') }); return r.blob() })
    .then((b) => { const u = URL.createObjectURL(b); const a = document.createElement('a'); a.href = u; a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(u), 10000) })
    .catch((e) => toast(e.message))
  const done = (o) => { toast('已恢复，恢复前的数据另存为 ' + o.before); setTimeout(() => location.reload(), 1200) }
  const warn = '会用这份备份替换现在的持仓、台账、观察池、股票池、笔记和图表设置。恢复前会先把现在的数据备一份（在列表里，标「恢复前自动」），恢复错了可以再恢复回来。通达信目录、端口这些本机设置不变。'
  const restore = (b) => confirmDialog({ title: '从备份恢复', body: '恢复到 ' + fmtAt(b.at) + ' 的备份？' + warn, ok: '恢复', danger: true })
    .then((ok) => { if (!ok) return; setBusy(true); authApi.post('/api/v1/backup/restore', { name: b.name }).then(done).catch((e) => toast(e.message)).then(() => setBusy(false)) })
  const pick = (e) => {
    const f = e.currentTarget.files && e.currentTarget.files[0]
    e.currentTarget.value = ''
    if (!f) return
    confirmDialog({ title: '导入备份', body: '用「' + f.name + '」恢复？' + warn, ok: '导入并恢复', danger: true }).then((ok) => {
      if (!ok) return
      setBusy(true)
      fetch('/api/v1/backup/import', { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: f })
        .then((r) => r.json().then((b) => { if (!r.ok) throw new Error((b.error && b.error.message) || '导入失败'); return b }))
        .then(done).catch((e2) => toast(e2.message)).then(() => setBusy(false))
    })
  }
  const items = d.items || []
  const la = d.last_auto || {}
  return (
    <div class="vs-3" data-backups={items.length}>
      <div class="small muted">每天自动备份一次，留最近 {d.keep} 份；手动备份和恢复前的备份不会自动删。备份放在 <span class="tnum">{d.dir}</span>。换电脑时：在这里「下载」一份，到新电脑上「导入备份」。{la.error ? ' 最近一次自动备份失败：' + la.error : ''}</div>
      <div class="row hs-2">
        <Button kind="primary" onClick={make} disabled={busy} data-backup-make>立即备份</Button>
        <Button onClick={() => file.current && file.current.click()} disabled={busy} data-backup-import>导入备份…</Button>
        <input ref={file} type="file" accept=".zip,application/zip" style={{ display: 'none' }} onChange={pick} />
      </div>
      {items.length ? (
        <div class="tbl-wrap"><table class="tbl">
          <thead><tr><th>时间</th><th>类型</th><th class="num">大小</th><th class="acts">操作</th></tr></thead>
          <tbody>{items.map((b) => (
            <tr><td class="tnum">{fmtAt(b.at)}</td><td>{tagCn(b.tag)}</td><td class="tnum num">{fmtSize(b.size)}</td>
              <td class="acts"><a href="javascript:void 0" onClick={() => download(b.name)}>下载</a>
                <a href="javascript:void 0" class="danger" onClick={() => !busy && restore(b)}>恢复</a></td></tr>
          ))}</tbody>
        </table></div>
      ) : <div class="small muted">还没有备份。</div>}
    </div>
  )
}

// 消息推送渠道（插件的 notifier，例如企业微信、飞书、钉钉机器人）：插件定时任务发的提醒除了铃铛里看，还推到这些渠道。
// 密钥类的设置项存本机密钥文件（Windows 用户加密），这里只显示「已填」；改设置、发测试消息只能在电脑上做
function Notifiers({ local }) {
  const [list, setList] = useState(null)
  const [err, setErr] = useState(null)
  const [edit, setEdit] = useState({})
  const load = () => authApi.get('/api/v1/notifiers').then((o) => { setList(o.channels); setErr(null) }).catch(setErr)
  useEffect(() => { load() }, [])
  if (err) return <ErrorState error={err} onRetry={load} />
  if (!list) return <Skeleton height={60} />
  if (!list.length) return <Empty title="还没有推送渠道">装一个推送渠道插件（例如企业微信机器人），插件定时任务发的提醒就能推到手机上。</Empty>
  const url = (c) => '/api/v1/notifiers/' + c.plugin + '/' + c.id
  const put = (c, body) => authApi.send('PUT', url(c), body).then((x) => { setList((l) => l.map((y) => (y.channel === c.channel ? x : y))); return x })
  const val = (c, f) => { const e = edit[c.channel] || {}; return f.key in e ? e[f.key] : (f.type === 'secret' ? '' : f.value || '') }
  const setVal = (c, f, v) => setEdit(Object.assign({}, edit, { [c.channel]: Object.assign({}, edit[c.channel], { [f.key]: v }) }))
  const dirty = (c) => Object.keys(edit[c.channel] || {}).length > 0
  const save = (c) => put(c, { settings: edit[c.channel] || {} }).then(() => { setEdit(Object.assign({}, edit, { [c.channel]: {} })); toast('已保存') })
    .catch((e) => toast(e.message))
  const onOff = (c, on) => put(c, { enabled: on }).then(() => toast(on ? '已打开' : '已关闭')).catch((e) => toast(e.message))
  const test = (c) => authApi.post(url(c) + '/test', {}).then((o) => toast(o.ok ? '已发送测试消息，看看收到没有' : '没发出去：' + o.error.message))
    .catch((e) => toast(e.message))
  return (
    <div data-notifiers>
      {list.map((c) => (
        <div class="notifier" data-notifier={c.channel}>
          <div class="row hs-2"><b class="grow">{c.title}<span class="muted small">（{c.plugin_name}）</span></b>
            {local ? <Switch checked={c.enabled} onChange={(on) => onOff(c, on)} label={c.enabled ? '推送中' : '没打开'} />
              : <Tag tone={c.enabled ? 'success' : undefined}>{c.enabled ? '推送中' : '没打开'}</Tag>}</div>
          {c.missing_network.length > 0 && <Callout tone="warn" title="还没同意联网">这个插件要连 {c.missing_network.join('、')} 才能发出去：到「插件中心 → 我的」里同意它的联网权限。</Callout>}
          {local ? [
            ...c.fields.map((f) => (
              <Field label={f.label + (f.required ? '' : '（选填）')} hint={f.help}>
                <Input style={{ width: '100%' }} type={f.type === 'secret' ? 'password' : 'text'} data-field={f.key} value={val(c, f)}
                  placeholder={f.type === 'secret' ? (f.has_value ? '已填（不改就留空）' : '') : f.type === 'url' ? 'https://' : ''}
                  onInput={(e) => setVal(c, f, e.currentTarget.value)} />
              </Field>
            )),
            <Field label="推哪些">
              <Select value={c.scope} data-scope onChange={(e) => put(c, { scope: e.currentTarget.value }).then(() => toast('已保存')).catch((x) => toast(x.message))}
                options={[{ value: 'all', label: '全部消息' }, { value: 'signal', label: '只推买卖信号类的提醒' }]} />
            </Field>,
            <div class="row hs-2"><Button kind="primary" disabled={!dirty(c)} onClick={() => save(c)} data-notifier-save>保存</Button>
              <Button disabled={!c.ready} onClick={() => test(c)} data-notifier-test>发测试消息</Button></div>,
          ] : <div class="small muted">推送渠道只能在电脑上设置。</div>}
        </div>
      ))}
    </div>
  )
}

// 数据源插件（插件的 datasource，O2 第 3 批 3b）：提供日线、分钟线、实时报价、证券表。设置项同推送渠道（密钥存本机密钥文件）；
// 报价在上面「实时行情」里排先后，建库在「K 线数据」里选
const SERVES_CN = { daily: '日线', minute: '分钟线', quotes: '实时报价', securities: '证券表' }
function Datasources({ local, list, onSaved }) {
  const [edit, setEdit] = useState({})
  const [res, setRes] = useState({})
  const url = (d) => '/api/v1/datasources/' + d.plugin + '/' + d.id
  const val = (d, f) => { const e = edit[d.name] || {}; return f.key in e ? e[f.key] : (f.type === 'secret' ? '' : f.value || '') }
  const setVal = (d, f, v) => setEdit(Object.assign({}, edit, { [d.name]: Object.assign({}, edit[d.name], { [f.key]: v }) }))
  const dirty = (d) => Object.keys(edit[d.name] || {}).length > 0
  const save = (d) => authApi.send('PUT', url(d), { settings: edit[d.name] || {} })
    .then(() => { setEdit(Object.assign({}, edit, { [d.name]: {} })); toast('已保存'); onSaved() }).catch((e) => toast(e.message))
  const test = (d) => { setRes(Object.assign({}, res, { [d.name]: { loading: true } }))
    authApi.post(url(d) + '/test', {}).then((o) => setRes((r) => Object.assign({}, r, { [d.name]: o })))
      .catch((e) => setRes((r) => Object.assign({}, r, { [d.name]: { ok: false, error: { message: e.message } } }))) }
  return (
    <div data-datasources>
      {list.map((d) => {
        const r = res[d.name]
        return (
          <div class="notifier" data-datasource={d.name}>
            <div class="row hs-2" style={{ flexWrap: 'wrap' }}><b class="grow">{d.title}<span class="muted small">（{d.plugin_name}）</span></b>
              {d.serves.map((x) => <Tag>{SERVES_CN[x] || x}</Tag>)}</div>
            {d.missing_network.length > 0 && <Callout tone="warn" title="还没同意联网">这个插件要连 {d.missing_network.join('、')} 才能取到数据：到「插件中心 → 我的」里同意它的联网权限。</Callout>}
            {local ? [
              ...d.fields.map((f) => (
                <Field label={f.label + (f.required ? '' : '（选填）')} hint={f.help}>
                  <Input style={{ width: '100%' }} type={f.type === 'secret' ? 'password' : 'text'} data-field={f.key} value={val(d, f)}
                    placeholder={f.type === 'secret' ? (f.has_value ? '已填（不改就留空）' : '') : f.type === 'url' ? 'https://' : ''}
                    onInput={(e) => setVal(d, f, e.currentTarget.value)} />
                </Field>
              )),
              <div class="row hs-2">{d.fields.length ? <Button kind="primary" disabled={!dirty(d)} onClick={() => save(d)} data-datasource-save>保存</Button> : null}
                <Button disabled={!d.ready} onClick={() => test(d)} data-datasource-test>试一下</Button></div>,
              r ? <div class="small" data-datasource-result>{r.loading ? '正在取…' : r.ok ? '能取到：' + r.detail + (r.ms != null ? '（' + r.ms + ' ms）' : '') : '取不到：' + (r.error && r.error.message)}</div> : null,
            ] : <div class="small muted">数据源只能在电脑上设置。</div>}
          </div>
        )
      })}
    </div>
  )
}

// K 线数据从哪来：通达信本地目录，或提供日线的数据源插件（开源版加的，O2 第 3 批）
function DataSourcePick({ sys, list, onChange }) {
  const cur = (sys.data_source || {}).source || 'tdx'
  const daily = list.filter((d) => d.serves.indexOf('daily') >= 0)
  if (!daily.length && cur === 'tdx') return null
  const opts = [{ value: 'tdx', label: '通达信本地目录' }].concat(daily.map((d) => ({ value: d.name, label: d.title + '（' + d.plugin_name + '）' })))
  if (cur !== 'tdx' && !daily.some((d) => d.name === cur)) opts.push({ value: cur, label: (sys.data_source || {}).title + '（没有加载）' })
  const set = (v) => authApi.post('/api/v1/setup/data-source', { source: v }).then(() => { toast('已切换，点「重新建库」后生效'); onChange() }).catch((e) => toast(e.message))
  return (
    <Field label="数据来源" hint={cur === 'tdx' ? '读这台电脑上通达信的盘后数据（含除权，K 线默认前复权）' : '从数据源插件同步日线到本机再建库；插件给的是不复权价，K 线按不复权显示'}>
      <Select value={cur} data-data-source onChange={(e) => set(e.currentTarget.value)} options={opts} />
    </Field>
  )
}

export function SettingsPage() {
  const local = isLocal()
  const [sys, setSys] = useState(null)
  const [err, setErr] = useState(null)
  const [root, setRoot] = useState('')
  const [chk, setChk] = useState(null)
  const [dsl, setDsl] = useState([])
  const loadDs = () => authApi.get('/api/v1/datasources').then((o) => setDsl(o.sources)).catch(() => {})
  const load = () => { loadDs(); return authApi.get('/api/v1/system/status').then((s) => { setSys(s); setErr(null); setRoot((r) => r || s.tdx_root || '') }).catch(setErr).then(ready) }
  const [job, start, poll] = useBuild(() => load())
  useEffect(() => { load(); if (local) poll() }, [])
  const head = <div class="page-h"><NavTitle route="settings" title="本机设置" /><span class="muted small">{sys ? '版本 ' + sys.version : ''}</span></div>
  if (err) return <div data-page="settings">{head}<Card><ErrorState error={err} onRetry={load} /></Card></div>
  if (!sys) return <div data-page="settings">{head}<Card><Skeleton height={120} /></Card></div>
  const p = sys.panel || {}
  const viaPlugin = sys.data_source && sys.data_source.source !== 'tdx'
  const checkRoot = (r) => authApi.get('/api/v1/setup/tdx?root=' + encodeURIComponent(r.trim())).then(setChk).catch((e) => toast(e.message))
  const saveRoot = () => authApi.post('/api/v1/setup/tdx', { root: root.trim() }).then((o) => { setChk(o.check); toast('已保存，重新建库后生效'); load() }).catch((e) => toast(e.message))
  const ab = sys.auto_build || { on: false }
  const setAuto = (on) => authApi.post('/api/v1/setup/auto-build', { enable: on }).then(() => { toast(on ? '已打开收盘后自动更新' : '已关闭收盘后自动更新'); load() }).catch((e) => toast(e.message))
  const setLan = (on) => authApi.post('/api/v1/setup/lan', { lan: on }).then(() => { toast(on ? '已打开局域网访问，重启股海星图后生效' : '已关闭局域网访问'); load() }).catch((e) => toast(e.message))
  const unpair = () => confirmDialog({ title: '退出配对', body: '这台设备会忘掉配对，要用得重新申请。', ok: '退出', danger: true })
    .then((ok) => { if (ok) { setDeviceToken(''); location.reload() } })
  return (
    <div data-page="settings" class="vs-3">
      {head}
      <Card title="K 线数据" sub={viaPlugin ? '从数据源插件同步日线建库' : '从通达信本地的盘后数据建库'}>
        <div class="vs-3">
          {p.ready ? <div class="small" data-panel-ready>本地 K 线库：{p.symbols} 只，{fmtDay(p.first_day)} 至 <b>{fmtDay(p.last_day)}</b>（版本 {p.version}）；证券名称 {sys.securities} 只</div>
            : <Callout tone="warn" title="还没有 K 线库">{local ? (viaPlugin ? '填好数据源插件的设置后点「重新建库」。' : '设置通达信目录后点「重新建库」。') : '请到电脑上建库。'}</Callout>}
          {local ? <DataSourcePick sys={sys} list={dsl} onChange={load} /> : null}
          {local && viaPlugin ? [
            <div class="row hs-2"><Button kind="primary" onClick={start} disabled={!sys.data_source.loaded || (job && job.state === 'running')} data-build-start>重新建库</Button></div>,
            <BuildState job={job} />,
            <div class="vs-2" data-auto-build>
              <Switch checked={ab.on} onChange={setAuto} label={ab.on ? '收盘后自动更新：已打开' : '收盘后自动更新：已关闭'} />
              <div class="small muted">打开时，收盘后每 5 分钟看一次：K 线库落后于最近一个交易日，就在后台从数据源同步，有了新一天的数据就重新建库（数据源还没更新时 1 小时后再看）。{ab.last && ab.last.reason ? ' 最近一次（' + ab.last.at.slice(11, 16) + '）：' + ab.last.reason : ''}</div>
            </div>,
          ] : local ? [
            <Field label="通达信安装目录" hint="每天收盘后在通达信里做「盘后数据下载」，K 线就会自动更新到当天（也可以点「重新建库」）">
              <TdxRootField value={root} onInput={setRoot} onPicked={(r) => { setRoot(r); checkRoot(r) }}>
                <Button onClick={() => checkRoot(root)}>检查</Button>
                {root.trim() !== sys.tdx_root ? <Button kind="primary" onClick={saveRoot} data-tdx-save>保存</Button> : null}
              </TdxRootField>
            </Field>,
            <TdxCheck chk={chk} />,
            <div class="row hs-2"><Button kind="primary" onClick={start} disabled={!sys.tdx_root || (job && job.state === 'running')} data-build-start>重新建库</Button></div>,
            <BuildState job={job} />,
            <div class="vs-2" data-auto-build>
              <Switch checked={ab.on} onChange={setAuto} label={ab.on ? '收盘后自动更新：已打开' : '收盘后自动更新：已关闭'} />
              <div class="small muted">打开时，收盘后（交易日 15:05 以后、非交易日全天）每 5 分钟看一次：通达信里有了新一天的盘后数据，就在后台用低优先级重新建库。{ab.last && ab.last.reason ? ' 最近一次（' + ab.last.at.slice(11, 16) + '）：' + ab.last.reason : ''}</div>
            </div>,
          ] : <div class="small muted">通达信目录：{sys.tdx_root || '未设置'}（只能在电脑上改）</div>}
        </div>
      </Card>
      <Card title="实时行情" sub="由这台电脑自己去取，不经过股海星图平台">
        <QuoteSources local={local} />
      </Card>
      {dsl.length ? <Card title="数据源插件" sub="装了的数据源插件：填账号、令牌这类设置，试一下能不能取到数">
        <Datasources local={local} list={dsl} onSaved={loadDs} />
      </Card> : null}
      <Card title="消息推送" sub="插件定时任务发的提醒，除了右上角铃铛里看，还可以推到企业微信、飞书、钉钉">
        <Notifiers local={local} />
      </Card>
      <Card title="连接市场" sub="把这台电脑连到你的股海星图平台账号：下载作品、用远程插件（不用在这里输密码）">
        <MarketConnect />
      </Card>
      <Card title="局域网访问" sub="同一个 WiFi 里的手机、平板用浏览器打开电脑上的股海星图">
        {local ? (
          <div class="vs-3">
            <Switch checked={sys.lan} onChange={setLan} label={sys.lan ? '已打开（新设备要在这台电脑上确认配对）' : '已关闭（只有这台电脑能用）'} />
            {sys.lan && sys.lan_urls && sys.lan_urls.length ? <div class="small">手机浏览器打开：{sys.lan_urls.map((u) => <b class="tnum" style={{ marginRight: 12 }}>{u}</b>)}</div> : null}
            {sys.lan ? <QrTicket /> : null}
            <div><div class="bold small" style={{ marginBottom: 6 }}>已配对的设备</div><Devices /></div>
          </div>
        ) : (
          <div class="vs-2">
            <div class="small">这台设备已经和电脑配对（{sys.who}）。</div>
            <div><Button onClick={unpair}>退出配对</Button></div>
          </div>
        )}
      </Card>
      {local ? <Card title="备份与迁移" sub="持仓、台账、观察池这些数据只在这台电脑上，记得留备份">
        <Backups />
      </Card> : null}
      <Card title="关于">
        <div class="vs-2 small">
          <div>股海星图开源版 {sys.version}：装在自己电脑上、只给自己用、不用登录。持仓、观察池等数据只存在这台电脑上{sys.home ? '（' + sys.home + '）' : ''}。</div>
          <div class="muted">插件市场、策略市场、指标市场要先在上面「连接市场」，市场目录随后开放。</div>
        </div>
      </Card>
    </div>
  )
}
