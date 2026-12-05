// 回测（需求文档 10.4、10.5）：在策略编辑页里开始回测、看历史记录和结果。
// 结果：指标、收益曲线和基准、回撤、逐年逐月、分段独立回测、随机对照、交易明细（点代码看 K 线），固定显示回测局限说明和风险提示。
// 10.8：牛熊覆盖度提示（没覆盖完整牛熊时顶部醒目提示）、用到的近似数据、分阶段表现（市场阶段表，注明版本）、牛市 / 熊市 / 震荡三类汇总、
// 压力区间、风格暴露（持仓市值分位、行业集中度）；收益曲线底色标出牛市、熊市。平台标准回测：区间、费用、资金固定，同一版本同一天只算一次。
// 开源版加的：拷自平台 pages/backtest-view.jsx；去掉平台标准回测（市场上的收益只来自云端标准回测）和每天次数，成交价说明改成收盘价。
import { useEffect, useRef, useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { StockLink } from '../lib/stock-panel.jsx'
import { Button, Card, Empty, Input, Skeleton, Tag, toast } from '../ui/index.jsx'

const pct = (v, d) => (v == null || v !== v ? '--' : (v > 0 ? '+' : '') + (v * 100).toFixed(d == null ? 1 : d) + '%')
const n2 = (v, d) => (v == null || v !== v ? '--' : Number(v).toFixed(d == null ? 2 : d))
const ymd = (d) => (d ? String(d).slice(0, 4) + '-' + String(d).slice(4, 6) + '-' + String(d).slice(6, 8) : '--')
const tone = (v) => (v == null ? '' : v > 0 ? 'rise' : v < 0 ? 'fall' : '')
const KIND = { bull: ['牛市', 'rise'], bear: ['熊市', 'fall'], range: ['震荡', 'info'] }
const STYLE = { large: '大盘强', small: '小盘强', even: '均衡' }
const REASON = { signal: '买入信号', sell_signal: '卖出条件', max_hold: '持有到期', stop_loss: '止损', take_profit: '止盈', rank_exit: '跌出前名', delisted: '退市前卖出', holding: '还持有' }

// 收益曲线（canvas）：策略、基准两条，按对数坐标；下面一条回撤
export function Curve({ r }) {
  const ref = useRef(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const draw = () => {
      const W = el.clientWidth, H = 300, dpr = window.devicePixelRatio || 1
      el.width = W * dpr; el.height = H * dpr; el.style.height = H + 'px'
      const g = el.getContext('2d')
      g.setTransform(dpr, 0, 0, dpr, 0, 0)
      const cs = getComputedStyle(el)
      const col = (k, d) => (cs.getPropertyValue(k) || '').trim() || d
      g.clearRect(0, 0, W, H)
      // 策略线用中性序列色（红色会被读成「涨」）；基准换成橙、紫，和策略的蓝分得开
      const series = [{ name: '策略', v: r.equity, c: col('--series-1', '#2763c4'), w: 1.8 }]
      const bc = [col('--ma-1', '#e08a00'), col('--ma-2', '#7b4bd6')]
      Object.keys(r.bench || {}).forEach((k, i) => series.push({ name: k, v: r.bench[k], c: bc[i % 2], w: 1.1 }))
      const n = r.equity.length, step = Math.max(1, Math.floor(n / Math.max(200, W)))
      let lo = Infinity, hi = -Infinity
      series.forEach((s) => s.v.forEach((x) => { if (x > 0) { const l = Math.log(x); if (l < lo) lo = l; if (l > hi) hi = l } }))
      const top = 16, mid = 220, bot = H - 18, padL = 8, padR = 64
      const x = (i) => padL + i / Math.max(1, n - 1) * (W - padL - padR)
      const y = (v) => top + (hi - Math.log(v)) / Math.max(1e-9, hi - lo) * (mid - top)
      if (r.phases && r.phases.phases) {                  // 底色：牛市、熊市（震荡不涂）
        const idx = (d) => { let a = 0, b = n - 1; while (a < b) { const m = (a + b) >> 1; if (r.dates[m] < d) a = m + 1; else b = m } return a }
        r.phases.phases.forEach((p) => {
          if (p.kind === 'range') return
          g.fillStyle = col(p.kind === 'bull' ? '--rise-bg' : '--fall-bg', 'rgba(0,0,0,0.04)')
          const a = x(idx(p.from)), b = x(idx(p.to))
          g.fillRect(a, top - 8, Math.max(1, b - a), mid - top + 8)
        })
      }
      g.strokeStyle = col('--chart-grid', '#eee'); g.fillStyle = col('--text-3', '#888'); g.font = '11px sans-serif'
      for (let k = 0; k <= 4; k++) { const l = lo + (hi - lo) * k / 4, yy = y(Math.exp(l)); g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke(); g.fillText((Math.exp(l) / r.equity[0]).toFixed(2), W - padR + 6, yy + 4) }
      series.forEach((s) => {
        g.strokeStyle = s.c; g.lineWidth = s.w; g.beginPath(); let on = false
        for (let i = 0; i < n; i += step) { const v = s.v[i]; if (!(v > 0)) { on = false; continue } if (!on) { g.moveTo(x(i), y(v)); on = true } else g.lineTo(x(i), y(v)) }
        g.stroke()
      })
      // 回撤
      const dd = r.drawdown, dmin = Math.min.apply(null, dd.filter((v, i) => i % step === 0).concat([-0.01]))
      g.fillStyle = col('--fall', '#2e7d32'); g.globalAlpha = 0.35; g.beginPath(); g.moveTo(x(0), mid + 12)
      for (let i = 0; i < n; i += step) g.lineTo(x(i), mid + 12 + dd[i] / dmin * (bot - mid - 12))
      g.lineTo(x(n - 1), mid + 12); g.closePath(); g.fill(); g.globalAlpha = 1
      g.fillStyle = col('--text-3', '#888'); g.fillText('回撤 ' + (dmin * 100).toFixed(0) + '%', W - padR + 6, bot)
      // 年份
      g.textAlign = 'center'
      let prev = 0
      for (let i = 0; i < n; i++) { const yr = Math.floor(r.dates[i] / 10000); if (yr !== prev) { if (prev && x(i) - (g._lx || -99) > 36) { g.fillText(String(yr), x(i), H - 2); g._lx = x(i) } prev = yr } }
      g._lx = -99; g.textAlign = 'left'
      el.setAttribute('data-drawn', '1')
    }
    draw()
    window.addEventListener('resize', draw)
    return () => window.removeEventListener('resize', draw)
  }, [r])
  return <div><canvas ref={ref} class="bt-curve" data-bt-curve style={{ width: '100%' }} />
    <div class="row wrap hs-3 small"><span class="legend"><i style={{ background: 'var(--series-1)' }} />策略</span>
      {Object.keys(r.bench || {}).map((k, i) => <span class="legend"><i style={{ background: i % 2 ? 'var(--ma-2)' : 'var(--ma-1)' }} />{k}</span>)}
      {r.phases && <span class="legend"><i style={{ background: 'var(--rise-bg)' }} />牛市</span>}
      {r.phases && <span class="legend"><i style={{ background: 'var(--fall-bg)' }} />熊市</span>}
      <span class="muted">纵轴是净值倍数（对数刻度）</span></div></div>
}

