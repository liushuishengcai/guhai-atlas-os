// 我的策略（需求文档 10.1、9.6）：五部分——股票范围、买入条件、排序取前、卖出条件、仓位与择时，全部用下拉框和填数字完成；
// 积木和公式可以互相转换（公式视图里改了公式就成了公式模式，以公式为准）；按版本保存；从模板开始。私有不审核。
// 开源版加的：拷自平台 pages/strategies.jsx；去掉登录提示，加了 StrategiesPage（策略中心：「我的策略」存在这台电脑上）；
// O4 起：上架换成开源版的「发布到市场」（pages/listing.jsx），每天调仓（订阅市场上的策略、收调仓信号）是开源版自己的 SubsPanel（第 2 批）。
import { useEffect, useState } from 'preact/hooks'
import { auth, authApi } from '../lib/auth.js'
import { useReshow } from '../lib/reshow.js'
import { Button, Card, Empty, ErrorState, Field, Input, Segmented, Select, Skeleton, Tabs, Tag, confirmDialog, toast } from '../ui/index.jsx'
import { CodeEditor, loadDocs, wordsOf } from './formulas.jsx'
import { BacktestPanel } from './backtest-view.jsx'
import { NavTitle } from '../lib/nav-title.jsx'
import { ListingCell, ListingDrawer, useMyWorks } from './listing.jsx'
import { SubControl } from './sub-switch.jsx'
import { BookView } from './book-view.jsx'
import { WorkRecord } from './record-view.jsx'
import { isLocal } from '../lib/api.js'
import { offlineCode } from '../lib/market.js'
import { CenterPage } from './center-shell.jsx'
import { MarketCatalog } from './market-connect.jsx'

const ymd = (d) => (d ? String(d).slice(0, 4) + '-' + String(d).slice(4, 6) + '-' + String(d).slice(6, 8) : '--')
const ready = () => document.documentElement.setAttribute('data-ready', '1')
const clone = (x) => JSON.parse(JSON.stringify(x))
const BLANK = { mode: 'blocks', universe: { scope: ['all'], exclude_st: true, exclude_new_days: 60, exclude_bj: true },
  buy: { op: 'all', items: [{ block: 'ma_cross_up', params: { F: 5, S: 20 } }] }, rank: null,
  sell: { take_profit: null, stop_loss: 8, max_hold: 20, rank_exit: null, cond: null }, position: { mode: 'equal', n: 10 }, timing: null }

let blocksP = null
function loadBlocks() {
  if (!blocksP) blocksP = authApi.get('/api/v1/strategy/blocks').then((o) => {
    o.byId = {}
    o.categories.forEach((c) => c.blocks.forEach((b) => { b.cat = c.name; o.byId[b.id] = b }))
    return o
  }).catch((e) => { blocksP = null; throw e })
  return blocksP
}
const defaults = (b) => { const o = {}; b.params.forEach((p) => { o[p.name] = p.default }); return o }

// ---------------------------------------------------------------- 一个积木：标题 + 参数 + 取反 + 删除
function BlockRow({ it, cat, onChange, onDelete }) {
  const b = cat.byId[it.block]
  if (!b) return <div class="blk-row err small">不认识的积木 {it.block}</div>
  const set = (k, v) => onChange(Object.assign({}, it, { params: Object.assign({}, it.params, { [k]: v }) }))
  return (
    <div class="blk-row" data-blk={it.block}>
      <label class="blk-not small" title="条件反过来（不满足才算）"><input type="checkbox" checked={!!it.not} onChange={(e) => onChange(Object.assign({}, it, { not: e.currentTarget.checked }))} />非</label>
      <b class="blk-title" title={b.desc || ''}>{b.title}</b>
      {b.params.map((p) => {
        const v = it.params && it.params[p.name] != null ? it.params[p.name] : p.default
        if (p.type === 'select') return <span class="blk-p"><span class="muted small">{p.label}</span><Select value={v} options={p.options} onChange={(e) => set(p.name, e.currentTarget.value)} /></span>
        if (p.type === 'formula') return <span class="blk-p grow"><Input value={v} class="input blk-expr" onInput={(e) => set(p.name, e.currentTarget.value)} placeholder="一句公式条件" /></span>
        return <span class="blk-p"><span class="muted small">{p.label}</span><Input type="number" value={v} step={p.step} min={p.min} max={p.max} style={{ width: 76 }}
          onInput={(e) => set(p.name, e.currentTarget.value === '' ? '' : Number(e.currentTarget.value))} /></span>
      })}
      <span class="grow" />
      <Button size="sm" kind="ghost" onClick={onDelete} aria-label="删除这个积木">删除</Button>
    </div>
  )
}

