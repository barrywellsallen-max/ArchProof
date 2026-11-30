// 阶段 6 任务 ②（画板 Ⓗ S6Notice、Ⓘ AdminTime）：规范时效监测前端。模拟后端（mock-stage6.mjs，接口字段按 docs/阶段6方案_规范时效监测.md 第 10 节）。
// 覆盖：后台"规范时效"页（抓取状态、立即抓取与 429、三个标签、忽略 / 确认 / 已写入、409）、概览页连续失败提示、
// 用户端规范清单的"时效"列与展开（在线 / 本地、本地"已处理，不再提示"）、回答里的提示块；**没有公告时上述新元素都不出现**。
// 截图存 （见该目录的说明.md）；设 E2E_SHOT_DIR 可改目录。
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, ask, lastAnswer, login, reset } from '../helpers'

const SHOT_DIR = process.env.E2E_SHOT_DIR || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../eval/results/ui_screens_stage6_tmp')
async function shot(page: Page, name: string) {
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) })
}

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })
const now = () => Date.now() / 1000
const F16 = 'GB 50016-2014（2018年版）'

// 演示数据：只在测试里出现，不进产品代码
const NOTICES = [
  { id: 1, title: '关于发布国家标准《建筑设计防火规范》局部修订的公告', change_type: '局部修订', published_date: '2026-11-19', publisher: '住房和城乡建设部',
    affected: [{ code: F16, name: '建筑设计防火规范', qa_enabled: true }], match: ['公告标题含规范编号与名称，与清单一致'], attachments: [{ name: '局部修订条文.pdf', url: 'https://example.test/a1.pdf' }] },
  { id: 2, title: '关于发布国家标准《无障碍设计规范》的公告', change_type: '新版', published_date: '2026-11-18', publisher: '住房和城乡建设部',
    affected: [{ code: 'GB 50763-2012', name: '无障碍设计规范', qa_enabled: true }], match: ['公告中的规范名称与清单一致，编号年份不同'] },
  { id: 3, title: '关于发布行业标准《城市道路工程设计规范》局部修订的公告', change_type: '局部修订', published_date: '2026-11-19', publisher: '住房和城乡建设部', related: false, status: 'unrelated', affected: [], match: [] },
]
const WATCH_OK = { last_run: { started_at: now() - 3600, finished_at: now() - 3600, ok: true, error_kind: null, message: '', new_count: 3, related_count: 2 }, last_success_at: now() - 3600, consecutive_failures: 0 }
const failWatch = (n: number) => ({ last_run: { started_at: now() - 600, finished_at: now() - 600, ok: false, error_kind: 'parse', message: '解析不到公告列表', new_count: 0, related_count: 0 }, last_success_at: now() - 86400 * 3, consecutive_failures: n })

async function adminLogin(page: Page) {
  await page.goto('/admin')
  await page.getByTestId('admin-username').fill('admin')
  await page.getByTestId('admin-password').fill('e2e-admin-pass')
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-app')).toBeVisible()
}
const openRegWatch = async (page: Page) => { await page.getByTestId('nav-regwatch').click(); await expect(page.getByTestId('reg-watch-page')).toBeVisible() }

test.beforeEach(async ({ request }) => { await reset(request) })

/* ---------- 后台 ---------- */
test('后台：导航有"规范时效"；没有公告时只有"尚未抓取过"与空列表', async ({ page }) => {
  await adminLogin(page)
  await expect(page.getByTestId('nav-regwatch')).toHaveText('规范时效')
  await openRegWatch(page)
  await expect(page.getByTestId('rw-result')).toHaveText('尚未抓取过')
  await expect(page.getByTestId('rw-freq')).toHaveText('每周自动抓取一次')
  await expect(page.getByTestId('rw-empty')).toHaveText('没有待确认的公告')
  await expect(page.getByTestId('notice-item')).toHaveCount(0)
})

