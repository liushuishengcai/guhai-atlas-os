// 开源版页面巡检：用本机 Edge 打开本地网关上的每个页面，等页面就绪，截图，收集脚本错误和失败的接口。
// 用法：先启动 atlas-os run --no-lan（默认 http://127.0.0.1:17800），再 node scripts/os-check.mjs [截图目录]
// 环境变量 ATLAS_OS_URL 改地址。有脚本错误或 5xx 接口时退出码 1。
import puppeteer from 'puppeteer-core'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { EDGE } from './browsers.mjs'

const BASE = process.env.ATLAS_OS_URL || 'http://127.0.0.1:17800'
const OUT = process.argv[2] || 'os-check-shots'
mkdirSync(OUT, { recursive: true })

const PAGES = [
  ['holdings', '/#/holdings'],
  ['watchlist', '/#/watchlist'],
  ['kline', '/#/kline?symbol=sh600519'],
  ['kline-30m', '/#/kline?symbol=sz000001&period=30m'],
  ['pools', '/#/pools'],
  ['holding-log', '/#/holding-log'],
  ['settings', '/#/settings'],
  ['strategies', '/#/strategies'],
  ['indicators', '/#/indicators'],
  ['formula-docs', '/#/formula-docs'],
  ['screen', '/#/screen'],
  ['my-plugins', '/#/my-plugins'],
  ['plugin-missing', '/#/p/nobody/none/main'],
  ['market', '/#/market'],
  ['later', '/#/wallet'],
]
// 环境变量 ATLAS_OS_EXTRA 加几个页面（名称=地址，逗号隔开），例如装了插件以后看插件页：plugin=/#/p/发布者/插件名/页面
for (const x of (process.env.ATLAS_OS_EXTRA || '').split(',').filter(Boolean)) { const i = x.indexOf('='); PAGES.push([x.slice(0, i), x.slice(i + 1)]) }
const TDX_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/81.0.4044.0 Safari/537.36 tdxcef'

const browser = await puppeteer.launch({ executablePath: EDGE, headless: true, args: ['--no-first-run'] })
const problems = []
async function visit(name, url, opts) {
  const page = await browser.newPage()
  if (opts && opts.ua) await page.setUserAgent(opts.ua)
  await page.setViewport(opts && opts.mobile ? { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true } : { width: 1440, height: 900 })
  const errs = []
  if (opts && opts.intercept) {
    await page.setRequestInterception(true)
    page.on('request', (req) => { opts.intercept(req).then((hit) => { if (!hit) req.continue() }) })
  }
  page.on('pageerror', (e) => errs.push('脚本错误：' + e.message))
  page.on('console', (m) => { if (m.type() === 'error') errs.push('控制台：' + m.text()) })
  page.on('response', (r) => { if (r.status() >= 400) errs.push(r.status() + ' ' + r.url().replace(BASE, '')) })
  await page.goto(BASE + url, { waitUntil: 'networkidle2', timeout: 30000 })
  await page.waitForSelector('html[data-ready="1"]', { timeout: 15000 }).catch(() => errs.push('15 秒内没有就绪'))
  await new Promise((r) => setTimeout(r, opts && opts.wait || 800))
  if (opts && opts.action) { await opts.action(page).catch((e) => errs.push('操作失败：' + e.message)); await new Promise((r) => setTimeout(r, 800)) }
  const build = await page.evaluate(() => window.__ATLAS_BUILD || '')
  await page.screenshot({ path: join(OUT, name + '.png') })
  console.log((errs.length ? '✗ ' : '✓ ') + name + '（' + build + '）' + (errs.length ? '\n    ' + errs.join('\n    ') : ''))
  if (errs.some((e) => /^脚本错误|^5\d\d /.test(e))) problems.push(name)
  await page.close()
}
for (const [name, url] of PAGES) await visit(name, url)
// 右上角铃铛：打开消息抽屉（O2 第 3 批）
await visit('notices', '/#/holdings', { action: (page) => page.click('[data-bell] button') })
await visit('m-holdings', '/#/holdings', { mobile: true })
await visit('m-kline', '/#/kline?symbol=sh600519', { mobile: true })
await visit('tdx', '/tdx?code=600519&sc=1', { ua: TDX_UA })
// 通达信版面里打开插件页面（O2 第 3 批 3c）：没装的插件显示「这个页面不存在」；装了的用 ATLAS_OS_TDX_PAGE=发布者/插件名/页面 指定
await visit('tdx-plugin', '/tdx?page=' + (process.env.ATLAS_OS_TDX_PAGE || 'none-pub/none/main') + '&code=600519&sc=1', { ua: TDX_UA })
// 局域网设备看到的配对页：本机测不了局域网（这台机器上不开局域网），把页面里的本机令牌去掉来模拟
await visit('m-pair', '/', { mobile: true, intercept: async (req) => {
  if (req.resourceType() !== 'document') return false
  const html = (await (await fetch(BASE + '/')).text()).replace(/<meta name="atlas-local-token"[^>]*>/, '')
  req.respond({ status: 200, contentType: 'text/html; charset=utf-8', body: html })
  return true
} })
// 首次启动向导：模拟「还没建库」（不真的建库：全市场建库只在休市时做）
await visit('setup', '/', { intercept: async (req) => {
  if (!req.url().endsWith('/api/v1/system/status')) return false
  const st = await (await fetch(BASE + '/api/v1/system/status', { headers: { 'X-Atlas-Token': req.headers()['x-atlas-token'] || '' } })).json()
  req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify(Object.assign(st, { panel: { ready: false }, tdx_root: '' })) })
  return true
} })
// 电脑上的配对确认弹窗：模拟一个待确认的申请
await visit('pair-approve', '/#/holdings', { wait: 4000, intercept: async (req) => {
  if (!req.url().endsWith('/api/v1/pair/pending')) return false
  req.respond({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ items: [{ id: 'abcd1234', code: '381902', ip: '192.0.2.20', name: 'iPhone', ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)', age_s: 3 }] }) })
  return true
} })
await browser.close()
if (problems.length) { console.log('有问题的页面：' + problems.join('、')); process.exit(1) }
