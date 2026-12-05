// 双目标构建（11.2）：同一份源码出新版浏览器包（dist/modern，挂在 /）和 Chromium 81 兼容包（dist/legacy，挂在 /legacy/）。
// 服务器按浏览器版本下发（atlas_os.gateway 的 pick_build）。构建后由 scripts/check-compat.mjs 检查拦截。
import { defineConfig } from 'vite'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'

const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'))

// 生成带版本号的 Service Worker：静态文件列表 + 版本（内容哈希），只用于新版包
function serviceWorker() {
  return {
    name: 'atlas-sw',
    apply: 'build',
    generateBundle(_, bundle) {
      const files = Object.keys(bundle).filter((f) => !f.endsWith('.map') && !f.startsWith('tdx'))
      // 页面不进缓存（里面嵌着本机令牌，见 src/sw.template.js），只缓存脚本、样式和图标
      const shell = ['/icons/icon-192.png', '/icons/icon-512.png']
        .concat(files.filter((f) => f.indexOf('assets/') === 0).map((f) => '/' + f))
      const h = createHash('sha256')
      for (const f of files.sort()) { const b = bundle[f]; h.update(f); h.update(b.type === 'chunk' ? b.code : b.source) }
      const version = pkg.version + '-' + h.digest('hex').slice(0, 10)
      const src = readFileSync(new URL('./src/sw.template.js', import.meta.url), 'utf8')
        .replace('__VERSION__', version).replace('__SHELL__', JSON.stringify(shell))
      this.emitFile({ type: 'asset', fileName: 'sw.js', source: src })
      this.emitFile({ type: 'asset', fileName: 'version.json', source: JSON.stringify({ version, build: 'modern' }) })
    },
  }
}

export default defineConfig(({ mode }) => {
  const legacy = mode === 'legacy'
  return {
    base: legacy ? '/legacy/' : '/',
    publicDir: legacy ? false : 'public',
    esbuild: { jsx: 'automatic', jsxImportSource: 'preact' },
    define: { __BUILD__: JSON.stringify(legacy ? 'legacy' : 'modern') },
    build: {
      outDir: legacy ? 'dist/legacy' : 'dist/modern',
      emptyOutDir: true,
      target: legacy ? 'chrome81' : 'es2022',
      cssTarget: legacy ? 'chrome81' : 'chrome111',
      modulePreload: { polyfill: false },
      rollupOptions: { input: { main: 'index.html', tdx: 'tdx.html' } },
      reportCompressedSize: false,
    },
    plugins: legacy ? [devToken()] : [serviceWorker(), devToken()],
    // 开发服务器 17801，接口转给本地网关 17800（不用平台的端口段）
    server: { port: 17801, strictPort: true, host: '127.0.0.1', proxy: { '/api': { target: GATEWAY, changeOrigin: true } } },
  }
})

// 开发时：页面由 Vite 给，本机令牌从本地网关的首页取来嵌进去（和网关给的页面一样）。只在开发服务器里用。
const GATEWAY = 'http://127.0.0.1:17800'
function devToken() {
  return {
    name: 'atlas-dev-token',
    apply: 'serve',
    async transformIndexHtml(html) {
      try {
        const page = await (await fetch(GATEWAY + '/')).text()
        const m = /<meta name="atlas-local-token" content="([^"]+)">/.exec(page)
        if (m) return html.replace('<head>', '<head>' + m[0])
      } catch (e) { /* 网关没开：页面会提示连不上 */ }
      return html
    },
  }
}