test('后台：抓取状态、三个标签、公告详情（变化类型 / 来源 / 匹配依据 / 影响 / 附件 / 原文链接 / 页底说明）', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { watch: WATCH_OK, notices: NOTICES })
  await adminLogin(page)
  await openRegWatch(page)
  await expect(page.getByTestId('rw-result')).toContainText('抓取成功')
  await expect(page.getByTestId('rw-counts')).toHaveText('新公告 3 条，其中与清单相关 2 条')
  await expect(page.getByTestId('rw-source')).toHaveAttribute('href', /^https:\/\//)
  // 待确认：只有 1、2；无关的 3 不在
  await expect(page.getByTestId('notice-item')).toHaveCount(2)
  const detail = page.getByTestId('rw-detail')
  await expect(detail).toContainText('关于发布国家标准《建筑设计防火规范》局部修订的公告')
  await expect(page.getByTestId('d-type')).toHaveText('局部修订')
  await expect(page.getByTestId('d-src')).toContainText('住房和城乡建设部')
  await expect(page.getByTestId('d-src')).toContainText('2026-11-19')
  await expect(page.getByTestId('d-match')).toContainText('与清单一致')
  await expect(page.getByTestId('d-impact')).toContainText(`《建筑设计防火规范》（${F16}） · 参与问答检索`)
  await expect(page.getByTestId('d-attach').getByRole('link')).toHaveText('局部修订条文.pdf')
  const link = page.getByTestId('open-notice')
  await expect(link).toHaveText('打开公告原文')
  await expect(link).toHaveAttribute('href', 'https://example.test/notice/1')
  await expect(link).toHaveAttribute('target', '_blank')
  await expect(detail).toContainText('只提醒、不自动改库：确认后按「修改条文 → 重建知识库」的流程写入，条文编号、数值、时效都以公告原文和 PDF 为准。')
  await expect(page.getByTestId('act-ignore')).toHaveText('与本库无关，忽略')
  await expect(page.getByTestId('act-confirm')).toHaveText('确认有效，进入写入流程')
  await expect(page.getByTestId('act-written')).toHaveCount(0)
  await shot(page, '01_后台规范时效_待确认')
  // 切换第二条
  await page.getByTestId('notice-item').nth(1).click()
  await expect(page.getByTestId('d-type')).toHaveText('新版')
  // 全部公告：含无关的 3；无关的没有任何按钮
  await page.getByTestId('rw-tab-all').click()
  await expect(page.getByTestId('notice-item')).toHaveCount(3)
  await page.getByTestId('notice-item').nth(2).click()
  await expect(page.getByTestId('d-impact')).toHaveText('不在本库清单')
  await expect(page.getByTestId('act-ignore')).toHaveCount(0)
  await expect(page.getByTestId('act-confirm')).toHaveCount(0)
  // 已处理：现在还没有
  await page.getByTestId('rw-tab-done').click()
  await expect(page.getByTestId('rw-empty')).toBeVisible()
})

test('后台：忽略、确认有效、已写入的流转，操作后刷新列表', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { watch: WATCH_OK, notices: NOTICES })
  await adminLogin(page)
  await openRegWatch(page)
  // 1 忽略：待确认剩 1 条（自动选中下一条）
  await page.getByTestId('act-ignore').click()
  await expect(page.getByTestId('notice-item')).toHaveCount(1)
  await expect(page.getByTestId('d-type')).toHaveText('新版')
  // 2 确认有效：待确认清空
  await page.getByTestId('act-confirm').click()
  await expect(page.getByTestId('rw-empty')).toBeVisible()
  // 已处理标签：两条，状态分别是已忽略、核对中
  await page.getByTestId('rw-tab-done').click()
  await expect(page.getByTestId('notice-item')).toHaveCount(2)
  await expect(page.getByTestId('notice-item').nth(0).getByTestId('notice-status')).toHaveText('已忽略')
  await expect(page.getByTestId('notice-item').nth(1).getByTestId('notice-status')).toHaveText('核对中')
  await expect(page.getByTestId('d-done-text')).toContainText('已忽略：不改动规范库')
  await expect(page.getByTestId('act-written')).toHaveCount(0)
  await page.getByTestId('notice-item').nth(1).click()
  await expect(page.getByTestId('d-done-text')).toContainText('进入写入流程')
  await expect(page.getByTestId('act-ignore')).toHaveCount(0)
  await shot(page, '02_后台规范时效_已处理')
  // 已写入：核对中 → 已写入，按钮消失
  await page.getByTestId('act-written').click()
  await expect(page.getByTestId('notice-item').nth(1).getByTestId('notice-status')).toHaveText('已写入')
  await expect(page.getByTestId('act-written')).toHaveCount(0)
  await expect(page.getByTestId('d-by')).toContainText('admin')
  const log = await (await request.get(`${MOCK}/__mock/stage6`)).json()
  expect(log.acts).toEqual([{ id: 1, act: 'ignore', from: 'pending' }, { id: 2, act: 'confirm', from: 'pending' }, { id: 2, act: 'written', from: 'checking' }])
})

