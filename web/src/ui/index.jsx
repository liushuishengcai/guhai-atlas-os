// 股海星图组件库（需求文档 8.4）。插件页面必须用这些组件（随插件 SDK 打包）。
import { createPortal } from 'preact/compat'
import { useContext, useEffect, useMemo, useRef, useState } from 'preact/hooks'
import { createContext, render } from 'preact'
export { Markdown } from './markdown.jsx'

// ---------------------------------------------------------------- 图标（内联 SVG，无字体文件）
const P = {
  home: 'M3 10.5 12 3l9 7.5V21h-6v-6H9v6H3z',
  chart: 'M4 20V4m0 16h16M8 16v-5m4 5V8m4 8v-3',
  wallet: 'M3 7h15a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3zm0 0 2-3h11v3m1 7h1',
  star: 'm12 3 2.6 5.6 6.1.7-4.5 4.2 1.2 6L12 16.6 6.6 19.5l1.2-6L3.3 9.3l6.1-.7z',
  grid: 'M4 4h7v7H4zm9 0h7v7h-7zM4 13h7v7H4zm9 0h7v7h-7z',
  user: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm-8 9a8 8 0 0 1 16 0',
  bell: 'M6 16V11a6 6 0 1 1 12 0v5l2 2H4zm4 4h4',
  chev: 'M9 6l6 6-6 6',
  coin: 'M12 21.5a9.5 9.5 0 1 0 0-19 9.5 9.5 0 0 0 0 19zM8.6 7.2 12 11.6l3.4-4.4M12 11.6v5.6M9 12.4h6M9 15h6',
  help: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9.6 9.2a2.5 2.5 0 1 1 3.4 2.3c-.6.3-1 .8-1 1.5v.5M12 16.8v.2',
  chat: 'M9.5 4.5c3.6 0 6.5 2.4 6.5 5.4s-2.9 5.4-6.5 5.4c-.9 0-1.8-.2-2.6-.5L4 15.6l.8-2.3C3.7 12.4 3 11.2 3 9.9 3 6.9 5.9 4.5 9.5 4.5zM15.8 9.2c2.9.5 5.2 2.6 5.2 5.2 0 1.2-.5 2.3-1.4 3.2l.7 2.1-2.6-.7c-.8.3-1.7.5-2.6.5-2.6 0-4.8-1.3-5.7-3.2',
  calendar: 'M4 6h16v14H4zM8 3v4M16 3v4M4 10h16',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zm9 3-4.3-4.3',
  plug: 'M9 3v5m6-5v5M6 8h12v3a6 6 0 0 1-12 0zm6 9v4',
  crown: 'm3 8 4.5 4L12 5l4.5 7L21 8l-2 11H5z',
  code: 'm9 8-5 4 5 4m6-8 5 4-5 4',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h1m-1 6h1m-1 6h1',
  pulse: 'M3 12h4l3-8 4 16 3-8h4',
  menu: 'M4 6h16M4 12h16M4 18h16',
  expand: 'M4 9V4h5M20 9V4h-5M4 15v5h5m11-5v5h-5',
  shrink: 'M9 4v5H4m11-5v5h5M9 20v-5H4m11 5v-5h5',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  plus: 'M12 5v14M5 12h14',
  lock: 'M6 11h12v10H6zm2 0V8a4 4 0 0 1 8 0v3',
  alert: 'M12 3 2 21h20zm0 6v5m0 3v.5',
  check: 'm5 12 4 4 10-10',
  x: 'm6 6 12 12M18 6 6 18',
  sun: 'M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10zm0-15v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4m0-14.2-1.4 1.4M6.3 17.7l-1.4 1.4',
  moon: 'M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z',
  flame: 'M12 3c1 3 5 5.5 5 10a5 5 0 0 1-10 0c0-2 1-3.5 2-4.5 0 2 1 3 2 3 0-3-1-5.5 1-8.5z',
  news: 'M5 5h11v14H6a2 2 0 0 1-2-2V8m12-3h3v12a2 2 0 0 1-2 2M8 9h5m-5 4h5m-5 4h3',
  doc: 'M6 3h8l5 5v13H6zm8 0v5h5M9 13h7m-7 4h7',
  book: 'M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zm0 0v16M8 7h7',
  globe: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3 12h18M12 3c2.5 2.6 3.5 5.6 3.5 9s-1 6.4-3.5 9c-2.5-2.6-3.5-5.6-3.5-9S9.5 5.6 12 3z',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1m2 5.4a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
  target: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zm0-4a5 5 0 1 0 0-10 5 5 0 0 0 0 10zm0-4a1 1 0 1 0 0-2 1 1 0 0 0 0 2z',
  flow: 'M4 7h11l-3-3m8 13H9l3 3',
  briefcase: 'M4 8h16v11H4zm5 0V5h6v3M4 13h16',
}
export function Icon({ name, size }) {
  return (
    <svg width={size || 18} height={size || 18} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d={P[name] || P.list} /></svg>
  )
}

