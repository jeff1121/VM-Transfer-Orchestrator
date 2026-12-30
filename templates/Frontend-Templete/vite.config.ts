import { build, defineConfig, normalizePath, type Plugin, type ResolvedConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'

const pkg = JSON.parse(readFileSync(resolve(__dirname, 'package.json'), 'utf-8'))

function precacheEntries(outDir: string, assetsDir: string) {
  const urls = new Set(['favicon.png', 'logo.png', 'manifest.webmanifest'])
  for (const file of readdirSync(outDir, { recursive: true })) {
    const url = normalizePath(file)
    if (!/\.(js|wasm|css|html)$/.test(url) || /^(sw|workbox-[^/]*)\.js$/.test(url)) continue
    if (url.split('/').some(part => part.startsWith('.') || part === 'node_modules')) continue
    const stat = statSync(resolve(outDir, file))
    if (!stat.isFile()) continue
    if (stat.size > 2 * 1024 * 1024) throw new Error(`預快取資產超過 2 MiB：${url}`)
    urls.add(url)
  }

  return [...urls].sort().map(url => ({
    url,
    // Vite 的版本化資產已在檔名帶入雜湊，其餘檔案依內容更新快取。
    revision: url.startsWith(`${assetsDir}/`)
      ? null
      : createHash('sha256').update(readFileSync(resolve(outDir, url))).digest('hex'),
  }))
}

function pwa(): Plugin {
  let config: ResolvedConfig
  return {
    name: 'pwa',
    apply: 'build',
    configResolved(resolved) {
      config = resolved
    },
    transformIndexHtml() {
      return [{ tag: 'link', attrs: { rel: 'manifest', href: '/manifest.webmanifest' } }]
    },
    async writeBundle() {
      // 主程式與公開資產寫入後，再將預快取清單和 Workbox 打包成單一傳統腳本。
      const outDir = resolve(config.root, config.build.outDir)
      const entries = precacheEntries(outDir, config.build.assetsDir)
      await build({
        root: config.root,
        configFile: false,
        publicDir: false,
        logLevel: config.logLevel,
        define: {
          'process.env.NODE_ENV': JSON.stringify('production'),
          __PRECACHE__: JSON.stringify(entries),
        },
        build: {
          outDir,
          emptyOutDir: false,
          lib: { entry: resolve(config.root, 'src/sw.ts'), name: 'sw', formats: ['iife'], fileName: () => 'sw.js' },
        },
      })
    },
  }
}

export default defineConfig({
  plugins: [vue(), pwa()],
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
  },
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src'),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:5000',
        changeOrigin: true,
      },
      '/hubs': {
        target: 'http://localhost:5000',
        ws: true,
        changeOrigin: true,
      },
    },
  },
})
