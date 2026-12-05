// 本地版的「当前用户」（方案 5.3：没有账号密码登录）。
// 页面代码沿用平台的写法（auth.me、authApi），这里的「用户」就是这台电脑的主人：/api/v1/auth/me 返回固定的本机用户，
// 带上这台设备是本机还是局域网设备。令牌由 lib/api.js 的 installTokenFetch 统一加，这里不管。
import { ApiError } from './api.js'

let me = null          // 本机用户（/api/v1/auth/me 的返回）
let loaded = false
const subs = []

export const auth = {
  get me() { return me },
  get loaded() { return loaded },
  subscribe(fn) { subs.push(fn); return () => { const i = subs.indexOf(fn); if (i >= 0) subs.splice(i, 1) } },
  has(role) { return !!me && me.roles.indexOf(role) >= 0 },
}

function emit() { subs.slice().forEach((f) => f(me)) }

// 成功的写操作计数（lib/reshow.js：页签里藏着的页面切回来时，期间有写操作就重取数据）
let writes = 0
export function writeSeq() { return writes }

async function call(method, url, body) {
  const headers = { accept: 'application/json' }
  if (body !== undefined) headers['content-type'] = 'application/json'
  let r
  try {
    r = await fetch(url, { method: method, headers: headers, body: body === undefined ? undefined : JSON.stringify(body) })
  } catch (e) {
    throw new ApiError(0, { error: { code: 'network', message: '连不上本地服务：股海星图开源版可能没在运行', source: 'gateway' } })
  }
  let data = null
  try { data = await r.json() } catch (e) { /* 非 JSON */ }
  if (!r.ok) throw new ApiError(r.status, data)
  if (method !== 'GET') writes++
  return data
}

export const authApi = {
  get: (url) => call('GET', url),
  post: (url, body) => call('POST', url, body || {}),
  del: (url) => call('DELETE', url),
  send: (method, url, body) => call(method, url, body),
}

// 平台的通达信模式用它放 CSRF；本地版没有会话 Cookie，不需要
export function setCsrf() {}
export function setMe(user) { me = user || null; loaded = true; emit() }

export async function refreshMe() {
  try {
    me = await call('GET', '/api/v1/auth/me')
  } catch (e) {
    me = null
    loaded = true
    emit()
    throw e
  }
  loaded = true
  emit()
  return me
}

// 平台的「同意协议」流程：本地没有要同意的；扣费前市场要求同意的协议（consent_required）交给市场记录（O3 第 3 批）
export async function consent(agreed) {
  if (agreed && Object.keys(agreed).length) await authApi.post('/api/v1/market/consent', { agreed: agreed })
  return refreshMe()
}

export const USER_LEVEL = { normal: '本机', member: '本机', internal: '本机' }
