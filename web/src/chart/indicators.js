// 平台常规指标的前端实现，与 packages/atlas-core/src/atlas_core/indicators/standard.py 逐行对应（测试保证逐点一致）。
// 口径见那份文件的说明：通达信 EMA/SMA 以首个有效值起算；KDJ、RSI 的起算与平盘处理和旧系统一致。空值用 null。
const isNum = (v) => typeof v === 'number' && v === v

export function ma(x, n) {
  // 窗口里有空值就输出空值（和 Python 的 NaN 一样传播）；不能把 null 当 0 加进去，那会算出偏小的假均线
  const out = new Array(x.length).fill(null)
  let s = 0, miss = 0
  for (let i = 0; i < x.length; i++) {
    if (isNum(x[i])) s += x[i]; else miss++
    if (i >= n) { if (isNum(x[i - n])) s -= x[i - n]; else miss-- }
    if (i >= n - 1 && !miss) out[i] = s / n
  }
  return out
}

export function ema(x, n) {
  const out = new Array(x.length).fill(null)
  let y = null
  for (let i = 0; i < x.length; i++) {
    const v = x[i]
    if (!isNum(v)) { out[i] = y; continue }
    y = y === null ? v : (2 * v + (n - 1) * y) / (n + 1)
    out[i] = y
  }
  return out
}

export function sma(x, n, m) {
  const out = new Array(x.length).fill(null)
  let y = null
  for (let i = 0; i < x.length; i++) {
    const v = x[i]
    if (!isNum(v)) { out[i] = y; continue }
    y = y === null ? v : (m * v + (n - m) * y) / n
    out[i] = y
  }
  return out
}

export function macd(close, fast, slow, signal) {
  const a = ema(close, fast || 12), b = ema(close, slow || 26)
  const dif = a.map((v, i) => (v === null || b[i] === null ? null : v - b[i]))
  const dea = ema(dif, signal || 9)
  return { dif: dif, dea: dea, macd: dif.map((v, i) => (v === null || dea[i] === null ? null : 2 * (v - dea[i]))) }
}

export function kdj(high, low, close, n, m1, m2) {
  n = n || 9; m1 = m1 || 3; m2 = m2 || 3
  const rsv = new Array(close.length).fill(null)
  for (let i = n - 1; i < close.length; i++) {
    let hi = -Infinity, lo = Infinity
    for (let j = i - n + 1; j <= i; j++) { if (high[j] > hi) hi = high[j]; if (low[j] < lo) lo = low[j] }
    rsv[i] = hi > lo ? (close[i] - lo) / (hi - lo) * 100 : 50
  }
  const k = sma(rsv, m1, 1), d = sma(k, m2, 1)
  return { k: k, d: d, j: k.map((v, i) => (v === null || d[i] === null ? null : 3 * v - 2 * d[i])) }
}

export function boll(close, n, width) {
  n = n || 20; width = width || 2
  const mid = ma(close, n)
  const upper = new Array(close.length).fill(null), lower = new Array(close.length).fill(null)
  for (let i = n - 1; i < close.length; i++) {
    let mean = 0
    for (let j = i - n + 1; j <= i; j++) mean += close[j]
    mean /= n
    let sq = 0
    for (let j = i - n + 1; j <= i; j++) sq += (close[j] - mean) * (close[j] - mean)
    const sd = Math.sqrt(sq / (n - 1))                       // 样本标准差（通达信 STD）
    upper[i] = mid[i] + width * sd; lower[i] = mid[i] - width * sd
  }
  return { mid: mid, upper: upper, lower: lower }
}

export function rsi(close, n) {
  const up = new Array(close.length).fill(null), all = new Array(close.length).fill(null)
  for (let i = 1; i < close.length; i++) { const d = close[i] - close[i - 1]; up[i] = Math.max(d, 0); all[i] = Math.abs(d) }
  const a = sma(up, n, 1), b = sma(all, n, 1)
  return a.map((v, i) => (i < n || v === null || b[i] === null ? null : b[i] > 0 ? v / b[i] * 100 : 50))
}

export const DEFAULT_MA = [5, 10, 20, 60, 170]

// 和 standard.compute_all 同名同口径（给一致性测试用）
export function computeAll(o, h, l, c, v) {
  const out = {}
  DEFAULT_MA.forEach((n) => { out['ma' + n] = ma(c, n) })
  ;[5, 10].forEach((n) => { out['vma' + n] = ma(v, n) })
  const m = macd(c); out.macd_dif = m.dif; out.macd_dea = m.dea; out.macd_macd = m.macd
  const k = kdj(h, l, c); out.kdj_k = k.k; out.kdj_d = k.d; out.kdj_j = k.j
  const b = boll(c); out.boll_mid = b.mid; out.boll_upper = b.upper; out.boll_lower = b.lower
  ;[6, 12, 24].forEach((n) => { out['rsi' + n] = rsi(c, n) })
  return out
}
