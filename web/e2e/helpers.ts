import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'

export const MOCK = 'http://127.0.0.1:8765'
export const CODE = 'TEST-0001'
export const USER = 'lin_arch'
export const PASSWORD = 'lin-arch-2026'

export async function reset(request: APIRequestContext, config: Record<string, unknown> = {}) {
  await request.post(`${MOCK}/__mock/reset`)
  if (Object.keys(config).length) await request.post(`${MOCK}/__mock/config`, { data: config })
}

export async function login(page: Page, username = USER, password = PASSWORD) {
  await page.goto('/')
  await page.getByTestId('username-input').fill(username)
  await page.getByTestId('password-input').fill(password)
  await page.getByTestId('login-submit').click()
  await expect(page.getByTestId('chat-page')).toBeVisible()
}

export async function ask(page: Page, text: string) {
  await page.getByTestId('input').fill(text)
  await page.getByTestId('send').click()
}

export async function lastAnswer(page: Page) {
  const loc = page.getByTestId('assistant-msg').last()
  await expect(loc).toBeVisible()
  return loc
}

export async function feedbackLog(request: APIRequestContext) {
  return (await (await request.get(`${MOCK}/__mock/state`)).json()).feedback as { session_id: string; turn_id: number; rating: number; reason: string }[]
}

/** 提问并等到本轮回答出现（连续提问时使用：回答出来之前发送按钮是禁用的） */
export async function askAndWait(page: Page, text: string) {
  const n = await page.getByTestId('assistant-msg').count()
  await ask(page, text)
  await expect(page.getByTestId('assistant-msg')).toHaveCount(n + 1)
}

/** 点左栏"新建窗口"（手机：先打开左栏抽屉）。对话有回答且还没确认解决情况时会先出现确认提示，这里选"跳过"后继续，并等到空白新对话出现。 */
export async function newChat(page: Page, tap = false) {
  if (tap) {        // 手机：左栏在抽屉里
    await page.getByTestId('open-drawer').tap()
    await page.getByTestId('new-chat').tap()
  } else await page.getByTestId('new-chat').click()
  await expect(page.getByTestId('empty-hello')).toBeVisible()
}

/** 点历史列表里的一项切换对话；当前对话未确认时先出现确认提示，选"跳过"后再切换。 */
export async function openHistory(page: Page, item: Locator, tap = false) {
  const b = item.getByRole('button').first()
  if (tap) await b.tap(); else await b.click()
}

/** 退出登录：左下角账号 → 个人中心 → 退出登录（阶段 2） */
export async function logout(page: Page) {
  await page.getByTestId('open-account').click()
  await expect(page.getByTestId('account-page')).toBeVisible()
  await page.getByTestId('logout').click()
}

/* ---------- 图纸自查 ---------- */
/** 轮询间隔缩到 80 毫秒（页面里的 window.__JZ_POLL_MS 测试钩子），必须在打开页面之前调用 */
export async function fastPoll(page: Page) {
  await page.addInitScript(() => { (window as unknown as { __JZ_POLL_MS: number }).__JZ_POLL_MS = 80 })
}

export async function mockConfig(request: APIRequestContext, cfg: Record<string, unknown>) {
  await request.post(`${MOCK}/__mock/config`, { data: cfg })
}

/** 模拟后端直接播种一份图纸任务（name 里的关键词决定场景，见 mock-server.mjs），返回 task_id */
export async function seedDrawing(request: APIRequestContext, body: Record<string, unknown>) {
  return (await (await request.post(`${MOCK}/__mock/drawing`, { data: body })).json()).task_id as string
}

export async function mockState(request: APIRequestContext) {
  return (await request.get(`${MOCK}/__mock/state`)).json()
}

export const dwg = (name = 'a.dwg', size = 2048) => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.alloc(size, 65) })

/** 进入图纸自查上传页（阶段 2 没有表头入口：真实入口是新窗口选图纸，这里直接改地址 #/drawing，与"新的检查"同一页），等上传页出现 */
export async function openDrawingPage(page: Page) {
  await page.evaluate(() => { location.hash = '#/drawing' })
  await expect(page.getByTestId('drawing-upload')).toBeVisible()
  await expect(page.getByTestId('dropzone')).toBeVisible()
}

