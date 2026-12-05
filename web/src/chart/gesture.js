// 图表触屏手势的纯函数部分（node 里可测）。规矩照旧系统手机端已调好的来（frontend/js/chart-gesture.js、chart-lwc.js，
// 10-26 用户定，与 TradingView 手机端一致）：
//   - 页面里（非全屏）：横滑平移、松手带惯性；竖滑交给页面滚动；双指缩放；长按 460 毫秒出十字线，
//     之后按住拖动移十字线，在图上再点一下或点图外退出；
//   - 全屏：手指在图上只平移、缩放，不滚页面；
//   - 头几个像素先不动，方向定了再决定是平移还是滚页面，竖滑不会带出平移。
export const SLOP = 8
export const LONG_PRESS_MS = 460
export const KINETIC = { window: 100, idle: 50, minSpeed: 0.2, maxSpeed: 7, damping: 0.997, stopSpeed: 0.02 }

/** @returns 'multi' | 'scroll' | 'pan' | 'pending' */
export function classify(dx, dy, touches, pageScrolls) {
  if (touches > 1) return 'multi'
  if (Math.sqrt(dx * dx + dy * dy) < SLOP) return 'pending'
  if (!pageScrolls) return 'pan'
  return Math.abs(dy) > Math.abs(dx) ? 'scroll' : 'pan'
}

/** 松手速度（像素/毫秒）：只看最后 100 毫秒，松手前停了 50 毫秒以上不算甩。 */
export function releaseVelocity(samples, now) {
  const recent = (samples || []).filter((s) => now - s.t <= KINETIC.window)
  if (recent.length < 2) return 0
  const a = recent[0], b = recent[recent.length - 1], dt = b.t - a.t
  if (dt <= 0 || now - b.t > KINETIC.idle) return 0
  const v = (b.x - a.x) / dt
  if (Math.abs(v) < KINETIC.minSpeed) return 0
  return Math.sign(v) * Math.min(Math.abs(v), KINETIC.maxSpeed)
}

/** 视图（右端 end、根数 count，可为小数）夹到数据范围内，取整给画图用；一屏最多 maxBars 根（缩到头就不再缩，更早的左右拖动看）。 */
export function clampView(end, count, n, minBars, maxBars) {
  const lo = Math.min(minBars, n)
  const hi = Math.min(n, maxBars || n)
  const c = Math.max(lo, Math.min(hi, Math.round(count)))
  const e = Math.max(c, Math.min(n, Math.round(end)))
  return { end: e, count: c }
}

/** 双指缩放：手指中点下那根保持不动。center 为中点所在的根（相对数据的下标，可为小数），k = 起始距离 / 当前距离。 */
export function pinchView(v0, center, k) {
  const start0 = v0.end - v0.count
  const count = v0.count * k
  const start = center - (center - start0) * k
  return { end: start + count, count: count }
}
