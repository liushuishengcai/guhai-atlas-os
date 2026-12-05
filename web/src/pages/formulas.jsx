// 指标中心「我的」（2026-11-30 用户定：我的指标、我的选股公式合在一起，主副图指标和选股指标都在这里建）（需求文档 5.1、5.2、7.6、9.6）：用常用公式写法写指标（声明式指标：公式 + 画在主图还是副图）
// 和选股公式（最后一条输出在最后一根成立就选中，在「条件选股」里用）；在线编辑器（高亮、报错定位、即时预览）；
// 公式函数库文档（formula-docs）。私有不审核，只在自己账号里用。
// 开源版加的：拷自平台 pages/formulas.jsx；去掉登录提示，加了 IndicatorsPage（指标中心只有「我的」，存在这台电脑上）；
// 上架换成开源版的「发布到市场」（O4 第 1 批，pages/listing.jsx 是开源版改过的）。
import { useEffect, useRef, useState } from 'preact/hooks'
import { KChart, readTheme } from '../chart/kline.js'
import { formulaValues, outColor } from '../chart/formula-draw.js'
import { getJSON } from '../lib/api.js'
import { auth, authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { runFormula } from '../lib/formula.js'
import { Button, Card, Empty, ErrorState, Field, Input, Segmented, Skeleton, Tag, confirmDialog, toast } from '../ui/index.jsx'
import { StockPicker } from './trade.jsx'
import { NavTitle } from '../lib/nav-title.jsx'
import { ListingCell, ListingDrawer, useMyWorks } from './listing.jsx'
import { CenterPage } from './center-shell.jsx'
import { MarketCatalog } from './market-connect.jsx'

const PANES = [{ value: 'sub', label: '副图' }, { value: 'main', label: '主图叠加' }]
const KIND = {
  indicator: { title: '主副图指标', what: '主副图指标', empty: '用常用公式写法写自己的指标，画在 K 线上。' },
  screen: { title: '选股指标', what: '选股指标', empty: '用常用公式写法写选股条件，在「条件选股」里跑全市场。' },
}
const TEMPLATES = { indicator: [
  { name: 'MACD', pane: 'sub', params: [{ name: 'SHORT', min: 2, max: 200, default: 12 }, { name: 'LONG', min: 2, max: 200, default: 26 }, { name: 'MID', min: 2, max: 200, default: 9 }],
    source: 'DIF:EMA(CLOSE,SHORT)-EMA(CLOSE,LONG);\nDEA:EMA(DIF,MID);\nMACD:(DIF-DEA)*2,COLORSTICK;' },
  { name: '均线金叉', pane: 'main', params: [{ name: 'N1', min: 1, max: 250, default: 5 }, { name: 'N2', min: 1, max: 250, default: 20 }],
    source: '快线:MA(C,N1);\n慢线:MA(C,N2);\n{金叉那根在最低价下方标个「金叉」}\nDRAWTEXT(CROSS(快线,慢线),L*0.98,\'金叉\'),COLORRED;\nDRAWICON(CROSS(慢线,快线),H*1.02,2);' },
  { name: '放量柱', pane: 'sub', params: [{ name: 'N', min: 2, max: 60, default: 5 }],
    source: '量:VOL,VOLSTICK;\n均量:MA(VOL,N);\n放量:=VOL>均量*2;\nSTICKLINE(放量,0,VOL,6,1),COLORYELLOW;' },
], screen: [
  { name: '均线多头', pane: 'sub', params: [],
    source: 'MA5:=MA(C,5); MA10:=MA(C,10); MA20:=MA(C,20); MA60:=MA(C,60);\n{最后一条输出就是选股条件}\nXG:MA5>MA10 AND MA10>MA20 AND MA20>MA60 AND C>MA5;' },
  { name: '放量突破', pane: 'sub', params: [{ name: 'N', min: 5, max: 250, default: 20 }],
    source: '新高:=C>REF(HHV(H,N),1);\n放量:=V>MA(V,5)*1.5;\n涨幅:(C/REF(C,1)-1)*100;\nXG:新高 AND 放量;' },
  { name: 'MACD 金叉', pane: 'sub', params: [],
    source: 'DIF:=EMA(C,12)-EMA(C,26);\nDEA:=EMA(DIF,9);\nXG:CROSS(DIF,DEA) AND DIF<0;' },
] }

function useMe() {
  const [me, setMe] = useState(auth.me)
  useEffect(() => auth.subscribe(setMe), [])
  return me
}
const ready = () => document.documentElement.setAttribute('data-ready', '1')

// ---------------------------------------------------------------- 函数库（编辑器高亮、提示和文档页共用）
let docsP = null
export function loadDocs() { if (!docsP) docsP = getJSON('/api/v1/formula/docs').catch((e) => { docsP = null; throw e }); return docsP }

export function wordsOf(docs) {
  const fn = {}, vars = {}
  docs.categories.forEach((c) => c.functions.forEach((f) => { fn[f.name] = f; (f.aliases || []).forEach((a) => { fn[a] = f }) }))
  docs.variables.forEach((v) => v.name.split(/[\s/]+/).forEach((n) => { if (/^[A-Z]/.test(n)) vars[n] = v }))
  return { fn: fn, vars: vars }
}

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const TOKEN = /(\{[^}]*\}?|\/\/[^\n]*|'[^'\n]*'?|"[^"\n]*"?|\d+\.?\d*|[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*|:=|[\s\S])/g
function highlight(src, words, errLine) {
  let html = ''
  let m
  TOKEN.lastIndex = 0
  while ((m = TOKEN.exec(src))) {
    const t = m[0], up = t.toUpperCase()
    let cls = ''
    if (t[0] === '{' || t.slice(0, 2) === '//') cls = 'cmt'
    else if (t[0] === "'" || t[0] === '"') cls = 'str'
    else if (/^\d/.test(t)) cls = 'num'
    else if (/^[A-Za-z_一-鿿]/.test(t)) cls = words && words.fn[up] ? 'fn' : words && words.vars[up] ? 'var' : /^(COLOR[0-9A-F]{6}|COLOR[A-Z]+|LINETHICK\d|NODRAW|DOTLINE|DASHLINE|STICK|COLORSTICK|VOLSTICK|LINESTICK|CIRCLEDOT|POINTDOT|CROSSDOT)$/.test(up) ? 'attr' : /^(AND|OR|NOT)$/.test(up) ? 'op' : ''
    else if (t === ':=' || t === ':') cls = 'op'
    html += cls ? '<span class="tok-' + cls + '">' + esc(t) + '</span>' : esc(t)
  }
  // 按行包一层（出错的那一行标底色）
  return html.split('\n').map((ln, i) => '<span class="code-line' + (i + 1 === errLine ? ' err' : '') + '">' + (ln || ' ') + '</span>').join('\n')
}

