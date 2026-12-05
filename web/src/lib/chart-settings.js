// K 线图表设置：周期、复权、加载根数、常用指标（均线 6 个槽位、布林、副图和参数）、打开的图层和图层显示设置、我的指标、最后看的股票。
// 按账号存：本机 localStorage 的键带用户 id（atlas.chart.u<id>），同时同步到服务器（/api/v1/me/chart-settings，≤64KB）。
// 页面加载先用本机的，再取服务器的（服务器有就以服务器为准）；改动后 400ms 防抖保存。
// 旧的本机设置（atlas.chart，没分账号；没登录时的 K 线页、通达信模式用它）第一次登录使用时迁移过来。
// 通达信模式（tdx-main.jsx）用同一份：启动接口带回服务器上的设置（seed），不用再取一次。
import { useEffect, useRef, useState } from 'preact/hooks'
import { authApi } from './auth.js'

const LEGACY_KEY = 'atlas.chart'
const keyOf = (uid) => (uid ? 'atlas.chart.u' + uid : LEGACY_KEY)
const URL = '/api/v1/me/chart-settings'

export const SUB_KEYS = ['vol', 'macd', 'kdj', 'rsi']
export const MAX_SUBS = 4
// 加载根数：只加载最近这么多根（默认 1000，用户在「指标 → 常用指标」里改）；「全部」是临时加载全部历史，不存
export const BARS_DEF = 1000
export const BARS_RANGE = [100, 10000]
export const barsOk = (v) => typeof v === 'number' && Math.round(v) === v && v >= BARS_RANGE[0] && v <= BARS_RANGE[1]
// 均线默认：沿用现在的 5、10、20、60、170，第 6 个槽位预填 120（半年线）但不勾，需要时勾上即可
export const DEFAULT_SLOTS = [[5, true], [10, true], [20, true], [60, true], [170, true], [120, false]]
export const MA_RANGE = [1, 500]
// 均线颜色：槽位的 c 是用户选的颜色（#rrggbb，亮暗主题都用它）；没有 c 跟随主题的 --ma-1…--ma-6
export const colorOk = (c) => typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c)
export const defaultSlots = () => DEFAULT_SLOTS.map((x) => ({ n: x[0], on: x[1] }))
export const slotsDefault = (slots) => slots.length === DEFAULT_SLOTS.length &&
  slots.every((s, i) => s.n === DEFAULT_SLOTS[i][0] && !!s.on === DEFAULT_SLOTS[i][1] && !s.c)
// 参数说明：每个指标的参数名、范围、默认值（默认值和 atlas_core standard.py 同口径）
export const SPECS = {
  boll: [{ label: 'N', min: 5, max: 250, def: 20 }, { label: '宽度', min: 0.5, max: 5, def: 2, step: 0.1 }],
  vol: [{ label: '均量线 1', min: 0, max: 250, def: 5 }, { label: '均量线 2', min: 0, max: 250, def: 10 }],
  macd: [{ label: '快线', min: 2, max: 100, def: 12 }, { label: '慢线', min: 3, max: 250, def: 26 }, { label: '信号', min: 2, max: 100, def: 9 }],
  kdj: [{ label: 'N', min: 2, max: 100, def: 9 }, { label: 'M1', min: 1, max: 50, def: 3 }, { label: 'M2', min: 1, max: 50, def: 3 }],
  rsi: [{ label: 'N1', min: 2, max: 100, def: 6 }, { label: 'N2', min: 2, max: 100, def: 12 }, { label: 'N3', min: 2, max: 100, def: 24 }],
}
export const defaultsOf = (k) => SPECS[k].map((s) => s.def)

// 一个参数是否合法（整数参数要整数；布林宽度可以有一位小数）
export function paramOk(spec, v) {
  if (typeof v !== 'number' || v !== v) return false
  if (!spec.step && Math.round(v) !== v) return false
  return v >= spec.min && v <= spec.max
}
// 一组参数的错误说明（没有错误返回空字符串）
export function paramsError(k, p) {
  for (let i = 0; i < SPECS[k].length; i++) {
    const s = SPECS[k][i]
    if (!paramOk(s, p[i])) return s.label + ' 要在 ' + s.min + '–' + s.max + (s.step ? '' : ' 之间的整数')
  }
  if (k === 'macd' && p[0] >= p[1]) return '快线要小于慢线'
  return ''
}

