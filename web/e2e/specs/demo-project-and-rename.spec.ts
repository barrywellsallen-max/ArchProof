// 示例项目与窗口重命名：左栏右键重命名（原位输入、Enter/失焦/Esc、空内容恢复自动标题、超 40 字前端拦截、403 提示、缓存与项目首页同步）、
// 示例标记（左栏与项目首页、随外观配色、普通项目不显示）、重置示例（首页与左栏右键入口、二次确认、转圈禁用、跳到新 id、旧缓存清空、409 提示）、无添加成员入口及 403 兜底。
import fs from 'node:fs'
import path from 'node:path'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, askAndWait, fastPoll, login, reset, seedDrawing } from '../helpers'

const SHOT_DIR = process.env.DEMO_UI_SCREEN_DIR || ''
const HEADER_SHOT_DIR = process.env.HEADER_UI_SCREEN_DIR || ''
const shot = async (page: Page, name: string) => {
  if (!SHOT_DIR) return
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) })
}
const headerShot = async (page: Page, name: string) => {
  const dir = HEADER_SHOT_DIR || SHOT_DIR
  if (!dir) return
  fs.mkdirSync(dir, { recursive: true })
  await page.screenshot({ path: path.join(dir, `${name}.png`) })
}

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })
const now = () => Date.now() / 1000
const proj = (page: Page, pid: string) => page.locator(`[data-testid="sb-project"][data-pid="${pid}"]`)
const win = (page: Page, sid: string) => page.locator(`[data-sid="${sid}"]`)