// 选积木：按类别列出（只列条件积木或数值积木）
function BlockPicker({ cat, kind, only, onPick, onCancel }) {
  return (
    <div class="blk-picker" data-blk-picker>
      {cat.categories.filter((c) => !only || only.indexOf(c.name) >= 0).map((c) => {
        const list = c.blocks.filter((b) => b.kind === kind)
        return list.length ? <div class="blk-cat"><div class="muted small">{c.name}</div>
          <div class="row wrap">{list.map((b) => <button type="button" class="chip" title={b.desc || ''} data-pick={b.id} onClick={() => onPick(b)}>{b.title}</button>)}</div></div> : null
      })}
      <Button size="sm" kind="ghost" onClick={onCancel}>取消</Button>
    </div>
  )
}

// 条件树：全部满足 / 任一满足，可以嵌套
function Tree({ tree, cat, depth, onChange, onDelete, only }) {
  const [picking, setPicking] = useState(false)
  const setItem = (i, v) => onChange(Object.assign({}, tree, { items: tree.items.map((x, j) => (j === i ? v : x)) }))
  const delItem = (i) => { const items = tree.items.filter((_, j) => j !== i); if (!items.length && onDelete) onDelete(); else onChange(Object.assign({}, tree, { items: items })) }
  return (
    <div class={'blk-tree d' + depth} data-tree={depth}>
      <div class="row hs-2 blk-tree-h">
        <Segmented value={tree.op} onChange={(v) => onChange(Object.assign({}, tree, { op: v }))} options={[{ value: 'all', label: '全部满足' }, { value: 'any', label: '任一满足' }]} />
        <span class="grow" />
        {onDelete && <Button size="sm" kind="ghost" onClick={onDelete}>删除这组</Button>}
      </div>
      {tree.items.map((it, i) => (it.op ? <Tree tree={it} cat={cat} depth={depth + 1} only={only} onChange={(v) => setItem(i, v)} onDelete={() => delItem(i)} />
        : <BlockRow it={it} cat={cat} onChange={(v) => setItem(i, v)} onDelete={() => delItem(i)} />))}
      {picking ? <BlockPicker cat={cat} kind="cond" only={only} onCancel={() => setPicking(false)}
        onPick={(b) => { setPicking(false); onChange(Object.assign({}, tree, { items: tree.items.concat([{ block: b.id, params: defaults(b) }]) })) }} />
        : <div class="row hs-2"><Button size="sm" icon="plus" onClick={() => setPicking(true)} data-add-block>加积木</Button>
          {depth < 4 && <Button size="sm" kind="ghost" onClick={() => onChange(Object.assign({}, tree, { items: tree.items.concat([{ op: tree.op === 'all' ? 'any' : 'all', items: [{ block: 'above_ma', params: { N: 20 } }] }]) }))}>加一组（{tree.op === 'all' ? '任一满足' : '全部满足'}）</Button>}</div>}
    </div>
  )
}

const num = (v) => (v === '' || v == null ? null : Number(v))

