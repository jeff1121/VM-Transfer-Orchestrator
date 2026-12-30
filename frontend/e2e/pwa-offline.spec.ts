import { test, expect } from '@playwright/test'
import { cp, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { build, preview } from 'vite'

test('正式版離線導覽與自動更新：同一瀏覽器依序使用兩版離線頁', async ({ page, context }, testInfo) => {
  test.setTimeout(90_000)
  // CI 不預先建置 dist；只在測試目錄複製公開資產，以可見文字區別兩次正式建置。
  const publicDir = testInfo.outputPath('public')
  const outDir = testInfo.outputPath('dist')
  await cp('public', publicDir, { recursive: true })
  const offlineFile = join(publicDir, 'offline.html')
  const original = await readFile(offlineFile, 'utf8')
  async function deploy(version: string) {
    await writeFile(offlineFile, original.replace('</body>', `<p>${version}</p></body>`))
    await build({ publicDir, build: { outDir }, logLevel: 'error' })
  }
  await deploy('第一版')
  const server = await preview({
    configFile: false, // 不繼承開發環境的 API 與訊息代理。
    build: { outDir },
    preview: { host: '127.0.0.1', port: 0, open: false },
  })
  try {
    const address = server.httpServer.address()
    if (!address || typeof address === 'string') throw new Error('本機預覽服務沒有連接埠')
    const origin = `http://127.0.0.1:${address.port}`
    await page.goto(`${origin}/login`)
    await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller))
    const probe = await context.newPage()
    async function verifyOffline(path: string, version: string) {
      await context.setOffline(true)
      try {
        const response = await probe.goto(`${origin}/${path}`)
        expect(response?.status()).toBe(200)
        expect(response?.fromServiceWorker()).toBe(true)
        await expect(probe.getByRole('heading', { name: '目前離線' })).toBeVisible()
        await expect(probe.getByText(version, { exact: true })).toBeVisible()
      } finally {
        await context.setOffline(false)
      }
    }
    await verifyOffline('offline-first', '第一版')
    await deploy('第二版')
    // 只要求瀏覽器檢查更新；由產品自行接管現有分頁並重新載入，不手動啟用新版本。
    await Promise.all([
      page.waitForEvent('framenavigated', frame => frame === page.mainFrame()),
      probe.evaluate(async () => { await (await navigator.serviceWorker.ready).update() }),
    ])
    await verifyOffline('offline-second', '第二版')
  } finally {
    await server.close()
  }
})