export function Logo({ size }) {
  return (
    <svg class="logo" width={size || 26} height={size || 26} viewBox="0 0 64 64" aria-label="股海星图">
      <rect width="64" height="64" rx="14" fill="var(--brand)" />
      <path d="M12 46 25 30l10 8 17-20" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round" stroke-linejoin="round" />
      <circle cx="25" cy="30" r="4.5" fill="#fff" /><circle cx="35" cy="38" r="4.5" fill="#fff" /><circle cx="52" cy="18" r="5.5" fill="#ffd5da" />
    </svg>
  )
}

// ---------------------------------------------------------------- 基础
export const Button = ({ kind, size, block, icon, children, ...rest }) => (
  <button type="button" class={['btn', kind, size, block && 'block', icon && !children && 'icon'].filter(Boolean).join(' ')} {...rest}>
    {icon && <Icon name={icon} size={16} />}{children && <span>{children}</span>}
  </button>
)
export const Tag = ({ tone, children, outline }) => <span class={['tag', tone, outline && 'outline'].filter(Boolean).join(' ')}>{children}</span>
export const Badge = ({ children }) => <span class="badge">{children}</span>
// tone：按内容的角色上底色（设计规范 3.2）——primary 结论（每页最多一张）、info 数据与事实、calm 方向与计划、
// warn 风险与提醒、ai AI 研判、muted 原则与说明、quiet 次要（无底无阴影）。
// scroll：内容超长时固定卡片高度、在卡片里滚动——'fit'（跟窗口高度，整卡留在一屏）、'half'（半屏）或像素数。
// scrollOffset：fit 时从窗口高度里减掉多少像素（默认 250：顶栏 + 页头 + 卡片头）；卡片头下面还有页签、筛选时调大。
export const TONES = ['primary', 'info', 'calm', 'warn', 'ai', 'muted', 'quiet']
export const Card = ({ title, sub, extra, flush, tone, scroll, scrollOffset, children, class: cls, ...rest }) => (
  <section class={'card' + (flush ? ' flush' : '') + (tone && TONES.indexOf(tone) >= 0 ? ' tone-' + tone : '') + (cls ? ' ' + cls : '')} {...rest}>
    {(title || extra) && <div class="card-h"><h3>{title}{sub ? <span class="card-sub">{sub}</span> : null}</h3><div class="row hs-2">{extra}</div></div>}
    {scroll ? <ScrollBox height={scroll} offset={scrollOffset}>{children}</ScrollBox> : children}
  </section>
)
// 固定高度、在框里滚动（长列表、信息流、长表格）。height：'fit' | 'half' | 像素数；offset：fit 时从窗口高度里减掉的像素（默认 250）
export const ScrollBox = ({ height, offset, children, class: cls, ...rest }) => {
  const h0 = height == null ? 'fit' : height
  const named = h0 === 'fit' ? ' fit' : h0 === 'half' ? ' fit-half' : ''
  const style = named ? (h0 === 'fit' && offset ? { '--fit-offset': offset + 'px' } : undefined) : { maxHeight: typeof h0 === 'number' ? h0 + 'px' : h0 }
  return <div class={'scroll-box' + named + (cls ? ' ' + cls : '')} style={style} {...rest}>{children}</div>
}
// 卡片里的小块提示（同一套底色）：<Callout tone="warn" title="收手条件">…</Callout>
export const Callout = ({ tone, title, children, class: cls, ...rest }) => (
  <div class={'callout' + (tone && TONES.indexOf(tone) >= 0 ? ' tone-' + tone : '') + (cls ? ' ' + cls : '')} {...rest}>
    {title ? <div class="callout-t">{title}</div> : null}{children}
  </div>
)
// 页头：所属板块（左侧色条）+ 页面标题 + 一行状态 + 右侧操作。插件页由平台外壳自动加，插件用 ctx.header({ sub, extra }) 填状态和操作
export const PageHeader = ({ domain, label, title, sub, extra }) => (
  <div class="page-head" data-page-head>
    <div class="grow" style={{ minWidth: 0 }}>
      {label ? <div class={'sec-label dom-' + (domain || 'me')}><i />{label}</div> : null}
      <h1>{title}</h1>
      {sub ? <div class="sub">{sub}</div> : null}
    </div>
    {extra ? <div class="row wrap hs-2 page-head-x">{extra}</div> : null}
  </div>
)
// 区块：一页里的大分区（标题 20/700，区块之间留 32）。id 给页内目录跳转用
export const Section = ({ title, sub, extra, children, id, class: cls, ...rest }) => (
  <section class={'sect' + (cls ? ' ' + cls : '')} id={id} {...rest}>
    {(title || extra) && <div class="sect-h"><div style={{ minWidth: 0 }}><h2>{title}</h2>{sub ? <div class="sect-sub">{sub}</div> : null}</div>{extra ? <div class="row wrap hs-2">{extra}</div> : null}</div>}
    {children}
  </section>
)
export const Stat = ({ label, value, sub, tone }) => (
  <div class="stat"><div class="label">{label}</div><div class={'value ' + (tone || '')}>{value}</div>{sub && <div class="sub">{sub}</div>}</div>
)