/** 用模拟图纸与定位图，在管理后台的只读页测试规则详情。 */
export async function openReadOnlyRules(page: Page, taskId: string) {
  // 先取得模拟后端的用户会话，供图纸和定位图请求使用。
  await login(page)
  const logs = JSON.parse(fs.readFileSync(new URL('../../docs/图纸自查接口示例/51_管理后台日志_图纸_GET_admin_logs.json', import.meta.url), 'utf8'))
  await page.route((u => u.pathname === '/api/admin/logs'), route => route.fulfill({ json: logs }))
  await page.route(/\/api\/admin\/drawing\/check\/[^/?]+$/, async route => {
    const result = await page.request.get(`${MOCK}/api/drawing/check/${taskId}`)
    expect(result.ok()).toBe(true)
    await route.fulfill({ response: result })
  })
  await page.route(/\/api\/drawing\/check\/[^/]+\/figures\/[^/]+\.svg$/, async route => {
    const figure = await page.request.get(MOCK + new URL(route.request().url()).pathname)
    await route.fulfill({ response: figure })
  })
  await page.goto('http://127.0.0.1:4198/admin')
  await page.getByTestId('admin-username').fill('admin')
  await page.getByTestId('admin-password').fill(process.env.E2E_ADMIN_PASSWORD!)
  await page.getByTestId('admin-login-submit').click()
  await page.getByTestId('nav-logs').click()
  await page.getByTestId('f-module').selectOption('drawing')
  await page.getByTestId('f-drawing-status').selectOption('done')
  await page.getByTestId('apply').click()
  await page.getByTestId('log-row').filter({ hasText: '计入额度' }).click()
  const result = page.getByTestId('admin-result')
  await expect(result.getByTestId('drawing-result')).toHaveAttribute('data-readonly', '1')
  await result.getByTestId('by-rule-toggle').click()
  await expect(result.getByTestId('by-rule')).toBeVisible()
}

/** 版本下拉（前端打磨第二轮 P3）：点当前版本按钮展开"原始识别 / 第 n 次修正"，再选第 v 项 */
export async function pickVersion(page: Page, v: number, revision = 1) {
  if (!(await page.getByTestId('version-switch').count())) await page.getByTestId(`revision-${revision}`).click()
  await page.getByTestId(`version-${v}`).click()
}

/** 在上传页选文件、勾选隐私说明、开始检查，返回新任务的 task_id（取自地址栏） */
export async function startCheck(page: Page, file = dwg()) {
  await page.getByTestId('file-input').setInputFiles(file)
  await page.getByTestId('agree-privacy').check()
  await page.getByTestId('start-check').click()
  await expect(page).toHaveURL(/#\/drawing\/[^/]+$/)
  return decodeURIComponent(new URL(page.url()).hash.replace('#/drawing/', ''))
}

/* ---------- 个人规范库 ---------- */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const EXAMPLE_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../docs/个人规范库接口示例')
/** 读 docs/个人规范库接口示例/ 里以 prefix 开头的示例 JSON（如 '01_'） */
export function libExample(prefix: string) {
  const f = fs.readdirSync(EXAMPLE_DIR).find(n => n.startsWith(prefix))!
  return JSON.parse(fs.readFileSync(path.join(EXAMPLE_DIR, f), 'utf-8'))
}
export const LIB_TEXTS = libExample('01_').texts
/** 冲突示例的素材（fixtures/conflict.json）：官方条文取自校对库 v2 的 GB 55038-2025 第 4.2.2 条，个人库条文是 2.2.2 */
export const CONFLICT = JSON.parse(fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'fixtures/conflict.json'), 'utf-8'))

export const pdf = (name = '规范.pdf', size = 4096) => ({ name, mimeType: 'application/pdf', buffer: Buffer.alloc(size, 65) })

export type SeedDoc = { name?: string; scenario?: string; confirmed?: boolean; info?: Record<string, string>; id?: string; phase?: string; pages?: number }
/** 模拟后端直接播种个人规范库文件（终态），返回 doc_id 列表 */
export async function seedLib(request: APIRequestContext, docs: SeedDoc[]) {
  return (await (await request.post(`${MOCK}/__mock/library`, { data: { docs } })).json()).ids as string[]
}

/** 进入"我的规范库"（点历史栏底部的入口） */
export async function openLibrary(page: Page) {
  await page.getByTestId('open-library').click()
  await expect(page.getByTestId('library-page')).toBeVisible()
}

/** 图片已加载（有真实宽度，不是裂图） */
export async function imgLoaded(loc: Locator) {
  await expect.poll(() => loc.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth > 0)).toBe(true)
}

/** 页面没有横向滚动条 */
export async function noHScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
}

/** 阶段 3 任务 ③：结果页右上卡片默认是"功能分区"；问题清单、修正项、复查摘要都在"问题清单"标签里，这里切过去（结果页已显示后调用） */
export async function toIssues(page: Page) {
  await page.getByTestId('tab-issues').click()
  await expect(page.getByTestId('result-card')).toHaveAttribute('data-tab', 'issues')
}
