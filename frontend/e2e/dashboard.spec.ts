import { test, expect } from '@playwright/test'

// Dashboard 頁面測試
test.describe('Dashboard', () => {
  test.beforeEach(async ({ page }) => {
    // 模擬 token 直接注入 localStorage（跳過實際 API 呼叫）
    await page.addInitScript(() => {
      localStorage.setItem('vmto_token', 'test-token')
      localStorage.setItem('vmto_role', 'Admin')
      localStorage.setItem('vmto_user', 'admin')
    })
  })

  test('應顯示 Dashboard 標題', async ({ page }) => {
    await page.goto('/')
    // 檢查頁面標題或主要元素
    await expect(page.locator('h1, .hero-title').first()).toBeVisible({ timeout: 5000 })
  })

  test('應包含導航選項', async ({ page }) => {
    await page.goto('/')
    // 應有連結到主要功能頁面
    const nav = page.locator('.sidebar-nav')
    await expect(nav).toBeVisible({ timeout: 5000 })
  })
})
