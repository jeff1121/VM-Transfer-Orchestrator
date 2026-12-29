import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { precachedPaths } from './pwa-assets.test.mjs'

const included = ['a/same.js', 'b/same.js', 'deep/nested/page.html', 'style.css']
const excluded = ['.hidden.js', 'notes.txt', 'style.css.map', 'icon.svg', 'data.json']

for (const path of ['../', '../../templates/Frontend-Templete/']) {
  const root = fileURLToPath(new URL(path, import.meta.url))
  test(`${path}：同名不同路徑各收一次，排除隱藏檔及清單外副檔名`, async t => {
    const temp = await mkdtemp(join(tmpdir(), 'pwa-fixture-'))
    t.after(() => rm(temp, { recursive: true, force: true }))
    const publicDir = join(temp, 'public')
    const outDir = join(temp, 'dist')
    await cp(join(root, 'public'), publicDir, { recursive: true })
    for (const file of [...included, ...excluded]) {
      const target = join(publicDir, 'fixtures', file)
      await mkdir(dirname(target), { recursive: true })
      await writeFile(target, '/* fixture */')
    }

    // 各自由專案目錄載入已鎖定的 Vite 與原設定，只替換測試輸入及輸出位置。
    execFileSync(process.execPath, ['--input-type=module', '-e', `
      import { build } from 'vite'
      await build({ publicDir: process.argv[1], build: { outDir: process.argv[2] } })
    `, publicDir, outDir], { cwd: root, timeout: 90000 })
    for (const file of [...included, ...excluded]) {
      assert.equal(await readFile(join(outDir, 'fixtures', file), 'utf8'), '/* fixture */')
    }
    const urls = (await precachedPaths(outDir)).filter(url => url.startsWith('fixtures/'))
    assert.deepEqual(urls.sort(), included.map(file => `fixtures/${file}`).sort())
  })
}