test('后台：状态已被别处改过时点操作 → 409 提示并刷新列表', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { watch: WATCH_OK, notices: NOTICES })
  await adminLogin(page)
  await openRegWatch(page)
  await expect(page.getByTestId('notice-item')).toHaveCount(2)
  // 页面还停在旧列表时，第 1 条已被别人忽略
  await post(request, '/__mock/stage6', { notices: [{ ...NOTICES[0], status: 'ignored' }, NOTICES[1]] })
  await page.getByTestId('act-confirm').click()
  await expect(page.getByTestId('rw-act-err')).toHaveText('这条公告的状态已经变了，列表已刷新')
  await expect(page.getByTestId('notice-item')).toHaveCount(1)       // 刷新后待确认只剩第 2 条
})

test('后台：立即抓取成功刷新状态；1 小时内再点 → 429 提示', async ({ page, request }) => {
  await adminLogin(page)
  await openRegWatch(page)
  await expect(page.getByTestId('rw-result')).toHaveText('尚未抓取过')
  await page.getByTestId('rw-run').click()
  await expect(page.getByTestId('rw-run-msg')).toHaveText('已触发抓取，状态已刷新')
  await expect(page.getByTestId('rw-result')).toContainText('抓取成功')
  await expect(page.getByTestId('rw-counts')).toHaveText('新公告 2 条，其中与清单相关 1 条')
  await page.getByTestId('rw-run').click()
  await expect(page.getByTestId('rw-run-msg')).toHaveText('1 小时内只能手动抓取一次')
  expect((await (await request.get(`${MOCK}/__mock/stage6`)).json()).runs).toBe(2)
})

test('后台：抓取失败显示原因与上次成功时间；概览页连续失败 ≥ 2 次才出现红色提示', async ({ page, request }) => {
  // 连续失败 1 次：规范时效页显示失败，概览页不提示
  await post(request, '/__mock/stage6', { watch: failWatch(1), notices: NOTICES })
  await adminLogin(page)
  await expect(page.getByTestId('overview')).toBeVisible()
  await expect(page.getByTestId('m-turns')).toBeVisible()
  await expect(page.getByTestId('reg-watch-alert')).toHaveCount(0)
  await openRegWatch(page)
  await expect(page.getByTestId('rw-result')).toContainText('抓取失败（页面结构变化，解析不到公告）：解析不到公告列表')
  await expect(page.getByTestId('rw-fails')).toHaveText('已连续失败 1 次')
  await expect(page.getByTestId('rw-last-success')).not.toContainText('还没有成功过')
  // 连续失败 2 次：概览页顶部红色提示，链接到规范时效页
  await post(request, '/__mock/stage6', { watch: failWatch(2) })
  await page.getByTestId('nav-overview').click()
  const alert = page.getByTestId('reg-watch-alert')
  await expect(alert).toBeVisible()
  await expect(alert).toContainText('已连续失败 2 次')
  await expect(page.getByTestId('reg-watch-alert-error')).toContainText('解析不到公告列表')
  await expect(page.getByTestId('reg-watch-alert-last')).toContainText('上次成功：')
  await shot(page, '03_后台概览_连续失败提示')
  await page.getByTestId('reg-watch-alert-link').click()
  await expect(page.getByTestId('reg-watch-page')).toBeVisible()
  await shot(page, '04_后台规范时效_抓取失败')
})

test('后台：没有失败时概览页没有任何新提示', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { watch: WATCH_OK })
  await adminLogin(page)
  await expect(page.getByTestId('m-turns')).toBeVisible()
  await expect(page.getByTestId('reg-watch-alert')).toHaveCount(0)
})

