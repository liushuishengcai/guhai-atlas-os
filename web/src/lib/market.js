// 本地版自己的（O4）：市场连接状态的小工具——平台网页上的链接（成为开发者、入驻申请、提现、充值在平台网页上做）、连没连上。
// 状态来自 /api/v1/market/account（market-connect.jsx 的 useMarket 取到时也记一份）。
import { authApi } from './auth.js'

let base = ''
let last = null
export function noteMarket(st) {
  if (!st) return
  last = st
  if (st.url) base = String(st.url).replace(/\/+$/, '')
}
// 平台网页上的地址（path 形如 /#/wallet）；还不知道市场地址时返回空串
export const marketUrl = (path) => (base ? base + (path || '/') : '')
export const marketState = () => last
export function loadMarket(fresh) {
  return authApi.get('/api/v1/market/account' + (fresh ? '?refresh=1' : '')).then((o) => { noteMarket(o); return o })
}
// 市场接口的错误是不是「没连上」（没填地址、没连接、授权失效）
export const offlineCode = (e) => !!e && ['market_unset', 'market_disconnected', 'revoked', 'market_unreachable', 'market_timeout'].indexOf(e.code) >= 0
