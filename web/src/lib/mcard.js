// 手机上表格改卡片（需求文档 8.3「手机上列表改卡片」）：窄屏时给 4 列以上的 .tbl 加上 mcard，每个单元格标上列名（data-label），
// 样式在 ui.css 里把每行排成一张卡片（第一列做标题，其余「列名 … 值」一行一个）。页面和插件都不用改代码。
// 不转的：键值表 .kv、月度收益格子 .bt-month、九格 .grid9、表头有合并格的、标了 data-keep 的（例如自带手机卡片的页面）。
const MQ = '(max-width: 760px)'

function skip(t) {
  if (t.classList.contains('kv') || t.classList.contains('bt-month') || t.classList.contains('grid9') || t.hasAttribute('data-keep')) return true
  if (t.closest('.desk-only') || t.closest('[data-keep]')) return true
  return false
}

function scan(on) {
  const tables = document.querySelectorAll('table.tbl')
  for (let k = 0; k < tables.length; k++) {
    const t = tables[k]
    if (!on || skip(t)) { if (t.classList.contains('mcard')) t.classList.remove('mcard'); continue }
    const ths = t.querySelectorAll('thead th')
    let merged = false
    for (let i = 0; i < ths.length; i++) if (ths[i].colSpan > 1) merged = true
    // 表格式编辑器（.list-editor，设置里的会员档位、发布者收款账号等）列少也改卡片：输入框排一行放不下，删除按钮会被挤到框外
    if ((ths.length < 4 && !t.classList.contains('list-editor')) || merged) { if (t.classList.contains('mcard')) t.classList.remove('mcard'); continue }
    const heads = []
    for (let i = 0; i < ths.length; i++) heads.push((ths[i].textContent || '').trim())
    if (!t.classList.contains('mcard')) t.classList.add('mcard')
    const rows = t.tBodies.length ? t.tBodies[0].rows : []
    for (let r = 0; r < rows.length; r++) {
      const cells = rows[r].cells
      let col = 0
      for (let c = 0; c < cells.length; c++) {
        const td = cells[c]
        const h = heads[col] || ''
        const lbl = td.colSpan > 1 || td.classList.contains('acts') || h === '操作' ? '' : h
        if (td.getAttribute('data-label') !== lbl) td.setAttribute('data-label', lbl)
        col += td.colSpan || 1
      }
    }
  }
}

export function startMobileCards() {
  if (!window.matchMedia || !window.MutationObserver) return
  const mq = window.matchMedia(MQ)
  let timer = 0
  const run = () => { clearTimeout(timer); timer = setTimeout(() => scan(mq.matches), 120) }
  new MutationObserver(() => { if (mq.matches) run() }).observe(document.body, { childList: true, subtree: true })
  if (mq.addListener) mq.addListener(run)
  run()
}
