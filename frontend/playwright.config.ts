import { defineConfig, devices } from '@playwright/test'

const devServerURL = 'http://localhost:5173'
const baseURL = process.env.PLAYWRIGHT_BASE_URL || devServerURL

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: 'html',
  use: {
    baseURL,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  // 預設以同一網址等待 Vite 就緒及導覽；明確指定其他測試環境時不另啟服務。
  webServer: baseURL !== devServerURL ? undefined : {
    command: 'npm run dev',
    url: devServerURL,
    reuseExistingServer: !process.env.CI,
    timeout: 30000,
  },
})
