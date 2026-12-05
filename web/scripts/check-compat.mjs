// 构建检查拦截（11.2）：Chromium 81 不支持、又没有替代写法的特性，一律拦下，退出码非 0。
// 1. 兼容包 JS：用 acorn 按 ES2020 解析（Chromium 81 ≈ ES2020；逻辑赋值、数字分隔符、类字段、顶层 await 等会解析失败）；
//    并检查 Chromium 81 没有的内置 API。
// 2. 两个包的 CSS 与源码 CSS：:has、:is、:where、:focus-visible、@container、@layer、dvh/svh/lvh、aspect-ratio、
//    inset 简写、color-mix、嵌套 &、flex 布局的 gap（只允许出现在 display:grid 的规则里）。
// 3. 兼容包不得使用 import map；源码不得使用顶层 await。
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { parse } from 'acorn'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const issues = []
const walk = (d) => readdirSync(d).flatMap((f) => { const p = join(d, f); return statSync(p).isDirectory() ? walk(p) : [p] })
const rel = (p) => relative(root, p).replace(/\\/g, '/')

const API = [
  [/\.replaceAll\(/, 'String.prototype.replaceAll（Chrome 85）'],
  [/\.at\(-?\d/, 'Array/String.prototype.at（Chrome 92）'],
  [/Object\.hasOwn\(/, 'Object.hasOwn（Chrome 93）'],
  [/structuredClone\(/, 'structuredClone（Chrome 98）'],
  [/\.findLast(Index)?\(/, 'findLast（Chrome 97）'],
  [/Object\.groupBy\(|Map\.groupBy\(/, 'groupBy（Chrome 117）'],
  [/Promise\.any\(|AggregateError/, 'Promise.any（Chrome 85）'],
  [/\bWeakRef\b|FinalizationRegistry/, 'WeakRef（Chrome 84）'],
  [/\.toSorted\(|\.toReversed\(|\.toSpliced\(|\.with\(\d/, '数组复制方法（Chrome 110）'],
  [/AbortSignal\.timeout\(/, 'AbortSignal.timeout（Chrome 103）'],
]
const CSS = [
  [/:has\(/, ':has()（Chrome 105）'],
  [/:is\(/, ':is()（Chrome 88）'],
  [/:where\(/, ':where()（Chrome 88）'],
  [/:focus-visible/, ':focus-visible（Chrome 86）'],
  [/@container\b/, '@container（Chrome 105）'],
  [/@layer\b/, '@layer（Chrome 99）'],
  [/\d(dvh|svh|lvh|dvw|svw|lvw)\b/, 'dvh/svh/lvh（Chrome 108）'],
  [/aspect-ratio\s*:/, 'aspect-ratio（Chrome 88）'],
  [/(^|[;{\s])inset\s*:/, 'inset 简写（Chrome 87）'],
  [/color-mix\(/, 'color-mix()（Chrome 111）'],
  [/(^|[{};])\s*&/, 'CSS 嵌套（Chrome 112）'],
  [/\b(oklch|oklab|lab|lch)\(/, '新色彩空间（Chrome 111）'],
]

function checkCss(file, text) {
  const t = text.replace(/\/\*[\s\S]*?\*\//g, '')
  for (const [re, what] of CSS) if (re.test(t)) issues.push(`${rel(file)}: ${what}`)
  // gap：只允许在声明了 grid 的规则块里
  const blocks = t.match(/[^{}]*\{[^{}]*\}/g) || []
  for (const b of blocks) {
    const body = b.slice(b.indexOf('{'))
    if (/(^|[;{\s])(row-|column-)?gap\s*:/.test(body) && !/display\s*:\s*(inline-)?grid/.test(body)) {
      issues.push(`${rel(file)}: flex 布局的 gap（Chrome 84）→ ${b.trim().slice(0, 80)}`)
    }
  }
}

// 源码
for (const f of walk(join(root, 'src'))) {
  const s = readFileSync(f, 'utf8')
  if (f.endsWith('.css')) checkCss(f, s)
  if (/\.(jsx?|mjs)$/.test(f)) {
    for (const [re, what] of API) if (re.test(s)) issues.push(`${rel(f)}: ${what}`)
    if (/^await\s/m.test(s)) issues.push(`${rel(f)}: 顶层 await`)
  }
}

// 插件的前端文件（图层、页面）：不经过构建，原样发给浏览器（含通达信里的 Chromium 81），所以也要能按 ES2020 解析。
// 开源版查示例插件（examples/plugins）和测试用插件（packages/atlas-os/tests/samples）
const repo = join(root, '..')
const pluginFiles = []
for (const d of [['examples', 'plugins'], ['packages', 'atlas-os', 'tests', 'samples']]) {
  try { pluginFiles.push(...walk(join(repo, ...d))) } catch { /* 没有这个目录 */ }
}
for (const f of pluginFiles) {
  if (!/[\\/]web[\\/].*\.m?js$/.test(f) || /[\\/](node_modules|dist)[\\/]/.test(f)) continue
  const s = readFileSync(f, 'utf8'), name = relative(repo, f).replace(/\\/g, '/')
  try { parse(s, { ecmaVersion: 2020, sourceType: 'module' }) } catch (e) {
    issues.push(`${name}: 不是 ES2020（Chromium 81 无法解析）：${e.message}`)
  }
  for (const [re, what] of API) if (re.test(s)) issues.push(`${name}: ${what}`)
}

// 构建产物
for (const build of ['legacy', 'modern']) {
  const dir = join(root, 'dist', build)
  let files
  try { files = walk(dir) } catch { issues.push(`dist/${build} 不存在，先构建`); continue }
  for (const f of files) {
    const s = readFileSync(f, 'utf8')
    if (build !== 'legacy') continue          // 新版包只发给新浏览器，压缩器生成的新写法（如 inset）没问题
    if (f.endsWith('.css')) checkCss(f, s)
    if (f.endsWith('.js')) {
      try { parse(s, { ecmaVersion: 2020, sourceType: 'module' }) } catch (e) {
        issues.push(`${rel(f)}: 不是 ES2020（Chromium 81 无法解析）：${e.message} 附近「${s.slice(Math.max(0, e.pos - 30), e.pos + 30)}」`)
      }
      for (const [re, what] of API) if (re.test(s)) issues.push(`${rel(f)}: ${what}`)
    }
    if (f.endsWith('.html') && /type=["']importmap["']/.test(s)) issues.push(`${rel(f)}: 兼容包不得使用 import map`)
  }
}

if (issues.length) {
  console.error(`兼容性检查未通过（${issues.length} 项）：`)
  for (const i of issues) console.error('  - ' + i)
  process.exit(1)
}
console.log('兼容性检查通过：源码、插件前端文件与 dist/legacy 均未使用 Chromium 81 不支持的特性')