async function seedProjects(request: APIRequestContext, opts: { runningDemo?: boolean } = {}) {
  const demoTask = await seedDrawing(request, { name: '测试图纸.dwg', status: opts.runningDemo ? 'running' : 'done' })
  const normalTask = await seedDrawing(request, { name: '滨江楼.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [
      {
        id: 'pdemo',
        name: '示例项目',
        demo: true,
        description: '系统自动生成的示例，可随意试用；点「重置示例」可恢复初始状态。',
        info: { 建筑类型: '住宅', 建筑高度: 54, 层数: 18, 用地性质: '居住用地', 所在地区: '杭州', 耐火等级: '二级' },
        updated: now() - 5,
      },
      {
        id: 'pnorm',
        name: '滨江 3# 楼',
        description: '27 层剪力墙住宅',
        info: { 建筑类型: '住宅', 层数: 27 },
        updated: now() - 100,
      },
    ],
    windows: [
      { id: 'wd_demo', kind: 'drawing', title: '测试图纸', auto_title: '测试图纸 · 第 1 版', custom: true, project_id: 'pdemo', drawing_task_id: demoTask, running: !!opts.runningDemo, updated: now() - 10 },
      { id: 'wq_demo1', title: '消防电梯前室面积要求', project_id: 'pdemo', updated: now() - 20 },
      { id: 'wd_norm', kind: 'drawing', title: '滨江楼 · 第 1 版', project_id: 'pnorm', drawing_task_id: normalTask, updated: now() - 30 },
      { id: 'wq_norm', title: '两部剪刀楼梯能否共用前室', project_id: 'pnorm', updated: now() - 40 },
      { id: 'wl1', title: '高层住宅阳台栏杆高度', updated: now() - 50 },
    ],
  })
  return { demoTask, normalTask }
}

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test.describe('窗口重命名', () => {
  test('规范检索窗口：预填全选、Esc 取消、超 40 字拦截、Enter 保存同步顶部标题、切走切回保持、失焦空内容恢复自动标题', async ({ page, request }) => {
    await seedProjects(request)
    await login(page)

    let patchCount = 0
    page.on('request', r => { if (r.method() === 'PATCH' && r.url().includes('/title')) patchCount++ })

    // 未放入项目的窗口：右键 → 重命名 → 原位输入框，预填且全选，带恢复提示
    await win(page, 'wl1').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    const input = page.getByTestId('win-rename-input')
    await expect(input).toBeVisible()
    await expect(input).toHaveValue('高层住宅阳台栏杆高度')
    await expect(page.getByTestId('win-rename-hint')).toContainText('留空恢复自动标题')
    const selected = await input.evaluate((el: HTMLInputElement) => el.value.slice(el.selectionStart ?? 0, el.selectionEnd ?? 0))
    expect(selected).toBe('高层住宅阳台栏杆高度')
    await shot(page, '02_右键重命名输入中')

    // Esc 取消，不发请求
    await input.fill('临时名字')
    await input.press('Escape')
    await expect(input).toHaveCount(0)
    await expect(win(page, 'wl1').getByTestId('win-title')).toHaveText('高层住宅阳台栏杆高度')
    expect(patchCount).toBe(0)

    // 打开项目里的规范检索窗口，再重命名
    await proj(page, 'pnorm').getByRole('button', { name: '展开项目' }).click()
    await win(page, 'wq_norm').getByRole('button').click()
    await expect(page.getByTestId('chat-title')).toHaveText('两部剪刀楼梯能否共用前室')

    await win(page, 'wq_norm').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    const in2 = page.getByTestId('win-rename-input')

    // 超 40 字前端拦截，不发请求
    await in2.fill('一'.repeat(41))
    await expect(page.getByTestId('win-rename-error')).toContainText('40')
    await in2.press('Enter')
    expect(patchCount).toBe(0)

    // Enter 保存，左栏与当前窗口顶部标题同步更新（不整页刷新）
    await in2.fill('剪刀楼梯前室专题')
    await in2.press('Enter')
    await expect(page.getByTestId('win-rename-input')).toHaveCount(0)
    await expect(win(page, 'wq_norm').getByTestId('win-title')).toHaveText('剪刀楼梯前室专题')
    await expect(page.getByTestId('chat-title')).toHaveText('剪刀楼梯前室专题')
    expect(patchCount).toBe(1)

    // 切走再切回仍是新名
    await win(page, 'wl1').getByRole('button').click()
    await expect(page.getByTestId('chat-title')).toHaveText('高层住宅阳台栏杆高度')
    await win(page, 'wq_norm').getByRole('button').click()
    await expect(page.getByTestId('chat-title')).toHaveText('剪刀楼梯前室专题')

    // 清空后失焦提交 → 恢复自动标题
    await win(page, 'wq_norm').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('   ')
    await page.getByTestId('chat-title').click()
    await expect(page.getByTestId('win-rename-input')).toHaveCount(0)
    await expect(win(page, 'wq_norm').getByTestId('win-title')).toHaveText('两部剪刀楼梯能否共用前室')
    await expect(page.getByTestId('chat-title')).toHaveText('两部剪刀楼梯能否共用前室')
  })

  test('图纸窗口重命名同步项目首页窗口列表，403 owner_only 显示指定提示', async ({ page, request }) => {
    const { normalTask } = await seedProjects(request)
    await post(request, '/__mock/stage5', {
      users: ['zhang_s'],
      projects: [{ project_id: 'pnorm', role: 'member', members: [{ username: 'zhang_s', role: 'owner' }, { username: 'lin_arch', role: 'member' }] }],
      window_uploaders: { wd_norm: 'zhang_s' },
    })
    await login(page)

    // 先测项目首页与左栏在允许重命名时的同步（示例图纸窗口由本人所有）
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('project-home')).toBeVisible()
    await expect(page.getByTestId('ph-window').filter({ hasText: '测试图纸' })).toBeVisible()

    await win(page, 'wd_demo').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('示例首层平面')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(win(page, 'wd_demo').getByTestId('win-title')).toHaveText('示例首层平面')
    await expect(page.getByTestId('ph-window').filter({ hasText: '示例首层平面' })).toBeVisible()

    // 切走再切回左栏与项目首页仍是新名
    await page.getByTestId('new-chat').click()
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('ph-window').filter({ hasText: '示例首层平面' })).toBeVisible()

    // 空内容恢复自动标题
    await win(page, 'wd_demo').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(win(page, 'wd_demo').getByTestId('win-title')).toHaveText('测试图纸 · 第 1 版')

    // 共享项目非所有者非第 1 版上传人重命名他人图纸窗口 → 403 owner_only
    await proj(page, 'pnorm').getByRole('button', { name: '展开项目' }).click()
    await win(page, 'wd_norm').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('无权重命名')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(page.getByTestId('win-rename-error')).toContainText('只有项目所有者或第 1 版上传人可以重命名这个图纸窗口')
    await page.getByTestId('win-rename-cancel').click()
    await expect(win(page, 'wd_norm').getByTestId('win-title')).toHaveText('滨江楼 · 第 1 版')
    expect(normalTask).toBeTruthy()
  })

  test('本地版同样支持窗口重命名且不出现示例项目标记', async ({ page, request }) => {
    await reset(request, { local: true })
    await post(request, '/__mock/project', {
      projects: [{ id: 'ploc', name: '本地项目', demo: true }],
      windows: [
        { id: 'wloc', title: '本地项目窗口', project_id: 'ploc', updated: now() - 10 },
        { id: 'wloc_loose', title: '本地未放入项目窗口', updated: now() - 20 },
      ],
    })
    await page.goto('/')
    await expect(page.getByTestId('settings-page')).toBeVisible()
    for (const name of ['DeepSeek', '智谱']) await page.getByLabel(`${name} API Key`, { exact: true }).fill('sk-test-0000')
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByText('已保存，无需重启')).toBeVisible()
    await page.getByTestId('acc-back').click()
    await expect(page.getByTestId('sb-demo')).toHaveCount(0)
    await expect(proj(page, 'ploc')).toBeVisible()
    await proj(page, 'ploc').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('ph-demo')).toHaveCount(0)
    await expect(page.getByTestId('ph-reset-demo')).toHaveCount(0)

    await win(page, 'wloc').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('本地重命名窗口')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(win(page, 'wloc').getByTestId('win-title')).toHaveText('本地重命名窗口')
    await expect(page.getByTestId('ph-window').filter({ hasText: '本地重命名窗口' })).toBeVisible()

    await page.getByTestId('new-chat').click()
    await askAndWait(page, '你好')
    const firstWin = page.getByTestId('history-list').getByTestId('history-item').first()
    await firstWin.click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('本地问答新名')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(firstWin.getByTestId('win-title')).toHaveText('本地问答新名')
    await expect(page.getByTestId('chat-title')).toHaveText('本地问答新名')
  })

  test('图纸窗口结果页顶栏：重命名显示窗口名与原文件悬停、在页上即时改名与恢复不重查、下载不变、未重命名不变', async ({ page, request }) => {
    const demoTask = await seedDrawing(request, { name: '测试图纸_原图.dwg', status: 'done' })
    const normalTask = await seedDrawing(request, { name: '滨江楼.dwg', status: 'done' })
    await post(request, '/__mock/project', {
      projects: [
        { id: 'pdemo', name: '示例项目', demo: true, updated: now() - 5 },
        { id: 'pnorm', name: '普通项目', updated: now() - 10 },
      ],
      windows: [
        { id: 'wd_demo', kind: 'drawing', title: '测试图纸', auto_title: '测试图纸_原图 · 第 1 版', custom: true, project_id: 'pdemo', drawing_task_id: demoTask, updated: now() - 10 },
        { id: 'wd_norm', kind: 'drawing', title: '滨江楼 · 第 1 版', project_id: 'pnorm', drawing_task_id: normalTask, updated: now() - 20 },
        { id: 'wq_other', title: '楼梯间净宽', project_id: 'pdemo', updated: now() - 30 },
      ],
    })
    await login(page)

    // 1. 已重命名的图纸窗口：结果页顶栏显示窗口名，悬停提示写"原文件：<文件名>"
    await win(page, 'wd_demo').getByRole('button').click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('result-file')).toHaveText('测试图纸')
    await expect(page.getByTestId('result-file')).toHaveAttribute('title', '原文件：测试图纸_原图.dwg')
    await page.getByTestId('result-file').hover()
    await headerShot(page, '01_结果页顶栏_改名后')

    // 下载菜单里的文件仍用原文件名（不随窗口改名变化）
    await page.getByTestId('download-menu').click()
    const [dl] = await Promise.all([
      page.waitForEvent('download'),
      page.getByTestId('dl-annotations.pdf').click(),
    ])
    expect(dl.suggestedFilename()).toBe('示例_annotations.pdf')

    // 2. 在结果页上从左栏重命名：立即变，不刷新页面、不重新请求图纸任务、不误清缓存
    await page.evaluate(() => { (window as unknown as { __staySamePage?: boolean }).__staySamePage = true })
    let drawingReqs = 0
    let heavyCacheReqs = 0
    page.on('request', r => {
      if (!r.url().includes(`/api/drawing/check/${demoTask}`)) return
      drawingReqs++
      if (/\/(canvas|layout)(?:\?|$)/.test(r.url())) heavyCacheReqs++
    })

    await win(page, 'wd_demo').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('一号楼首层平面')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(win(page, 'wd_demo').getByTestId('win-title')).toHaveText('一号楼首层平面')
    await expect(page.getByTestId('result-file')).toHaveText('一号楼首层平面')
    await expect(page.getByTestId('result-file')).toHaveAttribute('title', '原文件：测试图纸_原图.dwg')
    expect(await page.evaluate(() => (window as unknown as { __staySamePage?: boolean }).__staySamePage)).toBe(true)
    expect(drawingReqs).toBe(0)

    // 切走再切回：保留图纸缓存（不重拉 canvas/layout）且仍显示新窗口名
    await win(page, 'wq_other').getByRole('button').click()
    await expect(page.getByTestId('chat-title')).toHaveText('楼梯间净宽')
    await win(page, 'wd_demo').getByRole('button').click()
    await expect(page.getByTestId('result-file')).toHaveText('一号楼首层平面')
    expect(heavyCacheReqs).toBe(0)

    // 3. 恢复自动标题：立即回到原文件名与原悬停提示，不重新请求图纸任务
    const reqsBeforeRestore = drawingReqs
    await win(page, 'wd_demo').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(win(page, 'wd_demo').getByTestId('win-title')).toHaveText('测试图纸_原图 · 第 1 版')
    await expect(page.getByTestId('result-file')).toHaveText('测试图纸_原图.dwg')
    await expect(page.getByTestId('result-file')).toHaveAttribute('title', '测试图纸_原图.dwg')
    await expect(page.getByTestId('result-file').locator('.fname')).toHaveAttribute('title', '测试图纸_原图.dwg')
    expect(drawingReqs).toBe(reqsBeforeRestore)

    // 4. 未重命名的图纸窗口：结果页顶栏与改前一致
    await proj(page, 'pnorm').getByRole('button', { name: '展开项目' }).click()
    await win(page, 'wd_norm').getByRole('button').click()
    await expect(page.getByTestId('result-file')).toHaveText('滨江楼.dwg')
    await expect(page.getByTestId('result-file')).toHaveAttribute('title', '滨江楼.dwg')
    await expect(page.getByTestId('result-file').locator('.fname')).toHaveAttribute('title', '滨江楼.dwg')
  })

  test('图纸窗口确认页与检查进度页标题：窗口名、原文件悬停、即时改名与恢复、未重命名不变', async ({ page, request }) => {
    const pendCustom = await seedDrawing(request, { name: '一类高层待确认.dwg', status: 'done' })
    const pendNorm = await seedDrawing(request, { name: '未改名待确认.dwg', status: 'done' })
    const runCustom = await seedDrawing(request, { name: '进度原文件.dwg', status: 'running' })
    const runNorm = await seedDrawing(request, { name: '未改名进度.dwg', status: 'running' })
    await post(request, '/__mock/config', { drawingHold: true })
    await post(request, '/__mock/project', {
      projects: [{ id: 'p1', name: '住宅项目', updated: now() - 5 }],
      windows: [
        { id: 'wp_c', kind: 'drawing', title: '待确认窗名', auto_title: '一类高层待确认 · 第 1 版', custom: true, project_id: 'p1', drawing_task_id: pendCustom, updated: now() - 10 },
        { id: 'wp_n', kind: 'drawing', title: '未改名待确认 · 第 1 版', project_id: 'p1', drawing_task_id: pendNorm, updated: now() - 20 },
        { id: 'wr_c', kind: 'drawing', title: '我的进度窗', auto_title: '进度原文件 · 第 1 版', custom: true, project_id: 'p1', drawing_task_id: runCustom, updated: now() - 30 },
        { id: 'wr_n', kind: 'drawing', title: '未改名进度 · 第 1 版', project_id: 'p1', drawing_task_id: runNorm, updated: now() - 40 },
      ],
    })
    await login(page)

    // 1. 待确认等待页（progress-file）：重命名后显示窗口名与"原文件：..."悬停，即时改名不重新请求图纸任务
    await win(page, 'wp_c').getByRole('button').click()
    await expect(page.getByTestId('confirm-ready')).toBeVisible()
    await expect(page.getByTestId('progress-file')).toHaveText('待确认窗名')
    await expect(page.getByTestId('progress-file')).toHaveAttribute('title', '原文件：一类高层待确认.dwg')

    let pendReqs = 0
    page.on('request', r => { if (r.url().includes(`/api/drawing/check/${pendCustom}`)) pendReqs++ })
    await win(page, 'wp_c').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('待确认新名')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(page.getByTestId('progress-file')).toHaveText('待确认新名')
    await expect(page.getByTestId('progress-file')).toHaveAttribute('title', '原文件：一类高层待确认.dwg')
    expect(pendReqs).toBe(0)

    // 2. 进入确认功能格局页（confirm-file）："窗口名 · 第 1 版"与悬停提示，即时改名与恢复不重查
    await page.getByTestId('ready-confirm').click()
    await expect(page.getByTestId('confirm-page')).toBeVisible()
    await expect(page.getByTestId('confirm-file')).toHaveText('待确认新名 · 第 1 版')
    await expect(page.getByTestId('confirm-file')).toHaveAttribute('title', '原文件：一类高层待确认.dwg')
    await page.getByTestId('confirm-file').hover()
    await headerShot(page, '02_确认页标题行_重命名后')

    const beforeRenameReqs = pendReqs
    await win(page, 'wp_c').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('确认页改名')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(page.getByTestId('confirm-file')).toHaveText('确认页改名 · 第 1 版')
    await expect(page.getByTestId('confirm-file')).toHaveAttribute('title', '原文件：一类高层待确认.dwg')
    expect(pendReqs).toBe(beforeRenameReqs)

    // 恢复自动标题
    await win(page, 'wp_c').click({ button: 'right' })
    await page.getByTestId('ctx-rename-window').click()
    await page.getByTestId('win-rename-input').fill('')
    await page.getByTestId('win-rename-input').press('Enter')
    await expect(page.getByTestId('confirm-file')).toHaveText('一类高层待确认.dwg · 第 1 版')
    await expect(page.getByTestId('confirm-file')).not.toHaveAttribute('title', /.+/)
    await expect(page.getByTestId('confirm-file').locator('.fname')).toHaveAttribute('title', '一类高层待确认.dwg')
    expect(pendReqs).toBe(beforeRenameReqs)

    // 3. 未重命名的待确认与确认页：与改前一致
    await win(page, 'wp_n').getByRole('button').click()
    await expect(page.getByTestId('confirm-ready')).toBeVisible()
    await expect(page.getByTestId('progress-file')).toHaveText('未改名待确认.dwg')
    await expect(page.getByTestId('progress-file')).not.toHaveAttribute('title', /.+/)
    await expect(page.getByTestId('progress-file').locator('.fname')).toHaveAttribute('title', '未改名待确认.dwg')
    await page.getByTestId('ready-confirm').click()
    await expect(page.getByTestId('confirm-file')).toHaveText('未改名待确认.dwg · 第 1 版')
    await expect(page.getByTestId('confirm-file')).not.toHaveAttribute('title', /.+/)
    await expect(page.getByTestId('confirm-file').locator('.fname')).toHaveAttribute('title', '未改名待确认.dwg')

    // 4. 运行中检查进度页（progress-file）：已重命名 vs 未重命名
    await win(page, 'wr_c').getByRole('button').click()
    await expect(page.getByTestId('drawing-progress')).toBeVisible()
    await expect(page.getByTestId('progress-file')).toHaveText('我的进度窗')
    await expect(page.getByTestId('progress-file')).toHaveAttribute('title', '原文件：进度原文件.dwg')

    await win(page, 'wr_n').getByRole('button').click()
    await expect(page.getByTestId('drawing-progress')).toBeVisible()
    await expect(page.getByTestId('progress-file')).toHaveText('未改名进度.dwg')
    await expect(page.getByTestId('progress-file')).not.toHaveAttribute('title', /.+/)
    await expect(page.getByTestId('progress-file').locator('.fname')).toHaveAttribute('title', '未改名进度.dwg')
  })
})