export function defaultInd() {
  return {
    ma: { on: true, slots: defaultSlots() },
    boll: { on: false, p: defaultsOf('boll') },
    subs: ['vol', 'macd'],
    p: { vol: defaultsOf('vol'), macd: defaultsOf('macd'), kdj: defaultsOf('kdj'), rsi: defaultsOf('rsi') },
  }
}

// 规范化常用指标（不合法的项回到默认）；legacy：旧格式的 main（均线/布林/无三选一）、subs
export function normalizeInd(x, legacy) {
  const d = defaultInd()
  if (!x || typeof x !== 'object') {
    if (legacy && legacy.main) { d.ma.on = legacy.main === 'ma'; d.boll.on = legacy.main === 'boll' }
    if (legacy && Array.isArray(legacy.subs)) d.subs = legacy.subs.filter((s) => SUB_KEYS.indexOf(s) >= 0).slice(0, MAX_SUBS)
    return d
  }
  if (x.ma && typeof x.ma === 'object') {
    d.ma.on = x.ma.on !== false
    if (Array.isArray(x.ma.slots)) {
      const seen = {}
      d.ma.slots = d.ma.slots.map((def, i) => {
        const s = x.ma.slots[i]
        if (!s || !paramOk({ min: MA_RANGE[0], max: MA_RANGE[1] }, s.n) || seen[s.n]) return def
        seen[s.n] = 1
        return colorOk(s.c) ? { n: s.n, on: !!s.on, c: s.c.toLowerCase() } : { n: s.n, on: !!s.on }
      })
    }
  }
  if (x.boll && typeof x.boll === 'object') {
    d.boll.on = !!x.boll.on
    if (Array.isArray(x.boll.p) && !paramsError('boll', x.boll.p)) d.boll.p = x.boll.p.slice(0, 2)
  }
  if (Array.isArray(x.subs)) {
    const out = []
    x.subs.forEach((s) => { if (SUB_KEYS.indexOf(s) >= 0 && out.indexOf(s) < 0) out.push(s) })
    d.subs = out.slice(0, MAX_SUBS)
  }
  if (x.p && typeof x.p === 'object') {
    ;['vol', 'macd', 'kdj', 'rsi'].forEach((k) => { const v = x.p[k]; if (Array.isArray(v) && v.length === SPECS[k].length && !paramsError(k, v)) d.p[k] = v.slice() })
  }
  return d
}

// 常用指标 → 图表参数（KChart 的 showMa / showBoll / mas / subs / params）。均线：c 是槽位序号（默认配色），color 是用户选的颜色
export function chartOpts(ind) {
  const mas = []
  ind.ma.slots.forEach((s, i) => { if (s.on) mas.push(s.c ? { n: s.n, c: i, color: s.c } : { n: s.n, c: i }) })
  return { showMa: ind.ma.on, showBoll: ind.boll.on, mas: mas, subs: ind.subs.slice(),
    params: { boll: ind.boll.p, vol: ind.p.vol, macd: ind.p.macd, kdj: ind.p.kdj, rsi: ind.p.rsi } }
}

// 整份设置规范化（兼容旧的本机格式）
export function normalize(raw) {
  const r = raw && typeof raw === 'object' ? raw : {}
  const str = (v) => (typeof v === 'string' ? v : '')
  return {
    v: 2,
    symbol: str(r.symbol).toLowerCase(),
    period: str(r.period),
    adjust: r.adjust === 'none' ? 'none' : 'qfq',
    bars: barsOk(Number(r.bars)) ? Number(r.bars) : BARS_DEF,
    ind: normalizeInd(r.ind, r),
    layers: Array.isArray(r.layers) ? r.layers.filter((x) => typeof x === 'string').slice(0, 50) : [],
    layerOpts: r.layerOpts && typeof r.layerOpts === 'object' && !Array.isArray(r.layerOpts) ? r.layerOpts : {},
    inds: Array.isArray(r.inds) ? r.inds.filter((x) => typeof x === 'string' || typeof x === 'number').slice(0, 50) : [],
  }
}

