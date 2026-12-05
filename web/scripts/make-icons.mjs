// 生成 PWA 图标（11.3）：192、512、maskable 512（内容在 80% 安全区内、满底色）、apple-touch-icon 180。
// 用本机 Edge 无头渲染 SVG → PNG。
import puppeteer from 'puppeteer-core'
import { writeFileSync } from 'node:fs'
import { EDGE } from './browsers.mjs'

const mark = (s) => `
  <path d="M${12*s} ${46*s} ${25*s} ${30*s}l${10*s} ${8*s} ${17*s}-${20*s}" fill="none" stroke="#fff" stroke-width="${4*s}" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="${25*s}" cy="${30*s}" r="${4.5*s}" fill="#fff"/><circle cx="${35*s}" cy="${38*s}" r="${4.5*s}" fill="#fff"/><circle cx="${52*s}" cy="${18*s}" r="${5.5*s}" fill="#ffd5da"/>`
const icon = (n, maskable) => {
  const s = n / 64
  if (!maskable) return `<svg xmlns="http://www.w3.org/2000/svg" width="${n}" height="${n}"><rect width="${n}" height="${n}" rx="${14*s}" fill="#d91936"/>${mark(s)}</svg>`
  // maskable：满底色，图形缩到中间 64%（安全区是 80% 圆）
  const k = 0.64, off = n * (1 - k) / 2
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${n}" height="${n}"><rect width="${n}" height="${n}" fill="#d91936"/><g transform="translate(${off} ${off})">${mark(s * k)}</g></svg>`
}
const out = [['icon-192.png', 192, false], ['icon-512.png', 512, false], ['icon-maskable-512.png', 512, true], ['apple-touch-icon.png', 180, true]]
const b = await puppeteer.launch({ executablePath: EDGE, headless: true, args: ['--no-first-run'] })
const p = await b.newPage()
for (const [name, n, m] of out) {
  await p.setViewport({ width: n, height: n, deviceScaleFactor: 1 })
  await p.setContent(`<html><body style="margin:0;background:transparent">${icon(n, m)}</body></html>`)
  writeFileSync(new URL('../public/icons/' + name, import.meta.url), await p.screenshot({ omitBackground: true, clip: { x: 0, y: 0, width: n, height: n } }))
  console.log(name, n)
}
await b.close()
