// 偏好（11.5）：主题、密度、涨跌色属于账号级（M2 接服务器同步），M0 先存本机。
// 网址参数可覆盖（截图测试用）：?theme=dark&density=compact&updown=green-up
const KEY = 'atlas.prefs'
export const DEFAULTS = { theme: 'auto', density: 'standard', updown: 'red-up' }

export function loadPrefs() {
  let p = { ...DEFAULTS }
  try { p = { ...p, ...JSON.parse(localStorage.getItem(KEY) || '{}') } } catch (e) { /* 隐私模式等 */ }
  const q = new URLSearchParams(location.search)
  for (const k of Object.keys(DEFAULTS)) if (q.get(k)) p[k] = q.get(k)
  return p
}

export function applyPrefs(p) {
  const r = document.documentElement
  if (p.theme === 'auto') r.removeAttribute('data-theme')
  else r.setAttribute('data-theme', p.theme)
  r.setAttribute('data-density', p.density)
  r.setAttribute('data-updown', p.updown)
}

export function savePrefs(p) {
  try { localStorage.setItem(KEY, JSON.stringify(p)) } catch (e) { /* 忽略 */ }
  applyPrefs(p)
  window.dispatchEvent(new CustomEvent('atlas:prefs', { detail: p }))
}

// 键盘操作时才显示焦点框（Chromium 81 没有 :focus-visible）
export function trackKeyboardFocus() {
  const r = document.documentElement
  window.addEventListener('keydown', (e) => { if (e.key === 'Tab') r.classList.add('kbd-nav') })
  window.addEventListener('mousedown', () => r.classList.remove('kbd-nav'))
}
