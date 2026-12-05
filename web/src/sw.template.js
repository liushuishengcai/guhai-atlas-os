// Service Worker（平台 11.3 的本地版）。构建时替换版本号和静态文件列表（vite.config.js）。
// - 只缓存带版本号的静态文件（脚本、样式、图标）：再次打开时少传一点；
// - 页面本身不缓存：本机打开时页面里嵌着这次启动的本机令牌，每次都要从本地网关取最新的；
// - 数据一律实时获取：/api/ 不经过缓存，失败就显示错误状态；
// - 有新版本时不自动接管，等页面提示用户点击刷新（避免新旧代码混用）；
// - 不处理通达信入口和兼容包（/tdx、/legacy/）。本地版没有消息推送。
const VERSION = '__VERSION__'
const SHELL = __SHELL__
const CACHE = 'atlas-os-shell-' + VERSION

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)))
})

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((ks) => Promise.all(ks.filter((k) => k.indexOf('atlas-os-shell-') === 0 && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  )
})

self.addEventListener('message', (e) => {
  if (e.data === 'skipWaiting') self.skipWaiting()
  if (e.data === 'version' && e.source) e.source.postMessage({ version: VERSION })
})

self.addEventListener('fetch', (e) => {
  const req = e.request
  if (req.method !== 'GET' || req.mode === 'navigate') return
  const u = new URL(req.url)
  if (u.origin !== self.location.origin) return
  const p = u.pathname
  if (p.indexOf('/assets/') !== 0 && p.indexOf('/icons/') !== 0) return
  e.respondWith(caches.match(req, { cacheName: CACHE }).then((r) => r || fetch(req)))
})
