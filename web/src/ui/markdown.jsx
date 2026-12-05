// 长文组件 Markdown（设计规范 6.1）：报告、研究、说明等长文统一用它排版，插件不再自带渲染器（审核时检查）。
// 只用 h() 拼元素，不写 innerHTML。支持：标题、段落、列表、引用、表格（<br> 换行）、分隔线、代码块、加粗、行内代码、链接、图片。
//   <Markdown source={文本}
//     lead          第一个标题之前的内容放进结论框（报告开头的「明天结论 / 怎么做 / 最大风险」）
//     toc           一级标题有 3 个以上时，顶部出一行目录，点了跳过去；toc="side"：宽屏（≥1280px）时目录固定在右栏，
//                   正文栏里表格可以用满宽度，窄屏退回顶部一行（报告、研究这类整页长文用）
//     size="body"   卡片里用：14px、1.7 倍行距（默认 read：15px、1.8 倍）
//     link={(目标, 文字) => 元素或 null}    自定义链接（站内跳转）；返回 null 走默认：http(s) 新窗口打开，其余只留文字
//     image={(目标, 说明) => 元素或 null}   自定义图片；默认不显示图片，只留说明文字
//   />
import { h } from 'preact'

const LINK = /(!?)\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\((<[^>\n]+>|[^)\s]+)((?:\s+"[^"\n]*")?)\)/g
const BLOCK_START = /^(#{1,6}\s|>|\||```|([-*+•]|\d+[.、)])\s)/
const ITEM = /^\s*([-*+•]|\d+[.、)])\s+/

function inlineText(text) {
  const lines = String(text).split(/<br\s*\/?>/i)
  if (lines.length > 1) {
    const out = []
    lines.forEach((ln, i) => { if (i) out.push(h('br', null)); out.push.apply(out, inlineText(ln)) })
    return out
  }
  const out = []
  const re = /\*\*(.+?)\*\*|`([^`\n]+)`/g
  let last = 0
  let m
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    out.push(m[1] != null ? h('b', null, m[1]) : h('code', null, m[2]))
    last = re.lastIndex
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

function inline(text, opt) {
  const out = []
  let last = 0
  let m
  const re = new RegExp(LINK.source, 'g')
  while ((m = re.exec(text))) {
    if (m.index > last) out.push.apply(out, inlineText(text.slice(last, m.index)))
    const target = m[3].charAt(0) === '<' ? m[3].slice(1, -1) : m[3]
    if (m[1]) {
      const img = opt.image ? opt.image(target, m[2]) : null
      out.push(img || m[2])
    } else {
      const custom = opt.link ? opt.link(target, inlineText(m[2])) : null
      if (custom) out.push(custom)
      else if (/^https?:\/\//i.test(target)) out.push(h('a', { href: target, target: '_blank', rel: 'noopener noreferrer' }, inlineText(m[2])))
      else out.push.apply(out, inlineText(m[2]))
    }
    last = re.lastIndex
  }
  if (last < text.length) out.push.apply(out, inlineText(text.slice(last)))
  return out
}

function cells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())
}

// 文本 → 块列表 [{ type, level, text, … }]
function parse(md) {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n')
  const out = []
  let i = 0
  while (i < lines.length) {
    const t = lines[i].trim()
    if (!t) { i++; continue }
    if (t.indexOf('```') === 0) {
      const code = []
      i++
      while (i < lines.length && lines[i].trim().indexOf('```') !== 0) { code.push(lines[i]); i++ }
      i++
      out.push({ type: 'pre', text: code.join('\n') })
      continue
    }
    const hm = /^(#{1,6})\s+(.*)$/.exec(t)
    if (hm) { out.push({ type: 'h', level: hm[1].length, text: hm[2].replace(/\s+#+\s*$/, '') }); i++; continue }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(t)) { out.push({ type: 'hr' }); i++; continue }
    if (t.charAt(0) === '>') {
      const rows = []
      while (i < lines.length && lines[i].trim().charAt(0) === '>') { rows.push(lines[i].trim().replace(/^>\s?/, '')); i++ }
      out.push({ type: 'quote', rows: rows })
      continue
    }
    if (t.charAt(0) === '|' && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const head = cells(t)
      i += 2
      const body = []
      while (i < lines.length && lines[i].trim().charAt(0) === '|') { body.push(cells(lines[i])); i++ }
      out.push({ type: 'table', head: head, body: body })
      continue
    }
    // 开源版加的（2026-12-05，平台同样要改）：没有表头分隔行的表格行（AI 写的表格中间空了一行常见）——
    // 原来这种行既不算表格也进不了段落，i 不前进，整页卡死。现在接到上一张表格后面（列数相同），否则当成没有表头的表格
    if (t.charAt(0) === '|') {
      const rows = []
      while (i < lines.length && lines[i].trim().charAt(0) === '|') {
        if (!/^\s*\|?\s*:?-{2,}/.test(lines[i])) rows.push(cells(lines[i]))
        i++
      }
      const prev = out[out.length - 1]
      if (prev && prev.type === 'table' && rows.length && rows[0].length === (prev.head || prev.body[0] || []).length) prev.body = prev.body.concat(rows)
      else if (rows.length) out.push({ type: 'table', head: null, body: rows })
      continue
    }
    if (ITEM.test(t)) {
      const ordered = /^\d/.test(t)
      const items = []
      while (i < lines.length && ITEM.test(lines[i])) {
        let x = lines[i].trim().replace(ITEM, '')
        i++
        // 列表项的续行（缩进、不是新块）接在这一项后面
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !ITEM.test(lines[i]) && !BLOCK_START.test(lines[i].trim())) { x += ' ' + lines[i].trim(); i++ }
        items.push(x)
      }
      out.push({ type: ordered ? 'ol' : 'ul', items: items })
      continue
    }
    const para = []
    while (i < lines.length && lines[i].trim() && !BLOCK_START.test(lines[i].trim())) { para.push(lines[i].trim()); i++ }
    if (!para.length) { para.push(t); i++ }             // 开源版加的：认不出的行至少前进一行，不会卡死
    out.push({ type: 'p', lines: para })
  }
  return out
}

function block(b, opt, top, key) {
  if (b.type === 'h') {
    const rel = Math.min(3, b.level - top + 1)
    return h('h' + (rel + 1), { key: key, class: 'md-h md-h' + rel, id: b.id || undefined }, inline(b.text, opt))
  }
  if (b.type === 'hr') return h('hr', { key: key })
  if (b.type === 'pre') return h('pre', { key: key, class: 'md-pre' }, b.text)
  if (b.type === 'quote') return h('blockquote', { key: key }, b.rows.map((r, j) => h('div', { key: j }, inline(r, opt))))
  if (b.type === 'table') {
    return h('div', { key: key, class: 'md-tw' }, h('table', null,
      b.head ? h('thead', null, h('tr', null, b.head.map((c, j) => h('th', { key: j }, inline(c, opt))))) : null,
      h('tbody', null, b.body.map((r, j) => h('tr', { key: j }, r.map((c, k) => h('td', { key: k }, inline(c, opt))))))))
  }
  if (b.type === 'ul' || b.type === 'ol') return h(b.type, { key: key }, b.items.map((x, j) => h('li', { key: j }, inline(x, opt))))
  // 段内换行：下一行以加粗小标签开头（「**怎么做：**…」）就换行，否则接上（中文之间不加空格）
  const out = []
  b.lines.forEach((ln, j) => {
    if (j) {
      if (/^\*\*/.test(ln)) out.push(h('br', { key: 'br' + j }))
      else if (/[A-Za-z0-9,.;:!?)]$/.test(b.lines[j - 1]) && /^[A-Za-z0-9(]/.test(ln)) out.push(' ')
    }
    out.push.apply(out, inline(ln, opt))
  })
  return h('p', { key: key }, out)
}

let seq = 0
export function Markdown({ source, lead, toc, size, link, image, class: cls }) {
  const opt = { link: link, image: image }
  const blocks = parse(source)
  const heads = blocks.filter((b) => b.type === 'h')
  const top = heads.length ? Math.min.apply(null, heads.map((b) => b.level)) : 1
  const tops = heads.filter((b) => b.level === top)
  const base = 'md' + (++seq) + '-'
  tops.forEach((b, j) => { b.id = base + j })
  const first = blocks.indexOf(heads[0])
  const children = []
  let start = 0
  if (lead && first > 0) {
    children.push(h('div', { key: 'lead', class: 'md-lead' }, blocks.slice(0, first).map((b, j) => block(b, opt, top, j))))
    start = first
  }
  const hasToc = toc && tops.length >= 3
  const go = (id) => { const el = document.getElementById(id); if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'start' }) }
  const label = (b) => b.text.replace(/\*\*|[【】]/g, '').replace(/^[一二三四五六七八九十]+、\s*/, '')
  if (hasToc) {
    children.push(h('nav', { key: 'toc', class: 'md-toc' + (toc === 'side' ? ' md-toc-inline' : '') }, [h('span', { key: 't' }, '本篇')].concat(
      tops.map((b) => h('button', { key: b.id, type: 'button', onClick: () => go(b.id) }, label(b))))))
  }
  blocks.slice(start).forEach((b, j) => children.push(block(b, opt, top, 'b' + j)))
  const body = h('div', { class: 'md' + (size === 'body' ? ' md-body-size' : '') + (cls ? ' ' + cls : '') }, children)
  if (!(hasToc && toc === 'side')) return body
  return h('div', { class: 'md-side-wrap' }, body,
    h('nav', { class: 'md-side-toc' }, [h('div', { key: 't', class: 'md-side-t' }, '本篇')].concat(
      tops.map((b) => h('button', { key: b.id, type: 'button', onClick: () => go(b.id) }, label(b))))))
}
