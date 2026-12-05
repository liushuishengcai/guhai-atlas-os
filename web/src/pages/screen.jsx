// 条件选股（平台页面，扩展点「选股器」）：条件来自装了的插件，和自己写的选股公式（我的选股公式，不扣费）；
// 选股范围多选去重；结果可加入观察池、自建股票池，点代码看 K 线；「我的选股记录」里看以前的结果。
// 开源版加的：拷自平台 pages/screen.jsx；条件是装了的本机插件的选股器（O2 第 2 批后半）和我的选股公式，去掉公共股票池；
// 自建股票池是「自建股票池」页签（同平台的「选股与股票池」，没有公共股票池；旧网址 #/pools 进这个页签）。O3 第 3 批加回远程插件的选股器和添加的收费选股作品（在平台上算、按平台计费：要确认扣费时弹窗，
// 写法同平台；我的选股公式和本机插件不扣费）。
import { Fragment } from 'preact'
import { useEffect, useState } from 'preact/hooks'
import { Button, Card, Empty, ErrorState, Input, Select, Skeleton, Tabs, Tag, toast } from '../ui/index.jsx'
import { Pools } from './trade.jsx'
import { auth, authApi } from '../lib/auth.js'
import { confirmCharge, newIdem } from '../lib/billing.js'
import { useReshow } from '../lib/reshow.js'
import { StockLink } from '../lib/stock-panel.jsx'
import { NavTitle } from '../lib/nav-title.jsx'

const keyOf = (s) => s.plugin + '#' + s.id
const defaults = (s) => { const o = {}; ((s && s.params) || []).forEach((p) => { o[p.name] = p.default }); return o }
// 我的选股公式 → 和插件条件同一个样子（plugin 记成 me/formula）
const asScreener = (f) => ({ plugin: 'me/formula', plugin_name: '我的选股公式', id: String(f.id), formula: f.id, title: f.name,
  summary: f.note || '自己写的选股公式：最后一条输出在最后一根成立就选中；每只股票按最近 600 根日线算（和 K 线页一样）。',
  params: (f.params || []).map((p) => ({ name: p.name, label: p.name, min: p.min, max: p.max, default: p.default, help: p.min + '～' + p.max })) })
// 添加的选股公式作品（按作品定价每次运行计费，公式不出平台）
const asWork = (w) => ({ plugin: w.plugin_id, plugin_name: '作品·' + w.author, id: 'w' + w.id, work: w.id, title: w.name,
  summary: (w.mine ? '你自己的作品（自己用不扣费）。' : '添加的作品，' + w.price_text + '。') + '在股海星图平台上算：最后一条输出在最后一根成立就选中；每只股票按最近 600 根日线算。',
  params: (w.params || []).map((p) => ({ name: p.name, label: p.name, min: p.min, max: p.max, default: p.default, help: p.min + '～' + p.max })) })
const hashFormula = () => { const m = /[?&]formula=(\d+)/.exec(location.hash); if (m) return 'me/formula#' + m[1]
  const w = /[?&]work=(\d+)/.exec(location.hash); return w ? '#w' + w[1] : '' }
const when = (iso) => { const d = new Date(new Date(iso).getTime() + 8 * 3600e3); const p = (n) => ('0' + n).slice(-2); return (d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) }

export function ScreenPoolsPage() {
  return <ScreenPage initialTab="pools" />
}