test.describe('示例项目', () => {
  test('示例标签只在示例项目出现且随外观变化；成员弹窗无添加入口且 403 兜底', async ({ page, request }) => {
    await seedProjects(request)
    await login(page)

    // 左栏：示例项目带"示例"标签，非示例项目不带
    await expect(proj(page, 'pdemo').getByTestId('sb-demo')).toHaveText('示例')
    await expect(proj(page, 'pnorm').getByTestId('sb-demo')).toHaveCount(0)
    await shot(page, '01_左栏示例标签')

    // 项目首页：示例项目带"示例"标签与"重置示例"按钮，普通项目不带
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('ph-demo')).toHaveText('示例')
    await expect(page.getByTestId('ph-reset-demo')).toHaveText('重置示例')

    // 换外观配色与深色后，标签样式仍随配色变量变化
    await page.evaluate(() => {
      document.documentElement.dataset.palette = 'tonglv'
      document.documentElement.dataset.scheme = 'dark'
    })
    const bgDark = await page.getByTestId('ph-demo').evaluate(el => getComputedStyle(el).backgroundColor)
    await page.evaluate(() => {
      document.documentElement.dataset.palette = 'xuanzhi'
      document.documentElement.dataset.scheme = 'light'
    })
    const bgLight = await page.getByTestId('ph-demo').evaluate(el => getComputedStyle(el).backgroundColor)
    expect(bgDark).not.toBe(bgLight)

    // 普通项目：没有示例标签与重置示例按钮，且显示正常"管理成员"与添加入口
    await proj(page, 'pnorm').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('ph-demo')).toHaveCount(0)
    await expect(page.getByTestId('ph-reset-demo')).toHaveCount(0)
    await expect(page.getByTestId('ov-members-manage')).toHaveText('管理成员')

    // 示例项目无添加成员入口
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await page.getByTestId('ov-members-manage').click()
    await expect(page.getByTestId('members-dialog')).toBeVisible()
    await expect(page.getByTestId('member-input')).toHaveCount(0)
    await expect(page.getByTestId('member-add')).toHaveCount(0)
    await expect(page.getByTestId('members-note')).toContainText('不能添加成员')
    await page.getByTestId('members-close').click()

    // 后端 403 demo_project 兜底提示（模拟详情暂未标 demo 但接口拒绝添加成员的场景）
    await post(request, '/__mock/stage5', { users: ['zhang_s'] })
    await proj(page, 'pnorm').getByTestId('sb-project-title').click()
    await page.route('**/api/projects/pnorm/members', async route => {
      if (route.request().method() === 'POST') {
        await route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ code: 'demo_project', detail: '示例项目不能添加成员' }) })
        return
      }
      await route.continue()
    })
    await page.getByTestId('ov-members-manage').click()
    await page.getByTestId('member-input').fill('zhang_s')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-error')).toHaveText('示例项目不能添加成员')
    await page.unrouteAll({ behavior: 'wait' })
  })

  test('重置示例：二次确认、转圈禁用、跳转到新 project_id 并清空旧缓存；支持左栏右键入口', async ({ page, request }) => {
    const { demoTask } = await seedProjects(request)
    await login(page)

    // 先进入旧示例项目的窗口与首页，预热对话、图纸与面板缓存
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await expect(page.getByTestId('project-home')).toBeVisible()
    await win(page, 'wq_demo1').getByRole('button').click()
    await expect(page.getByTestId('chat-title')).toHaveText('消防电梯前室面积要求')
    await win(page, 'wd_demo').getByRole('button').click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()

    // 打开重置确认框（检查标题、正文与按钮）
    await page.getByTestId('ph-reset-demo').click()
    const dlg = page.getByTestId('reset-demo-dialog')
    await expect(dlg).toBeVisible()
    await expect(page.getByTestId('rd-title')).toHaveText('重置示例项目？')
    await expect(page.getByTestId('rd-text')).toHaveText('重置后，示例项目会恢复到初始状态：你在示例里做的提问、评论、确认、口径和新建的窗口都会清空，无法撤销。')
    await expect(page.getByTestId('rd-confirm')).toHaveClass(/pd-danger/)
    await expect(page.getByTestId('rd-cancel')).toHaveText('取消')
    await shot(page, '03_重置确认框')

    // 点取消不触发重置
    await page.getByTestId('rd-cancel').click()
    await expect(dlg).toHaveCount(0)

    // 设置延迟以验证转圈禁用态
    await post(request, '/__mock/demo', { resetDelayMs: 350 })
    await page.getByTestId('ph-reset-demo').click()
    await page.getByTestId('rd-confirm').click()
    await expect(page.getByTestId('rd-confirm')).toBeDisabled()
    await expect(page.getByTestId('rd-cancel')).toBeDisabled()
    await expect(page.getByTestId('rd-confirm').locator('.mr-find-spinner')).toBeVisible()

    // 完成后跳转到新示例项目首页并刷新左栏
    await expect(page.getByTestId('reset-demo-dialog')).toHaveCount(0)
    await expect(page).toHaveURL(/#\/project\/demo_/)
    const newUrl = page.url()
    const newId = newUrl.split('#/project/')[1]
    expect(newId).not.toBe('pdemo')
    await expect(page.getByTestId('ph-name')).toHaveText('示例项目')
    await expect(page.getByTestId('ph-demo')).toHaveText('示例')
    await expect(proj(page, 'pdemo')).toHaveCount(0)
    await expect(proj(page, newId)).toBeVisible()
    await shot(page, '04_重置后项目首页')

    // 旧图纸与旧对话缓存已被清掉：重新打开新示例里的图纸窗口，请求的是新任务而不是旧 task_id
    let hitOldTask = false
    page.on('request', r => { if (r.url().includes(demoTask)) hitOldTask = true })
    await page.getByTestId('ph-window').filter({ hasText: '测试图纸' }).click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    expect(hitOldTask).toBe(false)
    expect(page.url()).not.toContain(demoTask)

    // 左栏右键示例项目标题也能触发重置示例并走同一确认框
    await post(request, '/__mock/demo', { resetDelayMs: 0 })
    await proj(page, newId).getByTestId('sb-project-title').click({ button: 'right' })
    await expect(page.getByTestId('ctx-project-reset')).toHaveText('重置示例')
    await page.getByTestId('ctx-project-reset').click()
    await expect(page.getByTestId('reset-demo-dialog')).toBeVisible()
    await page.getByTestId('rd-confirm').click()
    await expect(page.getByTestId('reset-demo-dialog')).toHaveCount(0)
    await expect(page).not.toHaveURL(new RegExp(`#/project/${newId}$`))
  })

  test('重置示例 409 drawing_running 显示专门提示', async ({ page, request }) => {
    await seedProjects(request, { runningDemo: true })
    await login(page)
    await proj(page, 'pdemo').getByTestId('sb-project-title').click()
    await page.getByTestId('ph-reset-demo').click()
    await page.getByTestId('rd-confirm').click()
    await expect(page.getByTestId('rd-error')).toHaveText('示例里有图纸正在检查，请等检查结束后再重置')
    await expect(page.getByTestId('reset-demo-dialog')).toBeVisible()
  })
})