function readKey(k) { try { const s = localStorage.getItem(k); return s ? JSON.parse(s) : null } catch (e) { return null } }
function writeKey(k, v) { try { localStorage.setItem(k, JSON.stringify(v)) } catch (e) { /* 存不了不影响使用 */ } }

// 本机的设置：先找这个账号的；没有就用旧的（没分账号的）设置——第一次迁移
export function loadLocal(uid) {
  const mine = uid ? readKey(keyOf(uid)) : null
  return normalize(mine || readKey(LEGACY_KEY) || {})
}

// pin：网址里写明的股票、周期、复权、根数（优先于存着的）；ind：网址里带的「我的指标」id（从指标页点「在图上看」过来），加进打开的列表
const withPin = (c, pin) => Object.assign({}, c, pin.symbol ? { symbol: pin.symbol } : null, pin.period ? { period: pin.period } : null,
  pin.adjust ? { adjust: pin.adjust } : null, barsOk(pin.bars) ? { bars: pin.bars } : null,
  pin.ind && c.inds.indexOf(pin.ind) < 0 ? { inds: c.inds.concat([pin.ind]) } : null)

// 返回 [设置, 改设置(patch)]；uid 变了（登录、换账号）重新读这个账号的。
// seed：已经从服务器拿到的 {settings}（通达信启动接口带回的），第一次就用它、不再 GET
export function useChartSettings(uid, pin, seed) {
  const seeded = useRef(!!(uid && seed))
  const [cfg, setCfg] = useState(() => withPin(seeded.current && seed.settings ? normalize(seed.settings) : loadLocal(uid), pin))
  const cur = useRef(cfg)
  cur.current = cfg
  const ready = useRef(false)          // 服务器的取回来之前不往服务器写（免得本机旧设置把服务器的冲掉）
  const skip = useRef(false)           // 刚用服务器的设置覆盖：这一次不回写
  const timer = useRef(0)
  const dirty = useRef(false)
  const first = useRef(true)
  const push = (id, c) => { dirty.current = false; return authApi.send('PUT', URL, { settings: c }).catch(() => { /* 下次改动再存 */ }) }

  useEffect(() => {
    ready.current = false
    if (!first.current) setCfg(withPin(loadLocal(uid), pin))
    first.current = false
    if (!uid) return
    let alive = true
    const got = seeded.current ? Promise.resolve(seed) : authApi.get(URL)
    seeded.current = false
    got.then((o) => {
      if (!alive) return
      ready.current = true
      if (o && o.settings) {
        // 网址写明了股票、周期的照网址；其余以服务器为准
        const c = withPin(normalize(o.settings), pin)
        writeKey(keyOf(uid), c)
        skip.current = true
        setCfg(c)
      } else push(uid, cur.current)    // 服务器还没有：把本机的（含迁移过来的旧设置）存上去
    }).catch(() => { /* 取不到服务器的：只存本机，不往服务器写 */ })
    return () => {
      alive = false
      if (dirty.current && ready.current) { clearTimeout(timer.current); push(uid, cur.current) }   // 换账号、离开页面前把没存的存上
    }
  }, [uid])

  useEffect(() => {
    writeKey(keyOf(uid), cfg)            // 没登录时存旧的（不分账号的）键
    if (skip.current) { skip.current = false; return }
    if (!uid || !ready.current) return
    dirty.current = true
    clearTimeout(timer.current)
    timer.current = setTimeout(() => push(uid, cur.current), 400)
  }, [cfg])

  const update = (patch) => setCfg((c) => Object.assign({}, c, typeof patch === 'function' ? patch(c) : patch))
  return [cfg, update]
}
