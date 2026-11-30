// 管理后台的个人规范库统计：用户页（文件数、页数、处理状态、OCR 页数）、概览页（引用了个人库的回答与其余回答分开）、日志详情只遮住个人库部分。
// 后端返回的数字用 docs/个人规范库接口示例/ 里的真实示例（40、41、42）注入；演示库本身没有个人库数据。
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type Page } from '@playwright/test'
import { CONFLICT, LIB_TEXTS, libExample } from '../helpers'

// 截图（供审阅）：
const OUT = process.env.LIB_SCREEN_DIR ? path.join(process.env.LIB_SCREEN_DIR, '管理后台') : path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../eval/results/ui_screens_个人规范库_20261029/管理后台')
fs.mkdirSync(OUT, { recursive: true })
async function shot(page: Page, name: string, tall = false) {
  const vp = page.viewportSize()!
  if (tall) { await page.setViewportSize({ width: vp.width, height: 1500 }); await page.waitForTimeout(250) }
  await page.screenshot({ path: path.join(OUT, name + '.png') })
  if (tall) await page.setViewportSize(vp)
}

const USER = 'admin'
const PASS = process.env.E2E_ADMIN_PASSWORD!

async function login(page: Page) {
  await page.goto('/admin')
  await page.getByTestId('admin-username').fill(USER)
  await page.getByTestId('admin-password').fill(PASS)
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-app')).toBeVisible()
}

test.describe.configure({ mode: 'serial' })

test('用户管理：每个用户显示个人库文件数、总页数、处理状态、OCR 页数；没有查看或下载文件内容的入口', async ({ page }) => {
  const users = libExample('40_')
  await page.route(u => u.pathname === '/api/admin/users', r => r.fulfill({ json: users }))
  await login(page)
  await page.getByTestId('nav-users').click()
  await expect(page.getByTestId('user-row')).toHaveCount(1)
  const cell = page.getByTestId('user-library')
  await expect(cell.getByTestId('user-library-docs')).toHaveText('6 本 · 31 页')
  await expect(cell.getByTestId('user-library-ocr')).toHaveText('OCR 12 页')
  await expect(cell.getByTestId('user-library-status')).toHaveText('待确认 3　可用 1　失败 1　已收录于官方库 1')
  // 只有数量：没有文件名，没有任何链接、按钮、下载
  await expect(cell.locator('a, button')).toHaveCount(0)
  await expect(page.locator('a[download], a[href*="/api/library"]')).toHaveCount(0)
  await shot(page, 'LA1_用户与邀请码_个人库统计')
})

test('用户管理：没有个人库文件的用户显示"—"（真实后端、演示库）', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-users').click()
  await expect(page.getByTestId('user-row').first()).toBeVisible()
  const none = page.getByTestId('user-library-none')
  expect(await none.count()).toBe(await page.getByTestId('user-row').count())
  const api = await (await page.request.get('/api/admin/users')).json()
  expect(api.users.every((u: { personal_library: { docs: number } }) => u.personal_library.docs === 0)).toBe(true)
})