// 公式编辑器：textarea 叠在高亮层上（Chromium 81 可用）；Tab 插入两个空格
export function CodeEditor({ value, onChange, error, words, rows }) {
  const pre = useRef(null)
  const sync = (e) => { if (pre.current) { pre.current.scrollTop = e.currentTarget.scrollTop; pre.current.scrollLeft = e.currentTarget.scrollLeft } }
  const key = (e) => {
    if (e.key !== 'Tab') return
    e.preventDefault()
    const el = e.currentTarget, s = el.selectionStart, en = el.selectionEnd
    onChange(value.slice(0, s) + '  ' + value.slice(en))
    setTimeout(() => { el.selectionStart = el.selectionEnd = s + 2 }, 0)
  }
  return (
    <div class="code-edit" style={{ height: (rows || 12) * 20 + 18 + 'px' }}>
      <pre ref={pre} aria-hidden="true" dangerouslySetInnerHTML={{ __html: highlight(value + '\n', words, error && error.line) }} />
      <textarea spellcheck={false} value={value} aria-label="公式" data-formula-src onInput={(e) => onChange(e.currentTarget.value)} onScroll={sync} onKeyDown={key} />
    </div>
  )
}

// ---------------------------------------------------------------- 预览图（编辑器右边 / 下面）
function Preview({ draft, onResult, kind }) {
  const host = useRef(null)
  const chart = useRef(null)
  const [symbol, setSymbol] = useState('sh600519')
  const [name, setName] = useState('贵州茅台')
  const [bars, setBars] = useState(null)
  const [err, setErr] = useState(null)
  const [hover, setHover] = useState(-1)
  const [res, setRes] = useState(null)
  useEffect(() => {
    setBars(null); setErr(null)
    getJSON('/api/v1/bars/1d/' + symbol + '?limit=300&adjust=qfq').then((r) => setBars({ t: r.t, open: r.open, high: r.high, low: r.low, close: r.close, volume: r.volume, amount: r.amount }))
      .catch(setErr)
  }, [symbol])
  useEffect(() => {
    if (!bars || !host.current) return
    if (!chart.current) { chart.current = new KChart(host.current, { main: 'none', subs: [], period: '1d' }); chart.current.onHover = setHover }
    chart.current.setData(Object.assign({}, bars))
  }, [bars])
  useEffect(() => () => { if (chart.current) { chart.current.destroy(); chart.current = null } }, [])
  // 公式改了（检查通过后）：停 600 毫秒再算
  useEffect(() => {
    if (!bars || !draft.ok) return
    const t = setTimeout(() => {
      runFormula({ source: draft.source, params: draft.params }, bars, '1d', symbol).then((r) => {
        if (!chart.current) return
        if (!r.ok) { onResult(r.error); chart.current.setFormulas([]); setRes(null); return }
        const f = Object.assign({ id: 'preview', name: draft.name, pane: draft.pane }, r)
        if (kind === 'screen') {                      // 选股公式：最后一条输出成立的那几根下面标箭头
          const last = r.outputs[r.outputs.length - 1], items = []
          if (last) last.values.forEach((v, i) => { if (v) items.push({ i: i, p: bars.low[i] * 0.985, icon: 1 }) })
          f.pane = 'main'; f.hits = items.length
          f.drawings = [{ kind: 'icon', style: { color: readTheme(host.current).rise }, items: items }]
          f.shown = r.outputs; f.outputs = []
        }
        chart.current.setFormulas([f]); setRes(f); onResult(null)
      }).catch((e) => onResult({ message: e.message }))
    }, 600)
    return () => clearTimeout(t)
  }, [bars, draft.source, JSON.stringify(draft.params), draft.pane, draft.ok])
  const i = res ? (hover >= 0 ? hover : bars.close.length - 1) : -1
  const vals = res && i >= 0 ? formulaValues(res.shown ? { outputs: res.shown } : res, i) : {}
  return (
    <Card title="预览" extra={<span class="row hs-2"><StockPicker placeholder="换一只" onPick={(it) => { setSymbol(it.symbol); setName(it.name) }} /></span>}>
      <div class="row wrap hs-3 small mb"><b>{name}</b><span class="muted">日线 · 前复权 · 最近 300 根</span>
        {res && res.shown && <span data-screen-hits-hist>最近 300 根里选中 <b>{res.hits}</b> 次</span>}
        {res && Object.keys(vals).map((n, k) => <span class="legend tnum">{res.shown ? null : <i style={{ background: outColor(res, res.outputs.findIndex((o) => o.name === n), readTheme(host.current)) }} />}{n} {vals[n] == null ? '--' : Number(vals[n]).toFixed(2)}</span>)}
        {res && <span class="muted">计算 {Math.round(res.seconds * 1000)} 毫秒</span>}</div>
      <div class="kline-box formula-preview">
        {!bars && !err && <Skeleton height="100%" style={{ position: 'absolute', top: 0, left: 0 }} />}
        {err ? <ErrorState error={err} /> : <div class="kchart" ref={host} data-formula-preview />}
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- 参数表
function ParamsEditor({ params, onChange }) {
  const set = (i, k, v) => onChange(params.map((p, j) => (j === i ? Object.assign({}, p, { [k]: k === 'name' ? v : (v === '' ? '' : Number(v)) }) : p)))
  return (
    <div class="list-editor small" data-params>
      {params.map((p, i) => (
        <div class="row hs-2 mb-s">
          <Input value={p.name} placeholder="参数名" style={{ width: 90 }} onInput={(e) => set(i, 'name', e.currentTarget.value.toUpperCase())} />
          <span class="muted">最小</span><Input type="number" value={p.min} style={{ width: 70 }} onInput={(e) => set(i, 'min', e.currentTarget.value)} />
          <span class="muted">最大</span><Input type="number" value={p.max} style={{ width: 70 }} onInput={(e) => set(i, 'max', e.currentTarget.value)} />
          <span class="muted">缺省</span><Input type="number" value={p.default} style={{ width: 70 }} onInput={(e) => set(i, 'default', e.currentTarget.value)} />
          <Button size="sm" kind="ghost" onClick={() => onChange(params.filter((_, j) => j !== i))}>删除</Button>
        </div>
      ))}
      {params.length < 16 && <Button size="sm" icon="plus" onClick={() => onChange(params.concat([{ name: 'N' + (params.length + 1), min: 1, max: 100, default: 5 }]))}>加参数</Button>}
    </div>
  )
}

// ---------------------------------------------------------------- 编辑器
function Editor({ item, words, onSaved, onCancel, kind }) {
  const K = KIND[kind]
  const [d, setD] = useState({ name: item.name || '', pane: item.pane || 'sub', source: item.source || '', params: item.params || [], note: item.note || '' })
  const [check, setCheck] = useState({ ok: false })
  const [runErr, setRunErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [hist, setHist] = useState(null)
  const set = (k) => (v) => setD(Object.assign({}, d, { [k]: v }))
  // 每次改动停 300 毫秒检查语法（只检查，不算）
  useEffect(() => {
    if (!d.source.trim()) { setCheck({ ok: false }); return }
    const t = setTimeout(() => authApi.post('/api/v1/formula/check', { source: d.source, params: cleanParams(d.params) }).then(setCheck)
      .catch((e) => setCheck({ ok: false, error: { message: e.message } })), 300)
    return () => clearTimeout(t)
  }, [d.source, JSON.stringify(d.params)])
  const err = check.error || runErr
  const save = () => {
    setBusy(true)
    const body = { name: d.name.trim(), pane: d.pane, source: d.source, params: cleanParams(d.params), note: d.note }
    const p = item.id ? authApi.send('PUT', '/api/v1/me/formulas/' + item.id, body) : authApi.post('/api/v1/me/formulas', Object.assign({ kind: kind }, body))
    p.then((r) => { toast('已保存（第 ' + r.version + ' 版）'); onSaved(r) }).catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const showHist = () => authApi.get('/api/v1/me/formulas/' + item.id + '/versions').then((o) => setHist(o.items)).catch((e) => toast(e.message))
  const restore = (v) => authApi.post('/api/v1/me/formulas/' + item.id + '/restore', { version: v }).then((r) => { toast('已回到第 ' + v + ' 版的内容'); setHist(null); setD(Object.assign({}, d, { source: r.source, params: r.params, pane: r.pane })); onSaved(r, true) })
    .catch((e) => toast(e.message))
  return (
    <div class="grid formula-grid" data-formula-editor>
      <div class="vs-4">
        <Card title={(item.id ? '编辑' : '新建') + K.what} extra={<span class="row hs-2">
          {item.id && <Button size="sm" kind="ghost" onClick={showHist}>历史版本</Button>}
          <a class="small" href="#/formula-docs" target="_blank" rel="noopener">函数说明</a></span>}>
          <div class="row wrap hs-3 mb">
            <Field label="名称"><Input value={d.name} maxLength={20} placeholder="例如：我的MACD" onInput={(e) => set('name')(e.currentTarget.value)} data-formula-name /></Field>
            {kind === 'indicator' ? <Field label="画在"><Segmented value={d.pane} onChange={set('pane')} options={PANES} /></Field>
              : <span class="small muted">最后一条输出就是选股条件：在最后一根成立就选中</span>}
          </div>
          <Field label="公式"><CodeEditor value={d.source} onChange={set('source')} error={err} words={words} rows={12} /></Field>
          <div class="small formula-status" data-formula-status>{!d.source.trim() ? <span class="muted">写一句「名称:表达式;」试试，例如 MA5:MA(CLOSE,5);</span>
            : err ? <span class="err">{err.line ? '第 ' + err.line + ' 行第 ' + err.col + ' 列：' : ''}{err.message}</span>
              : check.ok ? <span class="ok">语法正确，输出：{check.outputs.map((o) => o || '（绘图）').join('、')}</span> : <span class="muted">检查中…</span>}</div>
          <Field label="参数（可选）"><ParamsEditor params={d.params} onChange={set('params')} /></Field>
          <div class="row hs-2" style={{ marginTop: 12 }}>
            <Button kind="primary" disabled={busy || !check.ok || !d.name.trim()} onClick={save} data-formula-save>保存</Button>
            <Button onClick={onCancel}>返回列表</Button>
          </div>
        </Card>
        {hist && <Card title="历史版本" extra={<Button size="sm" kind="ghost" onClick={() => setHist(null)}>收起</Button>}>
          {hist.map((v) => <div class="row hs-3 small hist-row"><b>第 {v.version} 版</b><span class="muted">{v.created_at.slice(0, 16).replace('T', ' ')}</span>
            <code class="grow ellipsis">{v.source.split('\n')[0]}</code><Button size="sm" kind="ghost" onClick={() => restore(v.version)}>用这一版</Button></div>)}
        </Card>}
      </div>
      <Preview kind={kind} draft={{ name: d.name, pane: d.pane, source: d.source, params: cleanParams(d.params), ok: check.ok }} onResult={setRunErr} />
    </div>
  )
}

function cleanParams(ps) {
  return ps.filter((p) => p.name).map((p) => ({ name: p.name, min: Number(p.min) || 0, max: Number(p.max) || 0, default: Number(p.default) || 0 }))
}

// ---------------------------------------------------------------- 指标中心「我的」：主副图指标 + 选股指标（列表）
const SHOW = [{ value: '', label: '全部' }, { value: 'main', label: '主图' }, { value: 'sub', label: '副图' }, { value: 'screen', label: '选股' }]
const useOf = (f) => (f.kind === 'screen' ? '选股' : f.pane === 'main' ? '主图叠加' : '副图')
const BLANK_F = () => ({ pane: 'sub', source: '', params: [] })
// 网址 ?new=indicator|screen：直接打开新建（条件选股页「写选股指标」用）
function newOf() { const m = /[?&]new=(indicator|screen)(?:&|$)/.exec(location.hash); return m ? m[1] : null }

export function MyFormulas({ extra }) {
  const me = useMe()
  const [list, setList] = useState(null)                  // { items（带 kind）, lim: { indicator, screen } }
  const [error, setError] = useState(null)
  const [edit, setEdit] = useState(() => (newOf() ? { kind: newOf(), item: BLANK_F() } : null))
  const [words, setWords] = useState(null)
  const [show, setShow] = useState('')
  const [dev, loadDev] = useMyWorks()             // 发布状态（开源版加的，O4 第 1 批）
  const [listing, setListing] = useState(null)   // 正在发布、管理的
  const load = () => Promise.all(['indicator', 'screen'].map((k) => authApi.get('/api/v1/me/formulas?kind=' + k).then((o) => [k, o])))
    .then((xs) => {
      const items = [], lim = {}
      xs.forEach(([k, o]) => { lim[k] = { n: o.items.length, limit: o.limit }; o.items.forEach((f) => items.push(Object.assign({}, f, { kind: k }))) })
      items.sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0))
      setList({ items: items, lim: lim }); setError(null)
    }).catch(setError).then(ready)
  const rk = useReshow()           // 切回这页时别的页面改过数据（买、装、订阅……）就重取，界面状态不变
  useEffect(() => { if (me) load(); else ready() }, [me && me.id, rk])
  useEffect(() => { loadDocs().then((d) => setWords(wordsOf(d))).catch(() => {}) }, [])
  const docs = <a class="btn sm ghost" href="#/formula-docs" data-formula-docs-entry>公式函数说明</a>
  if (edit) return <div><div class="row wrap hs-2 mb"><b>{KIND[edit.kind].title}</b><span class="grow" />{docs}</div>
    <Editor kind={edit.kind} item={edit.item} words={words} onCancel={() => { setEdit(null); load() }} onSaved={(r) => { load(); setEdit({ kind: edit.kind, item: r }) }} /></div>
  const del = (f) => confirmDialog({ title: '删除' + KIND[f.kind].what, body: '删除「' + f.name + '」？历史版本一起删掉，不能恢复。', ok: '删除', danger: true })
    .then((ok) => ok && authApi.del('/api/v1/me/formulas/' + f.id).then(load).catch((e) => toast(e.message)))
  const fresh = (k) => setEdit({ kind: k, item: BLANK_F() })
  const shown = list ? list.items.filter((f) => !show || (show === 'screen' ? f.kind === 'screen' : f.kind === 'indicator' && (f.pane || 'sub') === show)) : null
  const tpls = TEMPLATES.indicator.map((t) => Object.assign({ kind: 'indicator' }, t)).concat(TEMPLATES.screen.map((t) => Object.assign({ kind: 'screen' }, t)))
  return (
    <div class="vs-4" data-formulas-mine>
      <div class="row wrap hs-2">
        <Segmented value={show} onChange={setShow} options={SHOW} />
        <span class="muted small">{list ? '主副图指标 ' + list.lim.indicator.n + ' / ' + list.lim.indicator.limit + ' 个 · 选股指标 ' + list.lim.screen.n + ' / ' + list.lim.screen.limit + ' 个 · ' : ''}存在这台电脑上</span>
        <span class="grow" />{docs}
        <Button kind="primary" icon="plus" onClick={() => fresh('indicator')} data-formula-new="indicator">新建主副图指标</Button>
        <Button icon="plus" onClick={() => fresh('screen')} data-formula-new="screen">新建选股指标</Button>
      </div>
      {error ? <Card><ErrorState error={error} onRetry={load} /></Card> : !list ? <Card><Skeleton height={120} /></Card> : (
        list.items.length ? <Card flush><div class="tbl-wrap"><table class="tbl fx-list" data-formula-list><thead><tr><th>名称</th><th>用途</th><th>参数</th><th>版本</th><th>修改时间</th><th>发布到市场</th><th /></tr></thead>
          <tbody>{shown.map((f) => <tr data-formula={f.name} data-formula-kind={f.kind}>
            <td><div class="fx-name"><b>{f.name}</b>{f.origin ? <Tag outline title={'从市场下载：' + (f.origin.author || '') + '的「' + (f.origin.name || '') + '」第 ' + f.origin.version + ' 版'}>来自市场</Tag> : null}{/* 开源版加的（O3 第 2 批） */}<div class="fx-src" title={f.source.split('\n')[0]}>{f.source.split('\n')[0]}</div></div></td>
            <td>{useOf(f)}</td>
            <td class="small">{f.params.length ? f.params.map((p) => p.name + '=' + p.default).join('，') : '--'}</td>
            <td class="tnum">{f.version}</td><td class="tnum small">{f.updated_at.slice(0, 16).replace('T', ' ')}</td>
            <td class="list-col"><ListingCell d={dev} kind={f.kind} src={f} onOpen={setListing} /></td>
            <td class="acts">{f.kind === 'screen' ? <a class="act" href={'#/screen?formula=' + f.id}>去选股</a> : <a class="act" href={'#/kline?ind=' + f.id}>在 K 线上看</a>}
              <button type="button" class="act" onClick={() => setEdit({ kind: f.kind, item: f })}>编辑</button><button type="button" class="act danger" onClick={() => del(f)}>删除</button></td></tr>)}</tbody></table></div>
          {!shown.length ? <div class="small muted" style={{ padding: 12 }}>这一类还没有。</div> : null}</Card>
          : <Card><Empty title="还没有自己的指标" action={<Button kind="primary" onClick={() => fresh('indicator')}>写第一个</Button>}>可以从下面的示例开始改。</Empty></Card>
      )}
      {listing && list ? <ListingDrawer d={dev} kind={listing.kind} src={list.items.find((x) => x.id === listing.id && x.kind === listing.kind) || listing}
        onClose={() => setListing(null)} onChanged={() => { loadDev(); load() }} /> : null}
      {extra}
      <Card title="从示例开始">
        <div class="grid cols-3">{tpls.map((t) => <div class={'tpl-card mk mk-' + (t.kind === 'screen' ? 'screen' : t.pane === 'main' ? 'main' : 'sub')} data-template={t.name}>
          <div class="row between"><b>{t.name}</b><Tag>{t.kind === 'screen' ? '选股' : t.pane === 'main' ? '主图叠加' : '副图'}</Tag></div>
          <pre class="small">{t.source}</pre>
          <div class="tpl-foot"><Button size="sm" onClick={() => setEdit({ kind: t.kind, item: { name: t.name, pane: t.pane, source: t.source, params: t.params } })}>用这个改</Button></div>
        </div>)}</div>
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------- 指标中心（开源版加的：同平台分「市场」「我的」，市场要先连接股海星图市场）
export function IndicatorsPage() {
  return <CenterPage route="indicators" title="指标中心"
    sub="主图、副图指标画在 K 线上，选股指标在「条件选股」里跑全市场"
    tabs={[{ value: 'market', label: '市场', render: () => <MarketCatalog scope="indicator" /> },
      { value: 'mine', label: '我的', render: () => <MyFormulas /> }]} />
}

// ---------------------------------------------------------------- 公式函数库文档
export function FormulaDocsPage() {
  const [docs, setDocs] = useState(null)
  const [error, setError] = useState(null)
  const [q, setQ] = useState('')
  useEffect(() => { loadDocs().then(setDocs).catch(setError).then(ready) }, [])
  useEffect(() => { document.title = '公式函数说明 · 股海星图' }, [])
  const hit = (f) => !q || (f.name + f.usage + f.desc + (f.aliases || []).join()).toUpperCase().indexOf(q.toUpperCase()) >= 0
  return (
    <div data-page="formula-docs">
      <div class="page-h docs-head"><h1>公式函数说明</h1><span class="muted small">指标、选股、策略积木共用这一套写法</span><span class="grow" />
        <Input value={q} placeholder="搜函数，例如 CROSS、均线" onInput={(e) => setQ(e.currentTarget.value)} style={{ width: 220 }} class="input docs-search" data-docs-search /></div>
      {error ? <Card><ErrorState error={error} /></Card> : !docs ? <Card><Skeleton height={200} /></Card> : (
        <div class="vs-4">
          {!q && <Card title="怎么写">
            <div class="small vs-2 docs-intro">
              <p>一句话一行，用分号结尾。<code>名称:=表达式;</code> 是中间量（不画），<code>名称:表达式;</code> 是输出线（画出来），
                绘图函数（DRAWTEXT、STICKLINE 等）单独写一句。<code>{'{ … }'}</code> 和 <code>//</code> 是注释。名称不分大小写，可以用中文。</p>
              <p>条件成立记 1、不成立记 0；数据不够（例如前几根算不出 MA）或除数为 0 时是「无效值」，不画；和无效值比较的结果算不成立。
                窗口类函数（MA、SUM、HHV、COUNT 等）要窗口里 N 根都有数才有值，N=0 表示从第一根算起。</p>
              <p>输出线后面可以加属性，用逗号隔开，例如 <code>MA5:MA(C,5),COLORRED,LINETHICK2;</code>。参数（例如 N）在编辑器的「参数」里设最小、最大、缺省值。</p>
              <p>只看「当时及以前」的数据：会根据之后的行情改写过去的函数（之字转向、波峰波谷等）不能用，这样指标在历史上看到的信号和当时实际看到的一样。</p>
            </div>
          </Card>}
          {docs.categories.map((c) => {
            const fs = c.functions.filter(hit)
            return fs.length ? <Card title={c.name + '（' + fs.length + '）'} flush><table class="tbl docs-tbl" data-docs-cat={c.name}><tbody>{fs.map((f) => <tr data-fn={f.name}>
              <td class="docs-usage"><code>{f.usage}</code>{f.aliases && f.aliases.length ? <div class="muted small">也可以写 {f.aliases.join('、')}</div> : null}</td>
              <td>{f.desc}{f.example && <div class="muted small">例：<code>{f.example}</code></div>}</td></tr>)}</tbody></table></Card> : null
          })}
          {!q && <div class="grid cols-2">
            <Card title="行情变量" flush><table class="tbl"><tbody>{docs.variables.map((v) => <tr><td><code>{v.name}</code></td><td class="small">{v.desc}</td></tr>)}</tbody></table></Card>
            <Card title="输出线属性" flush><table class="tbl"><tbody>{docs.attributes.map((v) => <tr><td><code>{v.name}</code></td><td class="small">{v.desc}</td></tr>)}</tbody></table></Card>
          </div>}
          {!q && <Card title="不能用的函数" flush><table class="tbl"><tbody>{docs.refused.map((v) => <tr><td><code>{v.name}</code></td><td class="small">{v.reason}</td></tr>)}</tbody></table></Card>}
        </div>
      )}
    </div>
  )
}