function Monthly({ rows }) {
  const by = {}
  rows.forEach((m) => { const y = Math.floor(m.period / 100), mo = m.period % 100; (by[y] = by[y] || {})[mo] = m.return })
  const years = Object.keys(by).sort()
  return <div class="tbl-wrap"><table class="tbl bt-month"><thead><tr><th>年</th>{[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12].map((m) => <th class="num">{m}月</th>)}</tr></thead>
    <tbody>{years.map((y) => <tr><td class="tnum">{y}</td>{[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12].map((m) => {
      const v = by[y][m]
      return <td class={'num ' + tone(v)} style={v == null ? null : { background: 'rgba(' + (v > 0 ? '201,31,55,' : '11,132,87,') + Math.min(0.35, Math.abs(v) * 2) + ')' }}>{v == null ? '' : (v * 100).toFixed(1)}</td>
    })}</tr>)}</tbody></table></div>
}

// 分阶段表现、三类汇总、压力区间、风格暴露（10.8）
export function PhaseReport({ r }) {
  const ph = r.phases
  if (!ph) return null
  const st = r.style || {}
  const kinds = ['bull', 'bear', 'range']
  return (
    <div class="vs-4" data-bt-phases>
      <Card title="牛市、熊市、震荡三类汇总" extra={<span class="small muted">{ph.version ? '市场阶段表第 ' + ph.version + ' 版' : '市场阶段表（按规则现算）'} · 基准 {ph.bench_name}</span>}>
        <div class="grid cols-3 bt-kinds" data-bt-kinds>{kinds.map((k) => {
          const v = ph.kinds[k]
          return <div class="bt-tile"><div class="label"><Tag tone={KIND[k][1]}>{KIND[k][0]}</Tag> {v ? v.phases + ' 段 · ' + v.days + ' 个交易日' : '回测区间里没有'}</div>
            {v && <div class="row hs-3" style={{ marginTop: 6, alignItems: 'baseline' }}><span class={'value tnum ' + tone(v.return)}>{pct(v.return)}</span>
              <span class="small">年化 <b class={tone(v.annual)}>{pct(v.annual)}</b></span>
              <span class="small">超额 <b class={tone(v.excess)}>{pct(v.excess)}</b></span>
              <span class="small muted">跑赢基准 {v.win_phases}/{v.phases} 段</span></div>}</div>
        })}</div>
        {ph.only_one && <div class="notice warning small" style={{ marginTop: 10 }}>只在{KIND[ph.making[0]][0]}里赚钱，换一种行情可能就不灵了。</div>}
      </Card>
      <Card title="分阶段表现" flush>
        <div class="tbl-wrap"><table class="tbl" data-bt-phase-table><thead><tr><th>阶段</th><th>区间</th><th>风格</th><th class="num">上证</th><th class="num">策略</th>
          <th class="num">{ph.bench_name}</th><th class="num">超额</th><th class="num">最大回撤</th><th class="num">卖出笔数</th><th>说明</th></tr></thead>
          <tbody>{ph.phases.map((p) => <tr>
            <td><Tag tone={KIND[p.kind][1]}>{KIND[p.kind][0]}</Tag></td>
            <td class="tnum small">{ymd(p.from)} ～ {ymd(p.to)}{p.ongoing ? '（进行中）' : ''}</td>
            <td class="small">{STYLE[p.style] || ''}</td>
            <td class={'num ' + tone(p.index_return)}>{pct(p.index_return)}</td>
            <td class={'num ' + tone(p.return)}>{pct(p.return)}</td><td class={'num ' + tone(p.bench)}>{pct(p.bench)}</td>
            <td class={'num ' + tone(p.excess)}>{pct(p.excess)}</td><td class="num fall">{pct(p.max_drawdown)}</td><td class="num">{p.trades}</td>
            <td class="small muted">{p.covered === 'part' ? '只覆盖了一部分' + (p.note ? '；' : '') : ''}{p.note}</td></tr>)}</tbody></table></div>
        <div class="small muted" style={{ padding: '8px 12px' }}>阶段按上证指数划分：从阶段低点涨 20% 以上记为牛市、从阶段高点跌 20% 以上记为熊市，起点附近来回磨的记为震荡；风格比较沪深 300 和中证 1000 的涨跌。</div>
      </Card>
      <div class="grid cols-2">
        <Card title="压力区间" flush>
          <table class="tbl" data-bt-stress><thead><tr><th>区间</th><th class="num">策略</th><th class="num">{ph.bench_name}</th><th class="num">最大回撤</th></tr></thead>
            <tbody>{ph.stress.map((x) => <tr><td><div>{x.name}</div><div class="small muted tnum">{ymd(x.start)} ～ {ymd(x.end)}</div></td>
              {x.covered === 'none' ? <td colSpan={3} class="small muted">不在回测区间里</td> : [
                <td class={'num ' + tone(x.return)}>{pct(x.return)}{x.covered === 'part' ? <div class="small muted">部分</div> : null}</td>,
                <td class={'num ' + tone(x.bench)}>{pct(x.bench)}</td>, <td class="num fall">{pct(x.max_drawdown)}</td>]}</tr>)}</tbody></table>
        </Card>
        <Card title="风格暴露" data-bt-style>
          {!st.hold_days ? <Empty title="没有持仓" /> : <div class="vs-3">
            <div class="row hs-3 wrap" style={{ alignItems: 'baseline' }}>
              <span class="small">持仓平均市值分位</span><b class="tnum" style={{ fontSize: 18 }}>{st.cap_pct == null ? '--' : (st.cap_pct * 100).toFixed(0) + '%'}</b>
              <span class="small muted">（0% 是全市场最小、100% 是最大）</span>
              {st.small && <Tag tone="warning">依赖小盘</Tag>}</div>
            <div class="vs-1">
              <div class="row hs-2 small"><span>行业集中度（按持有天数）</span>{st.one_industry && <Tag tone="warning">依赖单一行业</Tag>}
                <span class="muted">共 {st.industry_count} 个行业</span></div>
              {st.industries.map((x) => <div class="bt-bar small"><span class="name">{x.name}</span><span class="track"><i style={{ width: (x.share * 100).toFixed(1) + '%' }} /></span>
                <span class="tnum">{(x.share * 100).toFixed(1)}%</span></div>)}
            </div>
          </div>}
        </Card>
      </div>
    </div>
  )
}