test('概览：增加"引用了个人库的回答"数量、好评率、问题解决率，与官方库回答分开展示', async ({ page }) => {
  const o = libExample('41_')
  o.by_source.personal = { ...o.by_source.personal, answers: 25, up: 15, down: 5,
    good_rate: { num: 15, den: 20, rate: 0.75, small: false }, sessions: 12,
    resolution: { rate: { num: 6, den: 8, rate: 0.75, small: true }, resolved: 6, partial: 1, unresolved: 1, skipped: 2, confirmed: 8 } }
  await page.route(u => u.pathname === '/api/admin/overview', r => r.fulfill({ json: o }))
  await login(page)
  await page.getByTestId('range-all').click()
  const by = page.getByTestId('by-source')
  await expect(by).toBeVisible()
  const p = page.getByTestId('src-personal')
  const off = page.getByTestId('src-official')
  await expect(p).toContainText('引用了个人库的回答')
  await expect(p.getByTestId('src-personal-answers')).toContainText('25')
  await expect(p.getByTestId('src-personal-sessions')).toContainText('12')
  await expect(p.getByTestId('src-personal-good-r')).toContainText('75.0%')
  await expect(p.getByTestId('src-personal-good-r-frac')).toHaveText('15 / 20')
  await expect(p.getByTestId('src-personal-resolution-r')).toContainText('75.0%')
  await expect(p.getByTestId('src-personal-resolution-r-frac')).toHaveText('6 / 8')
  await expect(p.getByTestId('src-personal-resolution-r-small')).toHaveText('样本较少，仅供参考')
  await expect(p.getByTestId('src-personal-resolution')).toContainText('部分解决 1 / 未解决 1 / 跳过 2')
  // 官方库回答单独一栏，数字互不混淆
  await expect(off).toContainText('其余回答')
  await expect(off.getByTestId('src-official-answers')).toContainText('1')
  await expect(off.getByTestId('src-official-good-r')).toContainText('—')
  await by.scrollIntoViewIfNeeded()
  await shot(page, 'LA2_概览_引用了个人库的回答_与官方库回答分开', true)
})

test('概览：真实后端的 by_source 与页面一致（演示库没有个人库回答）', async ({ page }) => {
  await login(page)
  await page.getByTestId('range-all').click()
  const o = await (await page.request.get('/api/admin/overview?range=all')).json()
  await expect(page.getByTestId('src-personal-answers')).toHaveText('回答数' + o.by_source.personal.answers)
  await expect(page.getByTestId('src-official-answers')).toHaveText('回答数' + o.by_source.official.answers)
  expect(o.by_source.personal.answers).toBe(0)
  expect(o.by_source.official.answers).toBe(o.answers)
})

test('日志详情：个人库部分后端已遮住，前端只显示"来自用户上传文件，后台不显示"，官方部分照常', async ({ page }) => {
  const d = libExample('42_')
  const hidden = '来自用户上传文件，后台不显示'
  // 示例 42 的官方引用与回答文字换成与楼梯梯段净宽相关的官方条文（GB 55038-2025 第 4.2.2 条），与截图里的冲突示例一致
  d.result.citations[0] = CONFLICT.official
  d.result.structured.points[0].text = CONFLICT.official_point

  await page.route(u => /^\/api\/admin\/logs\/\d+$/.test(u.pathname), r => r.fulfill({ json: d }))
  await login(page)
  await page.getByTestId('nav-logs').click()
  await page.getByTestId('log-row').first().click()
  const ans = page.getByTestId('d-answer')
  await expect(ans).toBeVisible()
  await expect(ans.getByTestId('point')).toHaveCount(2)
  await expect(ans.getByTestId('point').nth(1)).toHaveText(new RegExp(hidden))
  await expect(ans.getByTestId('hidden-note')).toHaveText(hidden)
  await expect(ans.getByTestId('ref-c2')).toContainText(hidden)
  // 官方引用的原文照常显示
  await ans.getByTestId('toggle-refs').click()
  await expect(ans.getByTestId('ref-c1')).toContainText('GB 55038-2025')
  await expect(ans.getByTestId('quote')).toContainText('梯段净宽不应小于1.10m')
  // 只改后台显示：后台看到的是用户的回答，提示写"依据为用户上传的文件"（用户端仍是接口原文"依据为你上传的文件"）
  await expect(ans.getByTestId('personal-note')).toHaveText(LIB_TEXTS.personal_note.replace('你上传', '用户上传'))
  await expect(ans.getByTestId('personal-note')).toHaveText('依据为用户上传的文件，未经校对，请核对原文')
  // 页面上没有个人库的任何内容
  const body = await page.getByTestId('log-detail').innerText()
  expect(body).not.toContain('测试建筑设计规范')
  expect(body).not.toContain('GB 59999')
  await shot(page, 'LA3_日志详情_只遮住个人库部分_官方部分照常', true)
})