/* ---------- 用户端：已收录规范清单 ---------- */
test('用户端（在线）：没有公告也没有核对时间时，规范清单与以前完全一样', async ({ page }) => {
  await login(page)
  await page.getByTestId('open-standards').click()
  const dlg = page.getByTestId('standards-dialog')
  await expect(dlg.getByTestId('std-row')).toHaveCount(13)
  await expect(dlg.locator('th')).toHaveText(['编号', '名称', '状态', '实施日期'])
  await expect(page.getByTestId('std-checked')).toHaveCount(0)
  await expect(page.getByTestId('std-notice-tag')).toHaveCount(0)
  await expect(page.getByTestId('std-no-notice')).toHaveCount(0)
})

test('用户端（在线）：只有核对时间时顶部显示"时效最近核对"，没有公告的行写"无新动态"', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { last_checked_at: now() - 3600 })
  await login(page)
  await page.getByTestId('open-standards').click()
  await expect(page.getByTestId('std-checked')).toContainText('时效最近核对：')
  await expect(page.getByTestId('standards-dialog').locator('th')).toHaveText(['编号', '名称', '状态', '时效', '实施日期'])
  await expect(page.getByTestId('std-no-notice')).toHaveCount(13)
  await expect(page.getByTestId('std-notice-tag')).toHaveCount(0)
})

test('用户端（在线）：核对中的规范显示"有新动态 · 核对中"，展开看公告与说明，没有"已处理"按钮', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { notices: [{ ...NOTICES[0], status: 'checking' }], last_checked_at: now() - 3600 })
  await login(page)
  await page.getByTestId('open-standards').click()
  const dlg = page.getByTestId('standards-dialog')
  await expect(dlg.getByTestId('std-row')).toHaveCount(13)
  await expect(page.getByTestId('std-notice-tag')).toHaveCount(1)
  await expect(page.getByTestId('std-notice-tag')).toHaveText('有新动态 · 核对中')
  await expect(page.getByTestId('std-notice-detail')).toHaveCount(0)
  await page.getByTestId('std-notice-tag').click()
  const d = page.getByTestId('std-notice-detail')
  await expect(d).toContainText('关于发布国家标准《建筑设计防火规范》局部修订的公告')
  await expect(d).toContainText('局部修订 · 2026-11-19')
  await expect(page.getByTestId('std-notice-link')).toHaveAttribute('href', 'https://example.test/notice/1')
  await expect(page.getByTestId('std-notice-link')).toHaveAttribute('target', '_blank')
  await expect(page.getByTestId('std-notice-text')).toHaveText('写入完成前，回答仍按当前收录的条文。')
  await expect(page.getByTestId('std-dismiss')).toHaveCount(0)
  await d.scrollIntoViewIfNeeded()
  await shot(page, '05_规范清单_在线_时效列与展开')
  await page.getByTestId('std-notice-tag').click()                       // 再点收起
  await expect(page.getByTestId('std-notice-detail')).toHaveCount(0)
  // 在线模式没有"已处理，不再提示"接口
  const r = await request.post(`${MOCK}/api/reg-notices/1/dismiss`)
  expect([401, 404]).toContain(r.status())
})

test('用户端（本地）：显示"有新动态"，展开有重新生成规范库的说明与"已处理，不再提示"，点后提示消失', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await post(request, '/__mock/stage6', { notices: [{ ...NOTICES[0], status: 'checking' }], last_checked_at: now() - 3600 })
  await page.goto('/')
  await page.getByTestId('open-standards').click()
  const tag = page.getByTestId('std-notice-tag')
  await expect(tag).toHaveText('有新动态')
  await tag.click()
  await expect(page.getByTestId('std-notice-text')).toHaveText('请核对后用新版 PDF 重新生成规范库（python -m retrieval.regbuild），重新生成后这条提示会自动消失。')
  await page.getByTestId('std-notice-detail').scrollIntoViewIfNeeded()
  await shot(page, '06_规范清单_本地_时效列与展开')
  await page.getByTestId('std-dismiss').click()
  await expect(page.getByTestId('std-notice-tag')).toHaveCount(0)
  await expect(page.getByTestId('std-notice-detail')).toHaveCount(0)
  await expect(page.getByTestId('std-checked')).toContainText('时效最近核对：')       // 核对时间仍在
  expect((await (await request.get(`${MOCK}/__mock/stage6`)).json()).dismisses).toEqual([1])
})