export function BacktestResult({ run }) {
  const [page, setPage] = useState(0)
  const r = run.result
  if (!r) return null
  const s = r.summary
  const trades = r.trades.slice().reverse()
  const per = 50
  const tiles = [['总收益', pct(s.total_return), tone(s.total_return)], ['年化', pct(s.annual_return), tone(s.annual_return)], ['最大回撤', pct(s.max_drawdown), 'fall'],
    ['夏普', n2(s.sharpe)], ['胜率', s.win_rate == null ? '--' : (s.win_rate * 100).toFixed(1) + '%'], ['盈亏比', n2(s.pl_ratio)],
    ['换手率（每年）', s.turnover == null ? '--' : n2(s.turnover, 1) + ' 倍'], ['平均持有', s.avg_hold_days == null ? '--' : n2(s.avg_hold_days, 1) + ' 天'], ['交易笔数', String(s.trades)]]
  Object.keys(r.bench_return || {}).forEach((k) => tiles.push([k + '（同期）', pct(r.bench_return[k]), tone(r.bench_return[k])]))
  return (
    <div class="vs-4" data-bt-result>
      {r.phases && !r.phases.coverage.ok && <div class="notice warning bt-cover" data-bt-cover>
        <b>本次回测未覆盖完整牛熊周期，结果代表性不足。</b>
        <span class="small">{r.phases.coverage.effective_start ? '从第一次出现买入信号（' + ymd(r.phases.coverage.effective_start) + '）算起，' : '整个区间都没出现买入信号，'}
          {r.phases.coverage.bull ? '' : '没有一轮完整的牛市'}{!r.phases.coverage.bull && !r.phases.coverage.bear ? '，也' : ''}{r.phases.coverage.bear ? '' : '没有一轮完整的熊市'}。</span></div>}
      <div class="small muted">区间 {ymd(s.start)} ～ {ymd(s.end)} · {s.days} 个交易日 · 股票范围 {run.params.scope_label || '全 A'}（{r.symbols_total} 只）· 初始资金 {n2(run.params.cash, 0)} 元 ·
        策略第 {run.version} 版{r.phases && r.phases.version ? ' · 阶段表第 ' + r.phases.version + ' 版' : ''} · 用时 {r.seconds.total} 秒</div>
      {r.approx && r.approx.length > 0 && <div class="small bt-approx" data-bt-approx><span class="muted">用到的近似数据：</span>{r.approx.join('；')}。</div>}
      <div class="grid cols-4 bt-tiles">{tiles.map((t) => <div class="bt-tile"><div class="label">{t[0]}</div><div class={'value tnum ' + (t[2] || '')}>{t[1]}</div></div>)}</div>
      <Card title="收益曲线"><Curve r={r} /></Card>
      <PhaseReport r={r} />
      <div class="grid cols-2">
        <Card title="逐年收益" flush><table class="tbl" data-bt-yearly><thead><tr><th>年</th><th class="num">策略</th>{Object.keys(r.bench).map((k) => <th class="num">{k}</th>)}</tr></thead>
          <tbody>{r.yearly.map((y) => <tr><td class="tnum">{y.period}</td><td class={'num ' + tone(y.return)}>{pct(y.return)}</td>{Object.keys(r.bench).map((k) => <td class={'num ' + tone(y[k])}>{pct(y[k])}</td>)}</tr>)}</tbody></table></Card>
        <Card title="分段独立回测（每年从同一笔资金重新起步）" flush>{r.segments && r.segments.length ? <table class="tbl" data-bt-segments><thead><tr><th>年</th><th class="num">收益</th><th class="num">最大回撤</th><th class="num">卖出笔数</th></tr></thead>
          <tbody>{r.segments.map((x) => <tr><td class="tnum">{x.year}</td><td class={'num ' + tone(x.return)}>{pct(x.return)}</td><td class="num fall">{pct(x.max_drawdown)}</td><td class="num">{x.trades}</td></tr>)}</tbody></table> : <Empty title="没有分段结果" />}
          <div class="small muted" style={{ padding: '8px 12px' }}>{r.segments ? '赚钱的年份 ' + r.segments.filter((x) => x.return > 0).length + ' / ' + r.segments.length + '：看策略是不是只在某一段行情里有效。' : ''}</div></Card>
      </div>
      {r.random && <Card title="随机对照">
        <div class="small" data-bt-random>同样的股票范围、同样的持仓数和卖出规则，每天随机挑股票跑了 {r.random.runs.length} 遍：收益中位数 <b class={tone(r.random.median_return)}>{pct(r.random.median_return)}</b>，
          策略 {r.random.beats_random ? <Tag tone="success">好于随机</Tag> : <Tag tone="warning">没有好于随机</Tag>}
          <span class="muted">（{r.random.runs.map((x) => pct(x.total_return)).join('、')}）</span></div></Card>}
      <Card title="逐月收益（%）" flush><Monthly rows={r.monthly} /></Card>
      <Card title={'交易明细（' + r.trades_total + ' 笔' + (r.trades_total > r.trades.length ? '，列出最近 ' + r.trades.length + ' 笔' : '') + '）'} flush>
        <div class="tbl-wrap"><table class="tbl" data-bt-trades><thead><tr><th>代码</th><th>买入</th><th class="num">买价</th><th>卖出</th><th class="num">卖价</th><th class="num">收益</th><th class="num">持有</th><th>原因</th></tr></thead>
          <tbody>{trades.slice(page * per, page * per + per).map((t) => <tr>
            <td class="tnum"><StockLink s={t.symbol} n={t.symbol.slice(2)} /></td>
            <td class="tnum small">{ymd(t.buy_date)}</td><td class="num">{n2(t.buy_px)}</td><td class="tnum small">{ymd(t.sell_date)}</td><td class="num">{n2(t.sell_px)}</td>
            <td class={'num ' + tone(t.pnl_pct)}>{t.pnl_pct == null ? '--' : (t.pnl_pct > 0 ? '+' : '') + t.pnl_pct + '%'}</td>
            <td class="num">{t.hold_days == null ? '--' : t.hold_days + ' 天'}</td><td class="small">{REASON[t.reason] || t.reason}</td></tr>)}</tbody></table></div>
        {trades.length > per && <div class="row hs-2 small" style={{ padding: 8 }}><Button size="sm" disabled={!page} onClick={() => setPage(page - 1)}>上一页</Button>
          <span>{page + 1} / {Math.ceil(trades.length / per)}</span><Button size="sm" disabled={(page + 1) * per >= trades.length} onClick={() => setPage(page + 1)}>下一页</Button></div>}
      </Card>
      <Card title="回测局限与风险提示">
        <ul class="small bt-notes" data-bt-notes>
          <li>回测是用历史数据按规则模拟的结果，不代表未来收益，不构成投资建议。</li>
          {r.engine ? <li>成交按「每个交易日先卖后买、当天成交」模拟（开源版没有 14:30 的价格，按当天收盘价成交），含佣金、印花税（按当时税率）和滑点；涨停买不进、跌停或停牌卖不出。实际成交可能更差。</li>
            : <li>这份是旧口径的回测（收盘出信号、第二天开盘价成交，2026-11-29 以前算的）；重新回测按现在的口径（14:30 定价、当天先卖后买）。</li>}
          <li>信号按「当时那一刻」能看到的数据算（价格按时点后复权），不偷看之后的数据。</li>
          {r.notes.map((n) => <li>{n}</li>)}
        </ul>
      </Card>
    </div>
  )
}