// ---------------------------------------------------------------- 价格与涨跌
const fmt = (v, d) => (v == null || isNaN(v) ? '--' : Number(v).toFixed(d == null ? 2 : d))
export const tone = (chg) => (chg == null ? '' : chg > 0 ? 'rise' : chg < 0 ? 'fall' : 'flat')

export function Price({ value, prev, digits }) {
  const [flash, setFlash] = useState('')
  const last = useRef(value)
  useEffect(() => {
    if (last.current != null && value != null && value !== last.current) {
      setFlash(value > last.current ? 'flash-rise' : 'flash-fall')
      const t = setTimeout(() => setFlash(''), 650)
      last.current = value
      return () => clearTimeout(t)
    }
    last.current = value
  }, [value])
  return <span class={['num', tone(prev == null ? null : value - prev), flash].join(' ')}>{fmt(value, digits)}</span>
}

export function Change({ pct, value, digits }) {
  const v = pct != null ? pct : value
  const s = v == null ? '--' : (v > 0 ? '+' : '') + fmt(v, digits) + (pct != null ? '%' : '')
  return <span class={'num ' + tone(v)}>{s}</span>
}

export function Sparkline({ data, width, height, area }) {
  const w = width || 96, h = height || 28
  if (!data || data.length < 2) return <svg width={w} height={h} />
  const lo = Math.min.apply(null, data), hi = Math.max.apply(null, data), r = hi - lo || 1
  const pts = data.map((v, i) => [(i / (data.length - 1)) * w, h - 2 - ((v - lo) / r) * (h - 4)])
  const d = 'M' + pts.map((p) => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join('L')
  const color = data[data.length - 1] >= data[0] ? 'var(--rise)' : 'var(--fall)'
  return (
    <svg width={w} height={h} viewBox={'0 0 ' + w + ' ' + h} aria-hidden="true">
      {area && <path d={d + 'L' + w + ',' + h + 'L0,' + h + 'Z'} fill={color} opacity="0.1" />}
      <path d={d} fill="none" stroke={color} stroke-width="1.5" stroke-linejoin="round" />
    </svg>
  )
}

// ---------------------------------------------------------------- 表单
export const Field = ({ label, hint, error, children }) => (
  <div class="field">{label && <label>{label}</label>}{children}{error ? <div class="err">{error}</div> : hint && <div class="hint">{hint}</div>}</div>
)
export const Input = ({ invalid, ...rest }) => <input class={'input' + (invalid ? ' invalid' : '')} {...rest} />
export const Select = ({ options, ...rest }) => (
  // 选项可以是字符串，也可以是 { value, label }（value 可以是空字符串，表示「全部」）
  <select class="select" {...rest}>{options.map((o) => (typeof o === 'object' ? <option value={o.value}>{o.label}</option> : <option value={o}>{o}</option>))}</select>
)
export const Switch = ({ checked, onChange, label }) => (
  <label class="row hs-2"><span class="switch"><input type="checkbox" checked={checked} onChange={(e) => onChange && onChange(e.currentTarget.checked)} /><span /></span>{label && <span>{label}</span>}</label>
)
export function Segmented({ value, options, onChange }) {
  return (
    <div class="seg" role="radiogroup">
      {options.map((o) => (
        <button type="button" role="radio" aria-checked={value === o.value} class={value === o.value ? 'on' : ''} onClick={() => onChange(o.value)}>
          {o.label}{o.dot ? <i class="red-dot" data-red-dot aria-label="有待审核" /> : null}
        </button>
      ))}
    </div>
  )
}
export function Tabs({ value, items, onChange }) {
  return (
    <div class="tabs" role="tablist">
      {items.map((t) => (
        <button type="button" role="tab" class={value === t.value ? 'on' : ''} onClick={() => onChange(t.value)}>
          {t.label}{t.dot ? <i class="red-dot" data-red-dot aria-label="有待审核" /> : null}
        </button>
      ))}
    </div>
  )
}
// 中文日期选择（浏览器原生日期框跟系统语言走，英文系统会显示 mm/dd/yyyy）：显示「2026年11月26日 周四」，点开是中文月历。
// value / min / max 都是 YYYY-MM-DD；onChange(新日期)；disabledDay(YYYY-MM-DD) 返回 true 的日子不能选（例如周末）。
const WEEK = '日一二三四五六'
const p2 = (n) => (n < 10 ? '0' : '') + n
const ymd = (y, m, d) => y + '-' + p2(m) + '-' + p2(d)
export function fmtDateCN(v, withWeek) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v || '')
  if (!m) return ''
  const s = Number(m[1]) + '年' + Number(m[2]) + '月' + Number(m[3]) + '日'
  return withWeek === false ? s : s + ' 周' + WEEK.charAt(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay())
}
export function DateInput({ value, onChange, min, max, disabledDay, placeholder, ...rest }) {
  const [open, setOpen] = useState(false)
  const init = /^\d{4}-\d{2}/.test(value || '') ? value : (max || new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10))
  const [ym, setYm] = useState([+init.slice(0, 4), +init.slice(5, 7)])
  const box = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    if (/^\d{4}-\d{2}/.test(value || '')) setYm([+value.slice(0, 4), +value.slice(5, 7)])
    const off = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false) }
    const esc = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', off)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', off); document.removeEventListener('keydown', esc) }
  }, [open])
  const y = ym[0], m = ym[1]
  const first = new Date(Date.UTC(y, m - 1, 1)).getUTCDay()            // 这个月 1 号是周几（周一排第一列）
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate()
  const cells = []
  for (let i = 0; i < (first + 6) % 7; i++) cells.push(null)
  for (let d = 1; d <= days; d++) cells.push(ymd(y, m, d))
  const today = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
  const off = (d) => (min && d < min) || (max && d > max) || (disabledDay && disabledDay(d))
  const shift = (k) => { const t = new Date(Date.UTC(y, m - 1 + k, 1)); setYm([t.getUTCFullYear(), t.getUTCMonth() + 1]) }
  const nextOff = max && ymd(y, m, 1) >= max.slice(0, 8) + '01'
  const prevOff = min && ymd(y, m, 1) <= min.slice(0, 8) + '01'
  return (
    <span class="date-in" ref={box}>
      <button type="button" class="input date-in-btn tnum" aria-haspopup="dialog" aria-expanded={open ? 'true' : 'false'} onClick={() => setOpen(!open)} {...rest}>
        <span class={value ? '' : 'muted'}>{value ? fmtDateCN(value) : (placeholder || '选择日期')}</span><Icon name="calendar" size={16} />
      </button>
      {open && <div class="date-pop" role="dialog" aria-label="选择日期">
        <div class="date-pop-h">
          <button type="button" class="btn ghost sm" onClick={() => shift(-1)} disabled={prevOff} aria-label="上个月">‹</button>
          <b class="tnum">{y + '年' + m + '月'}</b>
          <button type="button" class="btn ghost sm" onClick={() => shift(1)} disabled={nextOff} aria-label="下个月">›</button>
        </div>
        <div class="date-grid">
          {'一二三四五六日'.split('').map((w) => <span class="date-wk">{w}</span>)}
          {cells.map((d) => (d ? <button type="button" disabled={off(d)} data-day={d}
            class={'date-d tnum' + (d === value ? ' on' : '') + (d === today ? ' today' : '')}
            onClick={() => { setOpen(false); if (onChange) onChange(d) }}>{+d.slice(8)}</button> : <span />))}
        </div>
        {!off(today) && today !== value ? <div class="date-pop-f"><a href="javascript:void 0" onClick={() => { setOpen(false); if (onChange) onChange(today) }}>今天</a></div> : null}
      </div>}
    </span>
  )
}
export function Steps({ items, current }) {
  return (
    <div class="steps">
      {items.map((s, i) => (
        <div class={'st ' + (i < current ? 'done' : i === current ? 'cur' : '')}>
          <i>{i < current ? '✓' : i + 1}</i><span>{s}</span>{i < items.length - 1 && <span class="ln" />}
        </div>
      ))}
    </div>
  )
}
export const Progress = ({ value }) => <div class="bar"><span style={{ width: Math.max(0, Math.min(100, value)) + '%' }} /></div>

