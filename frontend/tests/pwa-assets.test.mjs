import assert from 'node:assert/strict'
import { readdir } from 'node:fs/promises'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { chromium } from '@playwright/test'
import { preview } from 'vite'

// 直接觀察瀏覽器安裝後的快取內容，不解析生成器的原始碼、變數名或壓縮格式。
export async function precachedPaths(outDir) {
  const server = await preview({
    configFile: false,
    build: { outDir },
    preview: { host: '127.0.0.1', port: 0, open: false },
  })
  let browser
  try {
    const origin = `http://127.0.0.1:${server.httpServer.address().port}`
    browser = await chromium.launch()
    const page = await browser.newPage()
    await page.context().route('**/*', route =>
      new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
    // 不啟動應用程式，以免執行期快取混入預快取清單。
    await page.goto(`${origin}/offline.html`)
    await page.evaluate(async () => { await navigator.serviceWorker.register('/sw.js') })
    await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller))
    return await page.evaluate(async () => {
      const urls = []
      for (const name of await caches.keys()) {
        const cache = await caches.open(name)
        for (const request of await cache.keys()) {
          const url = new URL(request.url)
          if (url.origin !== location.origin) throw new Error(`非本站資產：${url.origin}`)
          urls.push(url.pathname.slice(1))
        }
      }
      return urls
    })
  } finally {
    await browser?.close()
    await server.close()
  }
}

// 先分別執行兩套 npm run build。以基準版的邏輯檔名比對，不鎖定內容雜湊。
const shared = [
  'index.html', 'offline.html', 'manifest.webmanifest',
  ...['index', 'DashboardView', 'LoginView', 'NeuSelect', 'SettingsView']
    .flatMap(name => [`assets/${name}.js`, `assets/${name}.css`]),
  'assets/_plugin-vue_export-helper.js', 'assets/workbox-window.prod.es5.js',
]
const projects = [
  ['主站', '../dist/', [
    'pwa-icon.svg', 'assets/connections.js', 'assets/jobs.js', 'assets/useSignalR.js',
    'assets/rolldown-runtime.js',
    ...['AuditView', 'ConnectionsView', 'JobDetailView', 'NewJobView']
      .flatMap(name => [`assets/${name}.js`, `assets/${name}.css`]),
  ]],
  ['範本', '../../templates/Frontend-Templete/dist/', ['favicon.png', 'logo.png']],
]

// 邊界測試只匯入上方工具，不重複登記本檔測試。
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  for (const [name, path, extra] of projects) {
    test(`${name}：正式建置的預快取資產與基準一致，且皆有對應實體檔案`, async () => {
      const dist = fileURLToPath(new URL(path, import.meta.url))
      const urls = await precachedPaths(dist)
      const files = new Set((await readdir(dist, { recursive: true })).map(file => file.replaceAll('\\', '/')))
      for (const url of urls) assert.ok(files.has(url), `找不到 ${url}`)
      const logical = urls.map(url => url.replace(/-[\w-]{8}(?=\.(?:js|css)$)/, ''))
      assert.deepEqual(logical.sort(), [...shared, ...extra].sort())
    })
  }
}
