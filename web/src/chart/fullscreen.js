// 图表全屏（照旧系统 frontend/js/chart-fullscreen.js）：优先用浏览器全屏并锁横屏；不支持时（iPhone Safari、微信等）
// 铺满窗口，竖着拿手机时把图表转 90 度横过来，手机真的横过来时自动取消旋转。
// 全屏期间容器带 data-chart-fullscreen，图表手势据此不再给页面让路。
// start：一打开就铺满窗口（浏览器原生全屏要用户先点一下才允许）；rotate=false 时窗口竖长也不转。
export function bindFullscreen(stage, opts) {
  // fixed：一直铺满、不能退出（通达信模式：网页单元本来就是一整块，Esc 和按钮都不退出）
  const o = Object.assign({ onChange: function () {}, start: false, rotate: true, forcePseudo: false, fixed: false }, opts || {})
  let pseudo = false
  let wasFull = false
  const native = () => (document.fullscreenElement || document.webkitFullscreenElement) === stage
  const isFull = () => pseudo || native()
  const rotate = () => { stage.classList.toggle('kfs-rotated', o.rotate && pseudo && window.innerHeight > window.innerWidth) }
  // 退出全屏后手机浏览器偶尔停在缩小状态：转屏落定后若还缩着，临时锁最小缩放 1 拉回来
  const unzoom = () => {
    const meta = document.querySelector('meta[name="viewport"]')
    if (!meta || !window.visualViewport || window.visualViewport.scale >= 0.98) return
    const original = meta.getAttribute('content') || ''
    meta.setAttribute('content', original + ', minimum-scale=1, maximum-scale=1')
    setTimeout(() => meta.setAttribute('content', original), 300)
  }
  const sync = () => {
    const full = isFull()
    if (wasFull && !full) { setTimeout(unzoom, 400); setTimeout(unzoom, 1200) }
    wasFull = full
    if (full) stage.setAttribute('data-chart-fullscreen', ''); else stage.removeAttribute('data-chart-fullscreen')
    document.documentElement.classList.toggle('kfs-lock', pseudo)
    o.onChange(full, pseudo)
  }
  const enterPseudo = () => { pseudo = true; stage.classList.add('kfs-pseudo'); rotate() }
  const enter = () => {
    const request = stage.requestFullscreen || stage.webkitRequestFullscreen
    if (!request || o.forcePseudo) { enterPseudo(); sync(); return Promise.resolve() }
    let p
    try { p = request.call(stage, { navigationUI: 'hide' }) } catch (e) { p = Promise.reject(e) }
    // 有的内核（如无界面的 Chromium 81、部分套壳浏览器）请求后既不成功也不报错：1.5 秒没进去就改成铺满窗口
    const timeout = new Promise((resolve, reject) => setTimeout(() => (native() ? resolve() : reject(new Error('timeout'))), 1500))
    return Promise.race([Promise.resolve(p), timeout]).then(() => {
      try { if (screen.orientation && screen.orientation.lock) screen.orientation.lock('landscape').catch(() => {}) } catch (e) { /* 桌面或不允许锁方向 */ }
    }, () => enterPseudo()).then(sync)
  }
  const exit = () => {
    if (pseudo) {
      pseudo = false
      stage.classList.remove('kfs-pseudo', 'kfs-rotated')
      sync()
      return Promise.resolve()
    }
    try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock() } catch (e) { /* 没锁过 */ }
    const ex = document.exitFullscreen || document.webkitExitFullscreen
    return Promise.resolve(ex ? ex.call(document) : null).catch(() => {}).then(sync)
  }
  const toggle = () => (o.fixed ? Promise.resolve() : isFull() ? exit() : enter())
  const onKey = (e) => { if (e.key === 'Escape' && pseudo && !o.fixed) exit() }
  const onNative = () => {
    // 超时改成铺满窗口之后浏览器全屏又成功了：以浏览器全屏为准
    if (pseudo && native()) { pseudo = false; stage.classList.remove('kfs-pseudo', 'kfs-rotated') }
    if (!pseudo) sync()
  }
  document.addEventListener('keydown', onKey)
  document.addEventListener('fullscreenchange', onNative)
  document.addEventListener('webkitfullscreenchange', onNative)
  window.addEventListener('resize', rotate)
  window.addEventListener('orientationchange', rotate)
  if (o.start) { enterPseudo(); sync() }
  return {
    toggle: toggle, enter: enter, exit: exit, isFull: isFull,
    destroy() {
      if (isFull()) exit()
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('fullscreenchange', onNative)
      document.removeEventListener('webkitfullscreenchange', onNative)
      window.removeEventListener('resize', rotate)
      window.removeEventListener('orientationchange', rotate)
    },
  }
}

/** 屏幕坐标 → 图表容器内坐标；铺满窗口转 90 度时要换轴（顺时针转：容器的 x 是屏幕的 y）。 */
export function localPoint(el, clientX, clientY) {
  const r = el.getBoundingClientRect()
  if (el.closest && el.closest('.kfs-rotated')) return { x: clientY - r.top, y: r.right - clientX }
  return { x: clientX - r.left, y: clientY - r.top }
}