// ---------------------------------------------------------------- 状态：骨架、空、错误、过期
export const Skeleton = ({ width, height, style }) => <div class="skel" style={Object.assign({ width: width || '100%', height: height || 14 }, style)} />
export const Empty = ({ title, action, children }) => (
  <div class="state"><div class="ico"><Icon name="doc" size={20} /></div><div class="bold">{title || '暂无数据'}</div>{children && <div class="small muted">{children}</div>}{action}</div>
)
// 去掉服务端拼进去的内部代码：「[not_ready] 还没有报告…… ()」→「还没有报告……」
export const cleanMessage = (m) => String(m || '').replace(/^\[[a-z_]+\]\s*/i, '').replace(/\s*\(\s*\)\s*$/, '').trim()
const WAIT_CODES = { not_ready: 1, no_data: 1, empty: 1 }
export function ErrorState({ error, onRetry }) {
  const e = error || {}
  const msg = cleanMessage(e.message)
  if (WAIT_CODES[e.code]) {                       // 数据还没生成：不是出错，用中性的等待状态
    return (
      <div class="state wait" data-state="wait">
        <div class="ico">◷</div>
        <div class="bold">{msg || '数据还没生成'}</div>
        {e.recoverAt ? <div class="small muted">预计 {e.recoverAt} 生成</div> : null}
        {onRetry && <Button onClick={onRetry}>刷新</Button>}
      </div>
    )
  }
  return (
    <div class="state error" role="alert">
      <div class="ico">!</div>
      <div class="bold">{e.source ? '数据源「' + e.source + '」' : ''}{msg || '加载失败'}</div>
      <div class="small muted">{e.recoverAt ? '预计 ' + e.recoverAt + ' 恢复' : '稍后再试。'}</div>
      {onRetry && <Button onClick={onRetry}>重试</Button>}
      {e.code && e.code !== 'http_500' && <div class="small muted">错误代码 {e.code}</div>}
    </div>
  )
}
export const Stale = ({ at }) => <Tag tone="warning">数据已过期{at ? ' · ' + at : ''}</Tag>

