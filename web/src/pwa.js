// PWA（11.3）：注册 Service Worker；有新版本时提示刷新，避免新旧代码混用。
// 不在通达信（tdxcef）和兼容包里注册（11.4）。
export function setupPwa() {
  if (__BUILD__ !== 'modern' || !('serviceWorker' in navigator)) return
  if (/tdxcef/i.test(navigator.userAgent) || new URLSearchParams(location.search).get('nosw') === '1') return
  navigator.serviceWorker.register('/sw.js').then((reg) => {
    const prompt = (w) => {
      if (!w || document.getElementById('sw-update')) return
      const bar = document.createElement('div')
      bar.id = 'sw-update'; bar.className = 'toast'; bar.style.cssText = 'position:fixed;left:50%;bottom:72px;transform:translateX(-50%);z-index:70;cursor:pointer'
      bar.textContent = '有新版本，点击刷新'
      bar.onclick = () => w.postMessage('skipWaiting')
      document.body.appendChild(bar)
    }
    if (reg.waiting && navigator.serviceWorker.controller) prompt(reg.waiting)
    reg.addEventListener('updatefound', () => {
      const w = reg.installing
      w.addEventListener('statechange', () => { if (w.state === 'installed' && navigator.serviceWorker.controller) prompt(w) })
    })
    let reloaded = false
    navigator.serviceWorker.addEventListener('controllerchange', () => { if (!reloaded && document.getElementById('sw-update')) { reloaded = true; location.reload() } })
  }).catch(() => { /* 注册失败不影响使用 */ })
}
