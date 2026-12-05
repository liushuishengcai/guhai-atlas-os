// 表格列：export function cells(value, ctx) → 每个列名（清单 headers）一个格子 { text, sub, title, marks, muted }
export function cells(v) {
  if (!v || v.price == null) return [{ text: '—', muted: true }, { text: '—', muted: true }]
  const pnl = v.pnl == null ? { text: '—', muted: true, title: '没同意读持仓，拿不到成本' }
    : { text: (v.pnl >= 0 ? '+' : '') + (v.pnl * 100).toFixed(2) + '%' }
  return [{ text: v.price.toFixed(2), title: v.name || '' }, pnl]
}