// ---------------------------------------------------------------- 风险提示、付费墙
const RISK = { tool: ['工具', '本功能只提供数据与计算工具，不构成投资建议。'], analysis: ['分析', '分析结论依赖数据与模型，可能失效，仅供参考。'], signal: ['信号', '买卖信号来自规则或模型，历史表现不代表未来，据此操作风险自担。'] }
export const RiskBar = ({ level, children }) => (
  <div class={'risk ' + level}><b>{RISK[level][0]}</b><span>{children || RISK[level][1]}</span></div>
)
export function Paywall({ title, price, perDay, memberFree, onBuy, children }) {
  return (
    <div class="paywall">
      <div class="veil" aria-hidden="true">{children}</div>
      <div class="lock">
        <Icon name="lock" size={22} />
        <div class="bold">{title}</div>
        <div class="small text-2">{price}{perDay && ' · ' + perDay}</div>
        <div class="row hs-2"><Button kind="primary" size="sm" onClick={onBuy}>使用积分开通</Button>{memberFree && <Tag tone="brand">会员免费</Tag>}</div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 弹窗、抽屉、轻提示、确认框
// 弹窗、抽屉画在 document.body 下（portal）：插件的卡片、页面放在隔离的容器里（contain，见 ui.css .plugin-host），
// 插件用平台的 Modal / Drawer 也不会被关在自己的框里（2026-11-28）
// PaneOn：页面在顶上页签里藏起来时（app.jsx Pane，2026-11-30）它的弹窗、抽屉先不画，切回来再出现
export const PaneOn = createContext(true)
export function Modal({ open, title, onClose, footer, children, wide }) {
  const on = useContext(PaneOn)
  useEffect(() => {
    if (!open || !on) return
    const k = (e) => { if (e.key === 'Escape' && onClose) onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [open, on])
  if (!open || !on) return null
  return createPortal(
    <div class="scrim" onClick={(e) => { if (e.target === e.currentTarget && onClose) onClose() }}>
      <div class="modal" role="dialog" aria-modal="true" style={wide ? { width: 640 } : null}>
        {title && <div class="modal-h">{title}</div>}
        <div class="modal-b">{children}</div>
        {footer && <div class="modal-f">{footer}</div>}
      </div>
    </div>, document.body)
}
export function Drawer({ open, title, onClose, children, wide, cls }) {      // cls：给抽屉加的样式类（例如手机上占满全屏）
  const on = useContext(PaneOn)
  useEffect(() => {
    if (!open || !on) return
    const k = (e) => { if (e.key === 'Escape' && onClose) onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [open, on])
  if (!open || !on) return null
  return createPortal(
    <div class="scrim drawer-scrim" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <aside class={'drawer' + (wide ? ' wide' : '') + (cls ? ' ' + cls : '')} role="dialog" aria-modal="true"><div class="modal-h row between"><span>{title}</span><Button kind="ghost" icon="x" onClick={onClose} aria-label="关闭" /></div><div class="modal-b">{children}</div></aside>
    </div>, document.body)
}

let toastHost = null
export function toast(text) {
  if (!toastHost) { toastHost = document.createElement('div'); toastHost.className = 'toasts'; document.body.appendChild(toastHost) }
  const el = document.createElement('div')
  el.className = 'toast'; el.setAttribute('role', 'status'); el.textContent = text
  toastHost.appendChild(el)
  setTimeout(() => el.remove(), 2600)
}

export function confirmDialog({ title, body, ok, danger }) {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const done = (v) => { render(null, host); host.remove(); resolve(v) }
    render(<Modal open title={title} onClose={() => done(false)} footer={[
      <Button onClick={() => done(false)}>取消</Button>,
      <Button kind={danger ? 'danger' : 'primary'} onClick={() => done(true)}>{ok || '确定'}</Button>]}>{body}</Modal>, host)
  })
}

// ---------------------------------------------------------------- 表格：冻结首列、排序、列宽拖动、虚拟滚动、行内编辑
export function Table({ columns, rows, rowKey, height, onEdit, virtualAt }) {
  const [sort, setSort] = useState(null)
  const [widths, setWidths] = useState({})
  const [editing, setEditing] = useState(null)
  const [scroll, setScroll] = useState(0)
  const wrap = useRef(null)
  const [rowPx, setRowPx] = useState(0)                   // 虚拟滚动的行高：量一次就固定（2026-11-30 修「表格自己滚动」）
  const sorted = useMemo(() => {
    if (!sort) return rows
    const c = columns.find((x) => x.key === sort.key)
    const get = c.sortValue || ((r) => r[c.key])
    return rows.slice().sort((a, b) => {
      const x = get(a), y = get(b)
      return (x == null) - (y == null) || (x > y ? 1 : x < y ? -1 : 0) * sort.dir
    })
  }, [rows, sort])
  const virtual = sorted.length > (virtualAt || 200)
  // 原来每次渲染都按窗口里第一行重新量行高：行高不一（带标签、换行的行）时占位行跟着变高变矮，浏览器的滚动锚定再把滚动条挪回去，
  // 又触发重新渲染，表格就自己一直滚。现在：虚拟滚动的行不换行、等高，行高只量一次，容器关掉滚动锚定。
  useEffect(() => {
    if (!virtual || rowPx) return
    const tr = wrap.current && wrap.current.querySelector('tbody tr:not(.pad)')
    const h = tr ? Math.round(tr.getBoundingClientRect().height) : 0
    if (h > 0) setRowPx(h)
  })
  const rowH = { current: rowPx || 34 }
  // height：像素，或 'fit'（跟窗口高度走，整张表留在一屏里滚动）；默认 420
  const fit = height === 'fit'
  const H = fit ? Math.max(360, (window.innerHeight || 900) - 250) : (height || 420)
  let start = 0, end = sorted.length
  if (virtual) {
    start = Math.max(0, Math.floor(scroll / rowH.current) - 10)
    end = Math.min(sorted.length, start + Math.ceil(H / rowH.current) + 20)
  }
  const resize = (key, e) => {
    e.stopPropagation()
    const th = e.currentTarget.parentNode, x0 = e.clientX, w0 = th.getBoundingClientRect().width
    const mv = (ev) => setWidths((w) => Object.assign({}, w, { [key]: Math.max(48, w0 + ev.clientX - x0) }))
    const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up) }
    window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up)
  }
  return (
    <div class={'tbl-wrap' + (fit ? ' fit' : '') + (virtual ? ' virt' : '')} ref={wrap} style={fit ? null : { maxHeight: H }} onScroll={(e) => virtual && setScroll(e.currentTarget.scrollTop)}>
      <table class="tbl">
        <thead><tr>
          {columns.map((c, i) => (
            <th class={[i === 0 && 'frozen', c.num && 'num', c.sortable !== false && 'sortable'].filter(Boolean).join(' ')}
              style={widths[c.key] ? { width: widths[c.key], minWidth: widths[c.key] } : c.width ? { minWidth: c.width } : null}
              onClick={() => c.sortable !== false && setSort((s) => (s && s.key === c.key ? (s.dir === -1 ? null : { key: c.key, dir: -1 }) : { key: c.key, dir: 1 }))}>
              {c.title}{sort && sort.key === c.key ? (sort.dir === 1 ? ' ↑' : ' ↓') : ''}
              <span class="rz" onPointerDown={(e) => resize(c.key, e)} onClick={(e) => e.stopPropagation()} />
            </th>
          ))}
        </tr></thead>
        <tbody>
          {virtual && start > 0 && <tr class="pad"><td colSpan={columns.length} style={{ height: start * rowH.current }} /></tr>}
          {sorted.slice(start, end).map((r) => (
            <tr key={rowKey ? r[rowKey] : undefined}>
              {columns.map((c, i) => {
                const id = (rowKey ? r[rowKey] : '') + ':' + c.key
                const isEd = editing === id
                return (
                  <td class={[i === 0 && 'frozen', c.num && 'num', isEd && 'editing'].filter(Boolean).join(' ')}
                    onDblClick={() => c.editable && setEditing(id)}>
                    {isEd
                      ? <input class="input" autoFocus defaultValue={r[c.key]}
                        onBlur={(e) => { setEditing(null); onEdit && onEdit(r, c.key, e.currentTarget.value) }}
                        onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); if (e.key === 'Escape') setEditing(null) }} />
                      : c.render ? c.render(r) : r[c.key]}
                  </td>
                )
              })}
            </tr>
          ))}
          {virtual && end < sorted.length && <tr class="pad"><td colSpan={columns.length} style={{ height: (sorted.length - end) * rowH.current }} /></tr>}
        </tbody>
      </table>
    </div>
  )
}