// 策略编辑页里的回测卡片：开始回测、历史记录、看结果
export function BacktestPanel({ strategy }) {
  const [list, setList] = useState(null)
  const [form, setForm] = useState({ start: '', end: '', cash: 1000000 })
  const [cur, setCur] = useState(null)
  const [busy, setBusy] = useState(false)
  const timer = useRef(0)
  const load = () => authApi.get('/api/v1/backtests?strategy_id=' + strategy.id).then(setList).catch(() => setList({ items: [] }))
  useEffect(() => { load(); return () => clearTimeout(timer.current) }, [strategy.id])
  const open = (id) => {
    clearTimeout(timer.current)
    authApi.get('/api/v1/backtests/' + id).then((r) => {
      setCur(r)
      if (r.status === 'running' || r.status === 'queued') timer.current = setTimeout(() => open(id), 2000)
      else load()
    }).catch((e) => toast(e.message))
  }
  const go = () => {
    setBusy(true)
    authApi.post('/api/v1/backtests', { strategy_id: strategy.id, start: form.start || null, end: form.end || null, cash: Number(form.cash) })
      .then((r) => { toast('开始回测'); load(); open(r.id) })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const set = (k) => (e) => setForm(Object.assign({}, form, { [k]: e.currentTarget.value }))
  return (
    <Card title="回测" data-bt-panel extra={<span class="small muted">用保存好的第 {strategy.version} 版；在这台电脑上算，结果只给自己看</span>}>
      <div class="row wrap hs-3">
        <span class="small">开始 <Input type="date" value={form.start} onInput={set('start')} data-bt-start /></span>
        <span class="small">结束 <Input type="date" value={form.end} onInput={set('end')} /></span>
        <span class="small">初始资金 <Input type="number" value={form.cash} style={{ width: 120 }} onInput={set('cash')} /> 元</span>
        <Button kind="primary" disabled={busy || (cur && cur.status === 'running')} onClick={go} data-bt-run>开始回测</Button>
        <span class="small muted">不填日期就是从数据起点到最近一个交易日；同一时间只跑一个回测</span>
      </div>
      {list && list.items.length > 0 && <table class="tbl bt-runs" data-bt-runs style={{ marginTop: 12 }}><thead><tr><th>时间</th><th>版本</th><th>区间</th><th class="num">总收益</th><th class="num">最大回撤</th><th>状态</th></tr></thead>
        <tbody>{list.items.map((x) => <tr class={'clickable' + (cur && cur.id === x.id ? ' on' : '')} data-bt-run-row={x.id} onClick={() => open(x.id)}>
          <td class="tnum small">{x.created_at.slice(5, 16).replace('T', ' ')}</td><td class="tnum">{x.version}</td>
          <td class="tnum small">{x.summary ? ymd(x.summary.start) + ' ～ ' + ymd(x.summary.end) : (x.params.start || '2005') + ' ～'}</td>
          <td class={'num ' + tone(x.summary && x.summary.total_return)}>{x.summary ? pct(x.summary.total_return) : '--'}</td>
          <td class="num">{x.summary ? pct(x.summary.max_drawdown) : '--'}</td>
          <td>{x.status === 'done' ? <Tag tone="success">完成</Tag> : x.status === 'failed' ? <Tag tone="warning" title={x.error}>失败</Tag> : <Tag>计算中</Tag>}</td></tr>)}</tbody></table>}
      {cur && <div style={{ marginTop: 16 }} data-bt-current>{cur.status === 'running' || cur.status === 'queued' ? <div class="small muted"><Skeleton height={160} />全市场全历史一般要半分钟到几分钟（看电脑快慢）…</div>
        : cur.status === 'failed' ? <div class="err-text small" data-bt-error>回测没算成：{cur.error}</div> : <BacktestResult run={cur} />}</div>}
    </Card>
  )
}
