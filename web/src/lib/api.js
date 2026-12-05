// 接口访问：统一结构化错误（平台 8.5）。失败就是失败，不拿缓存或假数据冒充。
// 本地版没有登录（方案 5.3）：每个 /api/ 请求带 X-Atlas-Token——
//   本机打开：令牌是网关嵌在页面里的本机令牌（<meta name="atlas-local-token">，每次启动换一个）；
//   局域网设备：令牌是配对时拿到的设备令牌，存在这台设备的浏览器里。
// installTokenFetch() 给全局 fetch / EventSource 加上令牌，页面代码照平台的写法直接 fetch('/api/v1/...') 就行。
export class ApiError extends Error {
  constructor(status, body) {
    const e = (body && body.error) || {}
    super(e.message || ('HTTP ' + status))
    this.status = status
    this.code = e.code || 'http_' + status
    this.source = e.source || ''
    this.evidence = e.evidence || null
    this.docs = e.docs || null            // 需要先同意的协议（consent_required）
    this.detail = e                       // 错误里的其他字段（如 required_by）
  }
}

export const DEVICE_KEY = 'atlas-device-token'
const metaToken = () => { const m = document.querySelector('meta[name="atlas-local-token"]'); return m ? m.getAttribute('content') || '' : '' }
// 本机打开的（页面里有本机令牌）：设置、建库、配对确认这些只限本机的操作才显示
export const isLocal = () => !!metaToken()
export function token() {
  const t = metaToken()
  if (t) return t
  try { return localStorage.getItem(DEVICE_KEY) || '' } catch (e) { return '' }
}
export function setDeviceToken(t) { try { if (t) localStorage.setItem(DEVICE_KEY, t); else localStorage.removeItem(DEVICE_KEY) } catch (e) { /* 存不了下次再配对 */ } }

const isApi = (u) => typeof u === 'string' && (u.indexOf('/api/') === 0 || u.indexOf(location.origin + '/api/') === 0)

// 令牌不对（没配对、配对被移除、本机重启后令牌换了）：通知外壳处理（本机的刷新页面拿新令牌，局域网设备去配对）
let unauthorized = null
export function onUnauthorized(fn) { unauthorized = fn }

export function installTokenFetch() {
  const raw = window.fetch.bind(window)
  window.fetch = function (input, init) {
    if (!isApi(input)) return raw(input, init)
    const o = Object.assign({}, init)
    const h = {}
    const src = o.headers
    if (src && typeof src.forEach === 'function') src.forEach((v, k) => { h[k] = v })
    else if (src) Object.keys(src).forEach((k) => { h[k] = src[k] })
    const t = token()
    if (t) h['X-Atlas-Token'] = t
    o.headers = h
    return raw(input, o).then((r) => {
      if (r.status === 401 && unauthorized && input.indexOf('/api/v1/pair/') < 0) unauthorized()
      return r
    })
  }
  if (typeof window.EventSource === 'function') {
    const ES = window.EventSource
    const Wrapped = function (url, cfg) {
      if (isApi(url) && token()) url += (url.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(token())
      return new ES(url, cfg)
    }
    Wrapped.prototype = ES.prototype
    Wrapped.CONNECTING = ES.CONNECTING; Wrapped.OPEN = ES.OPEN; Wrapped.CLOSED = ES.CLOSED
    window.EventSource = Wrapped
  }
}

export async function getJSON(url, opts) {
  let r
  try {
    r = await fetch(url, { headers: { accept: 'application/json' }, signal: opts && opts.signal })
  } catch (e) {
    if (e && e.name === 'AbortError') throw e
    throw new ApiError(0, { error: { code: 'network', message: '连不上本地服务：股海星图开源版可能没在运行', source: 'gateway' } })
  }
  let body = null
  try { body = await r.json() } catch (e) { /* 非 JSON */ }
  if (!r.ok) throw new ApiError(r.status, body)
  return body
}

// 通达信 SETCODE：0 深圳、1 上海、2 北京
export function toSymbol(code, sc) {
  code = String(code || '').replace(/\D/g, '').slice(-6)
  if (!code) return ''
  const pre = sc === '0' ? 'sz' : sc === '1' ? 'sh' : sc === '2' ? 'bj'
    : /^(6|9)/.test(code) ? 'sh' : /^(4|8|92)/.test(code) ? 'bj' : 'sz'
  return pre + code
}