// ---------------------------------------------------------------- 编辑器
function Editor({ item, cat, scopes, words, onSaved, onCancel }) {
  const [name, setName] = useState(item.name || '')
  const [note, setNote] = useState(item.note || '')
  const [d, setD] = useState(clone(item.definition || BLANK))
  const [view, setView] = useState(d.mode === 'formula' ? 'formula' : 'blocks')
  const [chk, setChk] = useState(null)
  const [text, setText] = useState(d.formula || '')
  const [dirtyText, setDirtyText] = useState(false)
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setD((prev) => Object.assign({}, prev, { [k]: v }))
  const setU = (k, v) => setD((prev) => Object.assign({}, prev, { universe: Object.assign({}, prev.universe, { [k]: v }) }))
  const setS = (k, v) => setD((prev) => Object.assign({}, prev, { sell: Object.assign({}, prev.sell, { [k]: v }) }))
  // 改动停 400 毫秒校验一次，拿到规范化后的定义（含生成的公式）
  useEffect(() => {
    const t = setTimeout(() => authApi.post('/api/v1/strategy/check', { definition: d }).then((r) => {
      setChk(r)
      if (r.ok && !dirtyText) setText(r.definition.formula || '')
    }).catch((e) => setChk({ ok: false, error: e.message })), 400)
    return () => clearTimeout(t)
  }, [JSON.stringify(d)])
  const scope = d.universe.scope
  const toggleScope = (id) => {
    if (id === 'all') return setU('scope', ['all'])
    const rest = scope.filter((x) => x !== 'all')
    const next = rest.indexOf(id) >= 0 ? rest.filter((x) => x !== id) : rest.concat([id])
    setU('scope', next.length ? next : ['all'])
  }
  const applyText = () => authApi.post('/api/v1/strategy/adopt', { definition: d, formula: text }).then((r) => {
    if (!r.ok) { setChk({ ok: false, error: r.error }); return }
    setChk(null); setD(r.definition); setDirtyText(false)            // 先清掉旧的检查结果，等新的
    toast(r.definition.mode === 'formula' ? '已改成公式模式：以公式为准' : '公式和积木对得上，仍是积木模式')
    if (r.definition.mode === 'blocks') setView('blocks')
  }).catch((e) => toast(e.message))
  const toBlocks = () => {
    setD(Object.assign({}, d, {
      mode: 'blocks',
      buy: d.buy && d.buy.op ? d.buy : clone(BLANK.buy),
      rank: d.rank && d.rank.block ? d.rank : null,
      sell: Object.assign({}, d.sell, { cond: d.sell && d.sell.cond && d.sell.cond.op ? d.sell.cond : null }),
      timing: d.timing && d.timing.op ? d.timing : null,
    }))
    setDirtyText(false)
  }
  const save = () => {
    setBusy(true)
    const body = { name: name.trim(), note: note, definition: d }          // 服务器保存前会重新校验、生成公式
    const p = item.id ? authApi.send('PUT', '/api/v1/me/strategies/' + item.id, body) : authApi.post('/api/v1/me/strategies', body)
    p.then((r) => { toast('已保存（第 ' + r.version + ' 版）'); onSaved(r) }).catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const rankB = d.rank && d.rank.block ? cat.byId[d.rank.block] : null
  const formulaMode = d.mode === 'formula'
  const universeBody = [
    <div class="row wrap hs-3" data-strategy-scope>{scopes.map((s) => <label class="screen-scope"><input type="checkbox" checked={scope.indexOf(s.id) >= 0} onChange={() => toggleScope(s.id)} /> {s.label}</label>)}</div>,
    <div class="row wrap hs-3 small" style={{ marginTop: 8 }}>
      <label><input type="checkbox" checked={d.universe.exclude_st} onChange={(e) => setU('exclude_st', e.currentTarget.checked)} /> 排除 ST</label>
      <label><input type="checkbox" checked={d.universe.exclude_bj} onChange={(e) => setU('exclude_bj', e.currentTarget.checked)} /> 排除北交所</label>
      <span>排除上市不满 <Input type="number" value={d.universe.exclude_new_days} style={{ width: 70 }} onInput={(e) => setU('exclude_new_days', num(e.currentTarget.value) || 0)} /> 个交易日的次新股</span>
    </div>,
  ]
  const sellNums = (
    <div class="row wrap hs-3" data-sell>
      <span>止盈 <Input type="number" value={d.sell.take_profit == null ? '' : d.sell.take_profit} style={{ width: 70 }} onInput={(e) => setS('take_profit', num(e.currentTarget.value))} placeholder="不设" /> %</span>
      <span>止损 <Input type="number" value={d.sell.stop_loss == null ? '' : d.sell.stop_loss} style={{ width: 70 }} onInput={(e) => setS('stop_loss', num(e.currentTarget.value))} placeholder="不设" /> %</span>
      <span>最长持有 <Input type="number" value={d.sell.max_hold == null ? '' : d.sell.max_hold} style={{ width: 70 }} onInput={(e) => setS('max_hold', num(e.currentTarget.value))} placeholder="不设" /> 天</span>
      <span>跌出前 <Input type="number" value={d.sell.rank_exit == null ? '' : d.sell.rank_exit} style={{ width: 70 }} onInput={(e) => setS('rank_exit', num(e.currentTarget.value))} placeholder="不设" /> 名卖出</span>
    </div>
  )
  const posRow = (
    <div class="row wrap hs-3" data-position>
      <Segmented value={d.position.mode} onChange={(v) => set('position', v === 'equal' ? { mode: 'equal', n: 10 } : { mode: 'ratio', ratio: 10, max_n: 10 })}
        options={[{ value: 'equal', label: '等权 N 只' }, { value: 'ratio', label: '单只比例' }]} />
      {d.position.mode === 'equal' ? <span>持有 <Input type="number" value={d.position.n} style={{ width: 70 }} onInput={(e) => set('position', { mode: 'equal', n: num(e.currentTarget.value) })} /> 只，每只一样多</span>
        : <span>每只 <Input type="number" value={d.position.ratio} style={{ width: 70 }} onInput={(e) => set('position', Object.assign({}, d.position, { ratio: num(e.currentTarget.value) }))} /> % 资金，最多
          <Input type="number" value={d.position.max_n} style={{ width: 70 }} onInput={(e) => set('position', Object.assign({}, d.position, { max_n: num(e.currentTarget.value) }))} /> 只</span>}
    </div>
  )
  return (
    <div class="vs-4" data-strategy-editor>
      <Card title={item.id ? '编辑策略' : '新建策略'} extra={<span class="row hs-2">{formulaMode ? <Tag tone="warning">公式模式</Tag> : <Tag>积木模式</Tag>}
        <a class="small" href="#/formula-docs" target="_blank" rel="noopener">函数说明</a></span>}>
        <div class="row wrap hs-3">
          <Field label="名称"><Input value={name} maxLength={20} onInput={(e) => setName(e.currentTarget.value)} data-strategy-name /></Field>
          <Field label="说明（可选）"><Input value={note} maxLength={1000} style={{ width: 360 }} onInput={(e) => setNote(e.currentTarget.value)} /></Field>
        </div>
        <Tabs value={view} onChange={setView} items={[{ value: 'blocks', label: '积木' }, { value: 'formula', label: '公式' }]} />
      </Card>
      {view === 'formula' ? [
        <Card title="公式" extra={<span class="small muted">「买入」必须有；「卖出」「排序」「排序2~4」「池排序」「择时」可选。改完点「用这段公式」</span>}>
          <CodeEditor value={text} onChange={(v) => { setText(v); setDirtyText(true) }} words={words} rows={16} />
          <div class="row hs-2" style={{ marginTop: 10 }}>
            <Button kind="primary" disabled={!dirtyText} onClick={applyText} data-apply-formula>用这段公式</Button>
            {dirtyText && <Button kind="ghost" onClick={() => { setText((chk && chk.ok && chk.definition.formula) || d.formula || ''); setDirtyText(false) }}>还原</Button>}
          </div>
        </Card>,
        <Card title="股票范围">{universeBody}</Card>,
        d.rank ? (
          <Card title="排序方向与取前" extra={<span class="small muted">按公式里的「排序」（含「池排序」「排序2~4」）排先后</span>}>
            <div class="vs-2" data-rank>
              {(d.rank.pool_order != null || d.rank.pool_top != null) && (
                <div class="row wrap hs-3">
                  <span class="small muted">池排序</span>
                  <Segmented value={d.rank.pool_order || 'asc'} onChange={(v) => set('rank', Object.assign({}, d.rank, { pool_order: v }))}
                    options={[{ value: 'asc', label: '从小到大' }, { value: 'desc', label: '从大到小' }]} />
                  <span>先锁定前 <Input type="number" value={d.rank.pool_top == null ? '' : d.rank.pool_top} style={{ width: 70 }} placeholder="30"
                    onInput={(e) => set('rank', Object.assign({}, d.rank, { pool_top: num(e.currentTarget.value) }))} /> 只候选池</span>
                </div>
              )}
              <div class="row wrap hs-3">
                {(d.rank.pool_order != null || d.rank.pool_top != null) && <span class="small muted">池内排序</span>}
                <Segmented value={d.rank.order} onChange={(v) => set('rank', Object.assign({}, d.rank, { order: v }))}
                  options={[{ value: 'asc', label: '从小到大' }, { value: 'desc', label: '从大到小' }]} />
                <span>取前 <Input type="number" value={d.rank.top == null ? '' : d.rank.top} style={{ width: 70 }} placeholder="不限"
                  onInput={(e) => set('rank', Object.assign({}, d.rank, { top: num(e.currentTarget.value) }))} /> 只</span>
              </div>
            </div>
          </Card>
        ) : null,
        <Card title="卖出参数" extra={d.sell.cond ? <span class="small muted">公式里已含「卖出」条件，与下面任一满足即卖</span> : null}>
          {sellNums}
        </Card>,
        <Card title="仓位" extra={d.timing ? <span class="small muted">公式里已含「择时」条件（只管能否开新仓；要清仓需同时写进「卖出」）</span> : null}>
          {posRow}
        </Card>,
      ] : formulaMode ? (
        <Card><Empty title="现在是公式模式">这个策略的买入、卖出、择时条件以公式为准，在「公式」页里改（股票范围、排序方向、卖出参数和仓位也在「公式」页下方设置）。
          <div style={{ marginTop: 10 }}><Button onClick={toBlocks} data-to-blocks>改回积木（公式里的条件会丢掉）</Button></div></Empty></Card>
      ) : [
        <Card title="1. 股票范围">{universeBody}</Card>,
        <Card title="2. 买入条件"><Tree tree={d.buy} cat={cat} depth={1} onChange={(v) => set('buy', v)} /></Card>,
        <Card title="3. 排序取前（可选）">
          {!d.rank ? <Button size="sm" onClick={() => set('rank', { block: 'v_mcap_float', params: {}, order: 'asc', top: 10 })} data-add-rank>按某个数排序、取前几只</Button> : (
            <div class="row wrap hs-3" data-rank>
              <span>按</span><Select value={d.rank.block} onChange={(e) => { const b = cat.byId[e.currentTarget.value]; set('rank', Object.assign({}, d.rank, { block: b.id, params: defaults(b) })) }}
                options={Object.keys(cat.byId).filter((k) => cat.byId[k].kind === 'value').map((k) => ({ value: k, label: cat.byId[k].title }))} />
              {rankB && rankB.params.map((p) => p.type === 'formula'
                ? <Input value={d.rank.params[p.name] != null ? d.rank.params[p.name] : p.default} onInput={(e) => set('rank', Object.assign({}, d.rank, { params: Object.assign({}, d.rank.params, { [p.name]: e.currentTarget.value }) }))} />
                : <span><span class="muted small">{p.label}</span> <Input type="number" style={{ width: 70 }} value={d.rank.params[p.name] != null ? d.rank.params[p.name] : p.default}
                  onInput={(e) => set('rank', Object.assign({}, d.rank, { params: Object.assign({}, d.rank.params, { [p.name]: num(e.currentTarget.value) }) }))} /></span>)}
              <Segmented value={d.rank.order} onChange={(v) => set('rank', Object.assign({}, d.rank, { order: v }))} options={[{ value: 'asc', label: '从小到大' }, { value: 'desc', label: '从大到小' }]} />
              <span>取前 <Input type="number" value={d.rank.top == null ? '' : d.rank.top} style={{ width: 70 }} placeholder="不限" onInput={(e) => set('rank', Object.assign({}, d.rank, { top: num(e.currentTarget.value) }))} /> 只</span>
              <Button size="sm" kind="ghost" onClick={() => set('rank', null)}>不排序</Button>
            </div>)}
        </Card>,
        <Card title="4. 卖出条件">
          {sellNums}
          <div style={{ marginTop: 10 }}>{d.sell.cond ? <Tree tree={d.sell.cond} cat={cat} depth={1} onChange={(v) => setS('cond', v)} onDelete={() => setS('cond', null)} />
            : <Button size="sm" onClick={() => setS('cond', { op: 'any', items: [{ block: 'below_ma', params: { N: 20 } }] })} data-add-sell>加条件卖出</Button>}</div>
        </Card>,
        <Card title="5. 仓位与择时">
          {posRow}
          <div style={{ marginTop: 10 }}>{d.timing ? <div><div class="small muted mb-s">大盘满足这些条件才开新仓（不满足时不买，已经持有的照卖出规则走）</div>
            <Tree tree={d.timing} cat={cat} depth={1} only={['大盘择时', '自定义']} onChange={(v) => set('timing', v)} onDelete={() => set('timing', null)} /></div>
            : <Button size="sm" onClick={() => set('timing', { op: 'all', items: [{ block: 'index_above_ma', params: { IDX: 'SH000300', N: 20 } }] })} data-add-timing>加大盘择时</Button>}</div>
        </Card>,
      ]}
      <Card>
        <div class="small" data-strategy-check>{!chk ? <span class="muted">检查中…</span> : chk.ok ? <span class="ok-text">策略完整，可以保存</span> : <span class="err-text">{chk.error}</span>}</div>
        <div class="row hs-2" style={{ marginTop: 10 }}>
          <Button kind="primary" disabled={busy || !chk || !chk.ok || !name.trim() || dirtyText} onClick={save} data-strategy-save>保存</Button>
          <Button onClick={onCancel}>返回列表</Button>
          {dirtyText && <span class="small muted">公式改了还没点「用这段公式」</span>}
        </div>
      </Card>
      {item.id ? <BacktestPanel strategy={item} /> : <Card title="回测"><div class="small muted">先保存策略，再回测。</div></Card>}
    </div>
  )
}

// ---------------------------------------------------------------- 列表
const pct2 = (v) => (v == null ? '--' : (v > 0 ? '+' : '') + (v * 100).toFixed(1) + '%')
const tone2 = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : '')

