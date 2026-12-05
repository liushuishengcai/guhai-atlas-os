// 用户公式（声明式指标）的统一画法（需求文档 5.2「服务器算、前端统一画」）：主图、副图共用。
// 公式结果（/api/v1/formula/run）：{ outputs: [{ name, style: { type, color, width, dash, hidden }, values: [按根，空值 null] }],
//   drawings: [{ kind: text|icon|stick|number|polyline, style: { color, width }, items: [{ i, p | p1,p2 | v | text | icon }], width, empty }] }
// type：line 线、stick 柱（从 0 起）、colorstick 红绿柱（正红负绿）、volstick 成交量柱（随 K 线涨跌着色）、linestick 线加柱、dot 点。

export function outColor(f, k, theme) {
  const o = f.outputs[k]
  return (o && o.style && o.style.color) || theme.ma[k % theme.ma.length]
}

// 可见范围内的最小、最大值（副图定坐标、主图扩坐标用）
export function formulaRange(f, s, e, withSticks) {
  let lo = Infinity, hi = -Infinity, stick = false
  for (const o of f.outputs) {
    if (o.style && o.style.hidden) continue
    if (o.style && o.style.type !== 'line' && o.style.type !== 'dot') stick = true
    for (let i = s; i < e && i < o.values.length; i++) { const v = o.values[i]; if (v !== null && v !== undefined) { if (v < lo) lo = v; if (v > hi) hi = v } }
  }
  for (const d of f.drawings || []) {
    for (const it of d.items) {
      if (it.i < s || it.i >= e) continue
      for (const v of [it.p, it.p1, it.p2]) if (v !== null && v !== undefined) { if (v < lo) lo = v; if (v > hi) hi = v }
    }
  }
  if (stick && withSticks) { lo = Math.min(lo, 0); hi = Math.max(hi, 0) }
  return lo <= hi ? [lo, hi] : null
}

function icon(g, kind, cx, cy, color, theme) {
  const r = 5
  g.fillStyle = g.strokeStyle = color
  g.beginPath()
  if (kind === 1) { g.moveTo(cx, cy - r); g.lineTo(cx - r, cy + r * 0.8); g.lineTo(cx + r, cy + r * 0.8); g.closePath(); g.fill() }
  else if (kind === 2) { g.moveTo(cx, cy + r); g.lineTo(cx - r, cy - r * 0.8); g.lineTo(cx + r, cy - r * 0.8); g.closePath(); g.fill() }
  else if (kind === 4) { g.lineWidth = 1.5; g.moveTo(cx - r, cy - r); g.lineTo(cx + r, cy + r); g.moveTo(cx + r, cy - r); g.lineTo(cx - r, cy + r); g.stroke() }
  else if (kind === 5 || kind === 6) {
    g.font = 'bold 11px ' + (theme.font || 'sans-serif'); g.textAlign = 'center'
    g.fillStyle = kind === 5 ? theme.rise : theme.fall; g.fillText(kind === 5 ? 'B' : 'S', cx, cy); g.textAlign = 'left'
  } else { g.arc(cx, cy, r * 0.7, 0, Math.PI * 2); g.fill() }
}

// 画一个公式：c = { g, s, e, x, y, bw, w, theme, data, zero }（y 是这一块的纵坐标换算）
export function drawFormula(f, c) {
  const { g, s, e, x, y, bw, theme, data } = c
  const font = g.font
  f.outputs.forEach((o, k) => {
    const st = o.style || {}
    if (st.hidden) return
    const color = outColor(f, k, theme), v = o.values, n = Math.min(e, v.length)
    const type = st.type || 'line'
    if (type === 'stick' || type === 'colorstick' || type === 'volstick' || type === 'linestick') {
      const y0 = y(0)
      for (let i = s; i < n; i++) {
        if (v[i] === null || v[i] === undefined) continue
        const yy = y(v[i])
        if (type === 'volstick') {
          g.fillStyle = data.close[i] >= data.open[i] ? theme.rise : theme.fall; g.globalAlpha = 0.7
          g.fillRect(Math.round(x(i) - bw / 2), Math.min(yy, y0), bw, Math.max(1, Math.abs(y0 - yy))); g.globalAlpha = 1
        } else {
          g.fillStyle = type === 'colorstick' ? (v[i] >= 0 ? theme.rise : theme.fall) : color
          g.fillRect(Math.round(x(i)) - 0.5, Math.min(yy, y0), 1.5, Math.max(1, Math.abs(yy - y0)))
        }
      }
      if (type !== 'linestick') return
    }
    if (type === 'dot') {
      g.fillStyle = color
      for (let i = s; i < n; i++) { if (v[i] === null || v[i] === undefined) continue; g.beginPath(); g.arc(x(i), y(v[i]), 1.8, 0, Math.PI * 2); g.fill() }
      return
    }
    g.strokeStyle = color; g.lineWidth = st.width || 1.2; g.setLineDash(st.dash ? [4, 3] : [])
    g.beginPath()
    let on = false
    for (let i = s; i < n; i++) {
      if (v[i] === null || v[i] === undefined) { on = false; continue }
      if (!on) { g.moveTo(x(i), y(v[i])); on = true } else g.lineTo(x(i), y(v[i]))
    }
    g.stroke(); g.setLineDash([])
  })
  for (const d of f.drawings || []) {
    const color = (d.style && d.style.color) || theme.text
    if (d.kind === 'polyline') {
      g.strokeStyle = color; g.lineWidth = (d.style && d.style.width) || 1.2; g.beginPath()
      let first = true
      for (const it of d.items) { if (first) { g.moveTo(x(it.i), y(it.p)); first = false } else g.lineTo(x(it.i), y(it.p)) }
      g.stroke()
      continue
    }
    for (const it of d.items) {
      if (it.i < s || it.i >= e) continue
      const cx = x(it.i)
      if (d.kind === 'text' || d.kind === 'number') {
        g.font = '11px ' + (theme.font || 'sans-serif'); g.fillStyle = color; g.textAlign = 'center'
        g.fillText(d.kind === 'text' ? it.text : (it.v === null ? '' : Number(it.v).toFixed(2)), cx, y(it.p)); g.textAlign = 'left'
      } else if (d.kind === 'icon') icon(g, it.icon, cx, y(it.p), color, theme)
      else if (d.kind === 'stick') {
        const wdt = Math.max(1, Math.round(bw * Math.min(10, d.width || 0) / 8)) || 1
        const y1 = y(it.p1), y2 = y(it.p2)
        g.fillStyle = g.strokeStyle = color
        if (d.empty) { g.lineWidth = 1; g.strokeRect(Math.round(cx - wdt / 2) + 0.5, Math.min(y1, y2) + 0.5, wdt, Math.max(1, Math.abs(y2 - y1))) }
        else g.fillRect(Math.round(cx - wdt / 2), Math.min(y1, y2), wdt, Math.max(1, Math.abs(y2 - y1)))
      }
    }
  }
  g.font = font
}

// 读数：某一根上各输出线的值（不画的 NODRAW 也列出来）
export function formulaValues(f, i) {
  const out = {}
  f.outputs.forEach((o) => { if (o.name) out[o.name] = i < o.values.length ? o.values[i] : null })
  return out
}
