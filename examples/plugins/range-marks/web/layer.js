// 波段高低点（示例插件的图层）：只导出 options 和 draw(facts, ctx)，返回要画的东西，外壳统一画在主图上。
// 图层文件里不能出现 document、window、浏览器存储（检查直接退回）。颜色用 ctx.theme（跟着主题、涨跌色走）。
// ctx：{ theme, period, holding（是不是持仓股）, t（图上每根 K 线的时间）, options（下面显示设置的当前值） }
export const options = [
  { group: '波段', key: 'swings', label: '波段高低点', default: true },
  { group: '区间', key: 'range', label: '最近 60 根的最高、最低', default: true },
]

export function draw(facts, ctx) {
  const out = { markers: [], lines: [], legend: [] }
  const th = ctx.theme
  if (ctx.options.swings) {
    facts.swings.forEach(function (s) {
      const hi = s.kind === 'high'
      out.markers.push({ t: s.t, p: s.p, pos: hi ? 'above' : 'below', shape: 'circle', color: hi ? th.rise : th.fall,
        hollow: true, size: 6, group: 'swing', info: [hi ? '波段高点' : '波段低点', '价格 ' + s.p, '前后各 ' + facts.k + ' 根里' + (hi ? '最高' : '最低')] })
    })
    out.legend.push({ color: th.text, text: '波段点：前后各 ' + facts.k + ' 根里的最高、最低' })
  }
  if (ctx.options.range) {
    const r = facts.range
    out.lines.push({ t0: r.t0, p0: r.hi, t1: r.t1, p1: r.hi, color: th.rise, width: 1, dash: true, alpha: 0.8, text: '区间高 ' + r.hi })
    out.lines.push({ t0: r.t0, p0: r.lo, t1: r.t1, p1: r.lo, color: th.fall, width: 1, dash: true, alpha: 0.8, text: '区间低 ' + r.lo })
    out.legend.push({ color: th.text3, text: '最近 ' + r.n + ' 根：最高 ' + r.hi + '，最低 ' + r.lo })
  }
  return out
}