export function ScreenPage({ initialTab } = {}) {
  const [me, setMe] = useState(auth.me)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [pick, setPick] = useState('')
  const [params, setParams] = useState({})
  const [scope, setScope] = useState(['all'])
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)
  const [runs, setRuns] = useState([])
  const [pools, setPools] = useState([])
  const tabOf = () => (/^#\/?screen\?(?:.*&)?tab=pools(?:&|$)/.test(location.hash) ? 'pools' : null)   // 网址 #/screen?tab=pools（旧网址 #/pools 转过来）
  const [tab, setTab] = useState(() => tabOf() || initialTab || 'screen')
  useEffect(() => { if (initialTab) setTab(initialTab) }, [initialTab])
  useEffect(() => { const f = () => { if (tabOf()) setTab('pools') }; window.addEventListener('hashchange', f); return () => window.removeEventListener('hashchange', f) }, [])
  useEffect(() => auth.subscribe(setMe), [])
  const load = () => authApi.get('/api/v1/screen').then((o) => {
    o.all = o.screeners.concat((o.formulas || []).map(asScreener)).concat((o.works || []).map(asWork))
    setData(o); setError(null)
    const want = hashFormula() || pick
    const hit = o.all.filter((s) => keyOf(s) === want || (want.indexOf('#w') === 0 && s.work && '#w' + s.work === want))[0]
    if (hit) { setPick(keyOf(hit)); if (keyOf(hit) !== pick) setParams(defaults(hit)) }
    else if (o.all.length) { setPick(keyOf(o.all[0])); setParams(defaults(o.all[0])) }
  }).catch(setError)
  const loadRuns = () => authApi.get('/api/v1/screen/runs?limit=20').then((o) => setRuns(o.runs)).catch(() => {})
  const loadPools = () => authApi.get('/api/v1/me/pools').then((o) => setPools(o.pools)).catch(() => {})
  const rk = useReshow()           // 切回这页时别的页面改过数据（买、装、订阅……）就重取，界面状态不变
  useEffect(() => {
    if (!me) return
    load(); loadRuns(); loadPools()
    document.documentElement.setAttribute('data-ready', '1')
  }, [me && me.id, rk])
  const cur = data ? data.all.filter((s) => keyOf(s) === pick)[0] : null
  const choose = (k) => { const s = data.all.filter((x) => keyOf(x) === k)[0]; setPick(k); setParams(defaults(s)) }
  const toggle = (id) => {
    if (id === 'all') return setScope(['all'])
    const rest = scope.filter((x) => x !== 'all')
    const next = rest.indexOf(id) >= 0 ? rest.filter((x) => x !== id) : rest.concat([id])
    setScope(next.length ? next : ['all'])
  }
  const go = () => {
    setBusy(true)
    const body = (confirm) => (cur.formula ? { formula: cur.formula, params: params, scope: scope }
      : cur.work ? { work: cur.work, params: params, scope: scope, confirm: confirm, idem: newIdem() }
        : { plugin: cur.plugin, screener: cur.id, params: params, scope: scope, confirm: confirm, idem: newIdem() })
    const post = (confirm) => authApi.post('/api/v1/screen/runs', body(confirm))
    post(false).catch((e) => {
      if (e.status !== 402 || e.code !== 'confirm') throw e
      return confirmCharge(cur.plugin, e.detail).then((choice) => {
        if (!choice) return null
        const pre = choice.auto && choice.cap > 0 ? authApi.post('/api/v1/me/plugins/' + cur.plugin + '/billing-prefs', { auto: true, daily_cap: choice.cap }) : Promise.resolve()
        return pre.then(() => post(true))
      })
    }).then((r) => { if (r) { setResult(r); loadRuns() } })
      .catch((e) => toast(e.code === 'need_purchase' ? '「' + (cur.work ? cur.title : cur.plugin_name) + '」要先购买（市场）' : e.message))
      .then(() => setBusy(false))
  }
  const open = (id) => authApi.get('/api/v1/screen/runs/' + id).then(setResult).catch((e) => toast(e.message))
  const addWatch = (h) => authApi.post('/api/v1/me/watchlist', { symbol: h.symbol, source: h.source || (result && result.title) || '条件选股' })
    .then(() => toast('已加入观察池：' + (h.name || h.symbol))).catch((e) => toast(e.message))
  const addPool = (pid, list) => authApi.post('/api/v1/me/pools/' + pid + '/members', { symbols: list.map((h) => h.symbol) })
    .then(() => toast('已加入自建股票池 ' + list.length + ' 只')).catch((e) => toast(e.message))
  return (
    <div data-page={tab === 'pools' ? 'pools' : 'screen'} class="screen-page">
      <div class="page-h"><NavTitle route="screen" title="条件选股" /><span class="muted small">本机插件和自己写的选股公式在这台电脑上算，远程插件和添加的作品在平台上算；不含 ST</span><span class="grow" />
        <a class="small" href="#/indicators?tab=mine">我的选股指标</a></div>
      <Tabs value={tab} onChange={setTab} items={[{ value: 'screen', label: '条件选股' }, { value: 'pools', label: '自建股票池' }]} />
      {tab === 'pools' ? <Pools embedded onChanged={() => { load(); loadPools() }} />
        : error ? <Card><ErrorState error={error} onRetry={load} /></Card>
        : !data ? <Card><Skeleton height={160} /></Card>
        : !data.all.length ? (
          <Card><Empty title="还没有选股条件">先写一个选股公式（最后一条输出在最后一根成立就选中），或者装一个带选股条件的插件，就会出现在这里。<div class="row hs-2" style={{ marginTop: 12, justifyContent: 'center' }}>
            <Button kind="primary" data-screen-new onClick={() => { location.hash = '#/indicators?tab=mine&new=screen' }}>写选股指标</Button></div></Empty></Card>
        ) : <Fragment>
      <Card title="条件">
        <div class="vs-3">
          <div class="row wrap screen-row"><span class="screen-lbl">选股条件</span>
            <Select data-screener-pick value={pick} onChange={(e) => choose(e.currentTarget.value)}
              options={data.all.map((s) => ({ value: keyOf(s), label: s.title + '（' + s.plugin_name + '）' }))} /></div>
          {cur && <div class="small muted" data-screener-summary>{cur.summary}</div>}
          {cur && (cur.params || []).map((p) => (
            <div class="row wrap screen-row" data-param={p.name}><span class="screen-lbl">{p.label}</span>
              <Input type="number" min={p.min} max={p.max} step={cur.formula ? 'any' : '1'} value={params[p.name]} style={{ width: 90 }}
                onInput={(e) => setParams(Object.assign({}, params, { [p.name]: e.currentTarget.value === '' ? '' : Number(e.currentTarget.value) }))} />
              <span class="small muted">{p.help}</span></div>
          ))}
          <div class="row wrap screen-row" data-scopes><span class="screen-lbl">选股范围</span>
            {data.scopes.map((s) => <label class="screen-scope"><input type="checkbox" data-scope={s.id} checked={scope.indexOf(s.id) >= 0} onChange={() => toggle(s.id)} /> {s.label}<span class="muted small"> {s.count}</span></label>)}
          </div>
          <div><Button kind="primary" data-screen-run disabled={busy || !cur} onClick={go}>{busy ? '选股中…' : '选股'}</Button></div>
        </div>
      </Card>
      {result && (
        <Card title={'结果：' + result.title} flush>
          <div class="small muted screen-meta" data-screen-meta>
            数据日 {result.day || '--'} · 范围 {result.scope.label}（{result.total} 只）· 选出 <b data-screen-count>{result.hits.length}</b> 只
            {result.suspended ? ' · 另有 ' + result.suspended + ' 只满足条件但今天停牌，没列入' : ''}
            {result.hits.length > 0 && pools.length > 0 && <span> · 全部加入自建股票池 <Select data-pool-all value="" onChange={(e) => { if (e.currentTarget.value) addPool(e.currentTarget.value, result.hits) }}
              options={[{ value: '', label: '选择…' }].concat(pools.map((p) => ({ value: String(p.id), label: p.name })))} /></span>}
          </div>
          {!result.hits.length ? <Empty title="没有选出股票">换个参数或范围再试。</Empty> : (
            <table class="tbl" data-screen-hits>
              <thead><tr><th>代码</th><th>名称</th><th>来源</th><th>说明</th><th /></tr></thead>
              <tbody>{result.hits.map((h) => (
                <tr data-hit={h.symbol}>
                  <td class="tnum"><a href={'#/kline?symbol=' + h.symbol + '&period=1d'}>{h.symbol.slice(2)}</a></td>
                  <td><StockLink s={h.symbol} n={h.name} /></td>
                  <td class="small">{h.source ? <Tag outline>{h.source}</Tag> : ''}</td>
                  <td class="small">{h.note}</td>
                  <td class="nowrap"><Button size="sm" kind="ghost" data-add-watch={h.symbol} onClick={() => addWatch(h)}>加观察池</Button></td>
                </tr>
              ))}</tbody>
            </table>
          )}
          <div class="small muted screen-meta">选股结果按规则计算，仅供参考，不构成投资建议。</div>
        </Card>
      )}
      <Card title="我的选股记录" flush>
        {!runs.length ? <Empty title="还没有选股记录">在上面选好选股条件和选股范围，点「选股」；每次的结果都会记在这里，之后点一行就能重新打开。</Empty> : (
          <table class="tbl" data-screen-runs>
            <thead><tr><th>时间</th><th>条件</th><th>范围</th><th>数据日</th><th>选出</th></tr></thead>
            <tbody>{runs.map((r) => (
              <tr class="clickable" data-run={r.id} onClick={() => open(r.id)}>
                <td class="tnum small">{when(r.created_at)}</td><td>{r.title}</td><td class="small">{r.scope.label}</td>
                <td class="tnum small">{r.day}</td><td class="tnum">{r.count}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Card></Fragment>}
    </div>
  )
}
