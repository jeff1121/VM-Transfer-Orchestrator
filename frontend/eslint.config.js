import js from '@eslint/js'
import { defineConfig, globalIgnores } from 'eslint/config'
import vue from 'eslint-plugin-vue'
import globals from 'globals'
import ts from 'typescript-eslint'

export default defineConfig([
  globalIgnores(['dist/', 'playwright-report/', 'test-results/']),
  js.configs.recommended,
  {
    files: ['**/*.{ts,tsx,mts,cts,vue}'],
    extends: [ts.configs.recommended],
  },
  {
    files: ['**/*.vue'],
    extends: [vue.configs['flat/recommended']],
    // 保留 Vue 的範本解析器，僅將指令碼交給 TypeScript 解析。
    languageOptions: { parserOptions: { parser: ts.parser } },
  },
  {
    files: ['**/*.jsx'],
    languageOptions: { parserOptions: { ecmaFeatures: { jsx: true } } },
  },
  {
    files: ['{src,public}/**/*.{js,jsx,mjs,cjs,ts,tsx,mts,cts,vue}'],
    languageOptions: {
      // vite.config.ts 在建置時以套件版本取代此常數。
      globals: { ...globals.browser, __APP_VERSION__: 'readonly' },
    },
  },
  {
    files: ['*.config.{js,mjs,cjs,ts,mts,cts}', '{tests,e2e}/**/*.{js,mjs,cjs,ts,mts,cts}'],
    languageOptions: { globals: globals.node },
  },
  {
    // Playwright 的 page.evaluate 回呼在瀏覽器內執行。
    files: ['e2e/**/*.spec.ts', 'tests/pwa-assets.test.mjs'],
    languageOptions: { globals: globals.browser },
  },
])