/* ---------- 用户端：回答里的提示 ---------- */
// 方案第 10 节：reg_notices 只出现在回答引用（citations）里有的规范上；text 由后端给（在线 / 本地措辞不同）。消防电梯前室的回答引用 GB 55037-2022
const ANSWER_NOTICES = [{ code: 'GB 55037-2022', name: '建筑防火通用规范', change_type: '局部修订', published_date: '2026-11-19', source_url: 'https://example.test/notice/1' }]
const TEXT_ONLINE = '《建筑防火通用规范》（GB 55037-2022）2026-11-19有新的官方公告（局部修订），系统正在核对，本回答仍按当前收录的条文。'
const TEXT_LOCAL = '《建筑防火通用规范》（GB 55037-2022）2026-11-19有新的官方公告（局部修订），请核对后用新版 PDF 重新生成规范库，本回答仍按当前收录的条文。'

async function expectBelowRefs(a: import('@playwright/test').Locator, box: import('@playwright/test').Locator) {
  const refsBottom = (await a.getByTestId('refs').boundingBox())!.y
  expect((await box.boundingBox())!.y).toBeGreaterThan(refsBottom)      // 提示块在规范依据之后（回答正文下方）
}

test('回答（在线）：引用的规范有新公告时在回答下方显示后端给的 text（含"系统正在核对"）与原文链接；没有时不显示', async ({ page, request }) => {
  await login(page)
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('reg-notices')).toHaveCount(0)           // 没有 reg_notices：与以前一样
  await post(request, '/__mock/stage6', { answer_notices: ANSWER_NOTICES })
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('assistant-msg')).toHaveCount(2)
  const a = await lastAnswer(page)
  const box = a.getByTestId('reg-notices')
  await expect(box).toBeVisible()
  await expect(box.getByTestId('reg-notice-item')).toHaveCount(1)
  await expect(box).toContainText(TEXT_ONLINE)
  await expect(box).toContainText('系统正在核对，本回答仍按当前收录的条文')
  await expect(box.getByTestId('reg-notice-link')).toHaveText('公告原文')
  await expect(box.getByTestId('reg-notice-link')).toHaveAttribute('href', 'https://example.test/notice/1')
  await expect(box.getByTestId('reg-notice-link')).toHaveAttribute('target', '_blank')
  await expectBelowRefs(a, box)
  await box.scrollIntoViewIfNeeded()
  await shot(page, '07_回答提示块_在线')
})

test('回答（本地）：text 写"请核对后用新版 PDF 重新生成规范库"，前端原样显示', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await post(request, '/__mock/stage6', { answer_notices: ANSWER_NOTICES })
  await page.goto('/')
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  const a = await lastAnswer(page)
  const box = a.getByTestId('reg-notices')
  await expect(box).toContainText(TEXT_LOCAL)
  await expect(box).toContainText('请核对后用新版 PDF 重新生成规范库')
  await expect(box).not.toContainText('系统正在核对')
  await expect(box.getByTestId('reg-notice-link')).toHaveAttribute('href', 'https://example.test/notice/1')
  await expectBelowRefs(a, box)
  await box.scrollIntoViewIfNeeded()
  await shot(page, '08_回答提示块_本地')
})

test('回答：只对引用里出现的规范给提示（提示的规范不在回答引用里时没有提示块）', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { answer_notices: [{ ...ANSWER_NOTICES[0], code: F16, name: '建筑设计防火规范' }] })
  await login(page)
  await ask(page, '消防电梯前室')                                        // 这个回答只引用 GB 55037-2022
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('reg-notices')).toHaveCount(0)
})

test('回答：后端没给 text 时按字段兜底显示（第 10 节应给 text，兜底只保证不空）', async ({ page, request }) => {
  await post(request, '/__mock/stage6', { answer_notices: [{ ...ANSWER_NOTICES[0], no_text: true }] })
  await login(page)
  await ask(page, '消防电梯前室')
  const box = (await lastAnswer(page)).getByTestId('reg-notices')
  await expect(box).toContainText('《建筑防火通用规范》（GB 55037-2022）2026-11-19有新的官方公告（局部修订）')
  await expect(box).not.toContainText('系统正在核对')
  await expect(box.getByTestId('reg-notice-link')).toHaveAttribute('href', 'https://example.test/notice/1')
})