// 策略中心「我的」（2026-11-30 用户定：我的策略改名策略中心，分「市场」「我的」，这里是「我的」里自己的策略）；extra 放在列表下面
export function MyStrategies({ extra }) {
  const [me, setMe] = useState(auth.me)
  const [list, setList] = useState(null)
  const [cat, setCat] = useState(null)
  const [scopes, setScopes] = useState([])
  const [words, setWords] = useState(null)
  const [error, setError] = useState(null)
  const [edit, setEdit] = useState(null)
  const [lastBt, setLastBt] = useState({})       // 每个策略最近一次算完的回测：{ strategy_id: 回测记录 }
  const [dev, loadDev] = useMyWorks()             // 发布状态（开源版加的，O4 第 1 批）
  const [listing, setListing] = useState(null)   // 正在发布、管理的策略
  useEffect(() => auth.subscribe(setMe), [])
  // 回测记录按时间倒序返回，每个策略取第一条 status=done 的；取不到不影响列表
  const loadBt = () => authApi.get('/api/v1/backtests?limit=100').then((o) => {
    const m = {}
    ;(o.items || []).forEach((x) => { if (x.status === 'done' && x.summary && !m[x.strategy_id]) m[x.strategy_id] = x })
    setLastBt(m)
  }).catch(() => setLastBt({}))
  const load = () => { loadBt(); return authApi.get('/api/v1/me/strategies').then((o) => { setList(o); setError(null) }).catch(setError).then(ready) }
  useEffect(() => {
    if (!me) { ready(); return }
    load()
    loadBlocks().then(setCat).catch(setError)
    authApi.get('/api/v1/screen').then((o) => setScopes(o.scopes)).catch(() => setScopes([{ id: 'all', label: '全 A' }]))
    loadDocs().then((x) => setWords(wordsOf(x))).catch(() => {})
  }, [me && me.id])
  const rk = useReshow()           // 切回这页时别的页面改过数据（买、装、订阅……）就重取，界面状态不变
  useEffect(() => { if (me && rk) load() }, [rk])
  if (error) return <Card><ErrorState error={error} onRetry={load} /></Card>
  if (!list || !cat) return <Card><Skeleton height={160} /></Card>
  if (edit) return <div><div class="row wrap hs-2 mb"><span class="grow" /><a class="btn sm ghost" href="#/formula-docs" data-formula-docs-entry>公式函数说明</a></div>
    <Editor item={edit} cat={cat} scopes={scopes} words={words} onCancel={() => { setEdit(null); load() }} onSaved={(r) => { load(); setEdit(r) }} /></div>
  const del = (s) => confirmDialog({ title: '删除策略', body: '删除「' + s.name + '」？所有版本一起删掉，不能恢复。', ok: '删除', danger: true })
    .then((ok) => ok && authApi.del('/api/v1/me/strategies/' + s.id).then(load).catch((e) => toast(e.message)))
  return (
    <div data-my-strategies>
      <div class="row wrap hs-2 mb"><b>我的策略</b><span class="muted small">{list.items.length} / {list.limit} 个 · 存在这台电脑上</span><span class="grow" />
        <a class="btn sm ghost" href="#/formula-docs" data-formula-docs-entry>公式函数说明</a>
        <Button kind="primary" icon="plus" onClick={() => setEdit({ definition: clone(BLANK) })} data-strategy-new>新建策略</Button></div>
      <div class="vs-4">
        {list.items.length ? <Card flush><div class="tbl-wrap"><table class="tbl fx-list" data-strategy-list><thead><tr><th>名称</th><th>写法</th><th>版本</th><th class="num">最近回测</th><th class="num dd">最大回撤</th><th>修改时间</th><th>发布到市场</th><th /></tr></thead>
          <tbody>{list.items.map((s) => {
            const b = lastBt[s.id], sm = b ? b.summary : null
            const tip = sm ? '区间 ' + ymd(sm.start) + ' ～ ' + ymd(sm.end) : '还没有算完的回测'
            return <tr data-strategy={s.name}>
              <td><div class="fx-name"><b>{s.name}</b>{s.origin ? <Tag outline>来自市场</Tag> : null}{/* 开源版加的（O3 第 2 批） */}{s.note && <div class="muted small ellipsis fx-note">{s.note}</div>}</div></td>
              <td>{s.definition.mode === 'formula' ? '公式' : '积木'}</td><td class="tnum">{s.version}</td>
              <td class={'num ' + tone2(sm && sm.total_return)} title={tip} data-strategy-bt>{sm ? pct2(sm.total_return) : '--'}</td>
              <td class="num dd" title={tip}>{sm ? pct2(sm.max_drawdown) : '--'}</td>
              <td class="tnum small">{s.updated_at.slice(0, 16).replace('T', ' ')}</td>
              <td class="list-col"><ListingCell d={dev} kind="strategy" src={s} onOpen={setListing} /></td>
              <td class="acts"><button type="button" class="act" onClick={() => setEdit(s)}>编辑</button><button type="button" class="act danger" onClick={() => del(s)}>删除</button></td>
            </tr>
          })}</tbody></table></div></Card>
          : <Card><Empty title="还没有策略" action={<Button kind="primary" onClick={() => setEdit({ definition: clone(BLANK) })}>从空白开始</Button>}>也可以从下面的模板开始改。</Empty></Card>}
        {listing && <ListingDrawer d={dev} kind="strategy" src={list.items.find((x) => x.id === listing.id) || listing} onClose={() => setListing(null)} onChanged={() => { loadDev(); load() }} />}
        {extra}
        <Card title="从模板开始">
          <div class="grid cols-2">{cat.templates.map((t) => <div class="tpl-card mk mk-strategy" data-strategy-template={t.name}>
            <b>{t.name}</b><div class="small muted">{t.desc}</div>
            <div class="tpl-foot"><Button size="sm" onClick={() => setEdit({ name: t.name, definition: clone(t.def) })}>用这个改</Button></div>
          </div>)}</div>
        </Card>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 每天调仓（开源版加的，O4 第 2 批；方案 6.3）
// 订阅股海星图市场上的策略（规则、价格和网页版完全相同：按天付积分，会员也要订阅，积分全给作者）；开着的每个交易日 14:30 的调仓
// 由本机按时段去市场拉（14:29–14:55 每 20 秒，收盘后补算的 16:45–17:15 每分钟），变成本机消息、按「消息推送」里的渠道推。
const ago = (iso) => (iso ? iso.slice(5, 16).replace('T', ' ') : '')

function SubDetail({ wid }) {
  const [d, setD] = useState(null)
  const [rec, setRec] = useState(false)
  useEffect(() => { authApi.get('/api/v1/signals/works/' + wid + '/book').then(setD).catch((e) => setD({ error: e })) }, [wid])
  if (!d) return <Skeleton height={80} />
  return (
    <div style={{ padding: 12, whiteSpace: 'normal' }} data-sub-detail={wid}>
      <div class="vs-3">
        {d.error ? <ErrorState error={d.error} />
          : d.book && (d.can_view || (d.intraday && d.intraday.live)) ? <BookView book={d.book} maxHold={d.max_hold} />
            : d.book ? <div class="small muted">打开订阅后能看当前持仓和最新调仓（会员不订阅只能看已经卖出的历史交易）。</div>
              : <div class="small muted">作品账本还没开（上架后的第一个交易日 14:30 开账）。</div>}
        {rec ? <WorkRecord wid={wid} /> : <div><Button size="sm" onClick={() => setRec(true)} data-sub-record>看策略战绩（回测以来的交易记录）</Button></div>}
      </div>
    </div>
  )
}

function workOf() { const m = /[?&]work=(\d+)/.exec(location.hash); return m ? Number(m[1]) : 0 }

export function SubsPanel() {
  const [d, setD] = useState(null)
  const [error, setError] = useState(null)
  const [open, setOpen] = useState(workOf)
  const [busy, setBusy] = useState(false)
  const load = () => authApi.get('/api/v1/signals/subs').then((o) => { setD(o); setError(null) }).catch((e) => { setError(e); setD(null) }).then(ready)
  const rk = useReshow()
  useEffect(() => { load() }, [rk])
  useEffect(() => { const f = () => { const w = workOf(); if (w) setOpen(w) }; window.addEventListener('hashchange', f); return () => window.removeEventListener('hashchange', f) }, [])
  const changed = (r) => setD((x) => Object.assign({}, x, { items: x.items.map((it) => (it.work_id === r.work_id ? Object.assign({}, it, r) : it)),
    balance: r.balance != null ? r.balance : x.balance }))
  const poll = () => { setBusy(true); authApi.post('/api/v1/signals/poll', {}).then((r) => { toast(r.sent ? '收到 ' + r.sent + ' 条新调仓' : '没有新的调仓'); load() }).catch((e) => toast(e.message)).then(() => setBusy(false)) }
  if (error && offlineCode(error)) return <Card title="每天调仓"><Empty title="先连接股海星图市场" action={<a class="btn primary" href="#/market">去连接</a>}>
    订阅市场上的策略、收每天 14:30 的调仓，要把这台电脑连到你的平台账号。</Empty></Card>
  if (error) return <Card title="每天调仓"><ErrorState error={error} onRetry={load} /></Card>
  if (!d) return <Card title="每天调仓"><Skeleton height={60} /></Card>
  const on = d.items.filter((x) => x.on).length
  const lp = d.last_poll || {}
  return (
    <div class="vs-3" data-subs>
      <Card title="每天调仓" tone="primary" data-follows
        sub="打开订阅开关的策略，每个交易日 14:40 前把当天 14:30 的调仓推送给你，赶在收盘前操作"
        extra={<span class="small muted">推送中 {on} 个{d.balance != null ? ' · 普通积分 ' + d.balance : ''}</span>}>
        {d.items.length > 0 ? <div class="tbl-wrap" style={{ maxHeight: 'none' }}><table class="tbl" data-follow-list><thead><tr><th>策略</th><th>订阅</th><th>开账</th><th>最近调仓日</th><th class="num">开账以来</th><th>本机收到</th></tr></thead>
          <tbody>{d.items.map((x) => [
            <tr class={'clickable' + (open === x.work_id ? ' on' : '')} data-follow={x.name} data-follow-kind={x.author ? 'mine' : x.until ? 'sub' : 'added'} onClick={() => setOpen(open === x.work_id ? 0 : x.work_id)}>
              <td><b>{x.name}</b>{x.author ? <Tag tone="info">我上架的</Tag> : null}
                {x.book && x.book.error ? <div class="small err-text">{x.book.error}</div> : null}</td>
              <td>{isLocal() ? <SubControl st={x} compact onChanged={changed} /> : <span class="small">{x.on ? '推送已开' : '推送已关'}</span>}</td>
              <td class="tnum small">{x.book ? ymd(x.book.started_on) : '--'}</td>
              <td class="tnum small">{x.book && x.book.last_day ? ymd(x.book.last_day) : '还没有'}</td>
              <td class={'num ' + tone2(x.book && x.book['return'])}>{x.book ? pct2(x.book['return']) : '--'}</td>
              <td class="tnum small" title="本机从市场拉到的这个策略最新一天的调仓">{x.seen_day ? ymd(x.seen_day) : '--'}</td>
            </tr>,
            open === x.work_id ? <tr><td colSpan={6} style={{ padding: 0, height: 'auto', whiteSpace: 'normal' }}><SubDetail wid={x.work_id} /></td></tr> : null])}</tbody></table></div>
          : <div class="small muted sig-empty" data-follow-empty>还没有订阅的策略：到「市场 → 策略」里挑一个，在详情里打开订阅开关。自己的策略要先在「我的策略」里发布、上架，上架后会出现在这里。</div>}
        <div class="small muted sig-added">只有上架成作品的策略能订阅（自己的也一样）。打开、关闭都会先提示；订阅花的是平台账号里的积分，勾「自动续订」后到期自动续。</div>
      </Card>
      <Card title="调仓信号怎么到这台电脑" data-signal-note>
        <div class="vs-2 small">
          <div>本机在交易日 14:29～14:55 每 20 秒、16:45～17:15（盘中没算成、收盘后补算的）每分钟去市场问一次，其余时间每 10 分钟、周末每 30 分钟。
            当天有成交的调仓变成本机消息（右上角铃铛，类别「调仓」），并按「本机设置 → 消息推送」里的渠道推到手机；关机、断网错过的，开机后补拉最新一天，在上面的表里看。</div>
          <div class="muted">平台照样按你在平台网页上设的推送渠道推送（群机器人、浏览器推送）。两边配了同一个群机器人会收到两遍：只想在一边收，就把另一边的渠道关掉。</div>
          <div class="row hs-2 wrap">{isLocal() ? <Button size="sm" disabled={busy} onClick={poll} data-signal-poll>现在拉一次</Button> : null}
            <span class="muted">{lp.at ? '上次拉取 ' + ago(lp.at) + (lp.error ? '：没拉到（' + lp.error + '）' : '：' + (lp.items || 0) + ' 个策略有新的一天，发了 ' + (lp.sent || 0) + ' 条消息') : '本次开机还没拉过'}</span></div>
          <div class="muted">策略调仓是按规则在 100 万虚拟资金上模拟的，仅供参考，不构成投资建议；开源版不连券商、不代客下单。</div>
        </div>
      </Card>
    </div>
  )
}

// 策略中心（开源版加的：只有「我的」；策略市场、订阅在连接股海星图市场以后）
// 策略中心（同平台：「市场」「我的」两页，开源版另有「每天调仓」）：市场看大家上架的策略卡片，我的里搭自己的策略、在本机回测
export function StrategiesPage() {
  return <CenterPage route="strategies" title="策略中心"
    sub="每个交易日 14:30 按规则调仓的策略：市场里看大家上架的，我的里搭自己的策略、在这台电脑上回测，每天调仓看订阅的"
    tabs={[{ value: 'market', label: '市场', render: () => <MarketCatalog scope="strategy" /> },
      { value: 'mine', label: '我的', render: () => <MyStrategies /> },
      { value: 'subs', label: '每天调仓', render: () => <SubsPanel /> }]} />
}
