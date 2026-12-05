// 通达信联动（需求文档 11.4，照旧系统 frontend/js/tdx-bridge.js，11-19 用户定）。
// - 通达信内嵌网页有 window.TDXQuery；在这里跳转 http://www.treeid/breed_<市场>#<代码> 会被通达信拦下来切股票，
//   网页本身不离开（市场 0 深圳、1 上海、2 北京；通达信自带 F10 页面同样写法）。普通浏览器里这些函数什么都不做。
// - 通达信切股票时会整页重开网页，带 code=&sc=（sc 是通达信的市场号）。
// - 通达信模式里「精简 / 完整」显示按用户上次的选择（设备级偏好，只存本机，11.5），没选过默认精简（图最大）。

export const inTdx = () => typeof window !== 'undefined' && (typeof window.TDXQuery === 'function' || /tdxcef/i.test(navigator.userAgent))

// 平台代码（sh600519、sz399006）→ 通达信跳转网址；认不出返回 ''
export function tdxJumpUrl(symbol) {
  const m = /^(sh|sz|bj)(\d{6})$/.exec(String(symbol || '').trim().toLowerCase())
  if (!m) return ''
  const market = { sz: 0, sh: 1, bj: 2 }[m[1]]
  // 通达信里上证指数是 1#999999（沪市 000001 在部分版本里认不出）
  const num = m[1] === 'sh' && m[2] === '000001' ? '999999' : m[2]
  return 'http://www.treeid/breed_' + market + '#' + num
}

// 让通达信切到这只；不在通达信里或代码认不出返回 false
export function tdxJump(symbol) {
  if (!inTdx()) return false
  const url = tdxJumpUrl(symbol)
  if (!url) return false
  try { window.location.href = url } catch (e) { return false }
  return true
}

// 通达信传来的代码 + 市场号 → 平台代码。上证指数在通达信里是 1#999999。
export function fromTdx(code, sc) {
  code = String(code || '').replace(/\D/g, '').slice(-6)
  if (!code) return ''
  const pre = sc === '0' ? 'sz' : sc === '1' ? 'sh' : sc === '2' ? 'bj'
    : /^(6|9)/.test(code) ? 'sh' : /^(4|8|92)/.test(code) ? 'bj' : 'sz'
  if (pre === 'sh' && code === '999999') return 'sh000001'
  return pre + code
}

const FULL_KEY = 'atlas.tdx.compact'
export function tdxCompact() { try { return localStorage.getItem(FULL_KEY) !== '0' } catch (e) { return true } }
export function rememberTdxCompact(on) { try { localStorage.setItem(FULL_KEY, on ? '1' : '0') } catch (e) { /* 存不了就下次按默认 */ } }

// 通达信旧链接（#/risk?...&tdx=1&code=&sc=）落到了已经打开的工作台里（在通达信弹窗里点过「工作台」后再点通达信的按钮）：
// 只改了 # 后面，浏览器不整页重开，index.html 开头那段不会再跑，要在这里接住，照样去轻量图表入口。
// 返回 true 表示已处理（调用方不要再按原地址路由）。
export function handleTdxHash() {
  const h = location.hash, i = h.indexOf('?')
  if (i < 0 || !/(?:^|&)tdx=1(?:&|$)/.test(h.slice(i + 1))) return false
  const q = new URLSearchParams(h.slice(i + 1))
  location.replace('/tdx?code=' + (q.get('code') || '') + '&sc=' + (q.get('sc') || ''))
  return true
}
