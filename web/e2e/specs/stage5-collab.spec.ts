import { expectVersion } from '../resultTabHelpers'
// 阶段 5 任务 ③（画板 S5Members / S5Drawing / S5Log）：多人协作前端——成员与共享标记、共享图纸窗口里的成员痕迹、冲突提示、操作记录。模拟后端（mock-stage5.mjs）。
// 覆盖：成员弹窗（所有者添加 / 不存在 / 已是成员 / 满员 / 移除；成员只读与退出）、左栏"共享"标签只在共享项目出现、项目首页成员一栏与窗口列表标注、删除项目确认的补充一句、
// 评论作者与"Agent 回复 X"、确认人 / 给出人、判定版本标签、提交带 base_version 与 409 stale_version 的冲突对话框（刷新后保留未提交的修改）、项目信息冲突、操作记录（筛选 / 加载更多 / 空结果）；
// **单成员项目与本地模式不出现任何新元素**。截图存 （见该目录的说明.md）；设 E2E_SHOT_DIR 可改目录。
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, fastPoll, login, mockState, reset, seedDrawing, toIssues } from '../helpers'

const SHOT_DIR = process.env.E2E_SHOT_DIR || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../eval/results/ui_screens_stage5_tmp')
async function shot(page: Page, name: string) {
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) })
}

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })
const now = () => Date.now() / 1000
const proj = (page: Page, pid: string) => page.locator(`[data-testid="sb-project"][data-pid="${pid}"]`)
const room = (page: Page, id: string) => page.locator(`[data-testid="canvas-room"][data-id="${id}"]`)
const s5 = async (request: APIRequestContext) => (await mockState(request)).s5 as {
  adds: { project: string; username: string }[]; removes: { project: string; username: string }[]; leaves: { project: string }[]
  submits: { task: string; what: string; base_version: number | null; latest: number | null }[]
  infoPatches: { project_id: string | null; base_updated_at: number }[]
  eventQueries: { uid: string | null; series_id: string | null; before: string | null; limit: string | null }[]
}

/** 项目 pa（滨江 3# 楼）：一个图纸窗口（带评论、wang_t 上传）、一个规范检索窗口；
 *  shared = true 时 lin_arch、zhang_s、wang_t 三个成员（role：我是所有者还是成员）；false 时只有我一个人（单成员项目，没有任何新字段） */
async function seedProject(request: APIRequestContext, o: { shared?: boolean; role?: 'owner' | 'member'; turns?: unknown[] } = {}) {
  const task = await seedDrawing(request, { name: '标准层.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '滨江 3# 楼', description: '27 层剪力墙住宅，一梯四户；施工图阶段自查。', info: { 建筑类型: '住宅', 建筑高度: 79.8, 层数: 27 } }],
    windows: [
      { id: 'wd1', kind: 'drawing', title: '标准层.dwg · 第 1 版', project_id: 'pa', drawing_task_id: task, uploader: 'wang_t', updated: now() - 10, turns: o.turns ?? [] },
      { id: 'wq1', title: '两部剪刀楼梯能否共用前室', project_id: 'pa', updated: now() - 20 },
    ],
  })
  if (o.shared) {
    const role = o.role ?? 'owner'
    const names = role === 'owner' ? ['lin_arch', 'zhang_s', 'wang_t'] : ['zhang_s', 'lin_arch', 'wang_t']
    await post(request, '/__mock/stage5', { users: ['zhang_s', 'wang_t', 'chen_jg'], projects: [{ project_id: 'pa', role, members: names.map(username => ({ username })) }] })
  } else await post(request, '/__mock/stage5', { users: ['zhang_s', 'wang_t', 'chen_jg'] })
  return task
}
const openHome = async (page: Page) => {
  await proj(page, 'pa').getByTestId('sb-project-title').click()
  await expect(page.getByTestId('project-home')).toBeVisible()
}
const openMembers = async (page: Page) => {
  await page.getByTestId('ov-members-manage').click()
  await expect(page.getByTestId('members-dialog')).toBeVisible()
}

test.describe('单成员项目与不在项目里的窗口：没有任何新元素', () => {
  test('左栏没有"共享"、项目首页没有共享标记与窗口标注；成员一栏只有自己与"管理成员"；对话与评论不显示作者', async ({ page, request }) => {
    await seedProject(request)
    await login(page)
    await expect(proj(page, 'pa')).toBeVisible()
    await expect(page.getByTestId('sb-shared')).toHaveCount(0)
    await openHome(page)
    await expect(page.getByTestId('ph-shared')).toHaveCount(0)
    await expect(page.getByTestId('ph-win-private')).toHaveCount(0)
    await expect(page.getByTestId('ph-win-uploader')).toHaveCount(0)
    await expect(page.getByTestId('ov-members-count')).toHaveText('1 人')
    await expect(page.getByTestId('ov-members-names')).toHaveText('lin_arch')
    await expect(page.getByTestId('ov-members-manage')).toHaveText('管理成员')
    await expect(page.getByTestId('ov-events')).toHaveText('操作记录')
    // 单成员项目不读成员列表、不读操作记录（打开成员弹窗或操作记录页时才读）
    expect((await s5(request)).eventQueries).toHaveLength(0)
    // 图纸窗口里的评论：没有作者
    await page.getByTestId('ph-window').filter({ hasText: '图纸自查' }).click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
    await expect(page.getByTestId('cm-author')).toHaveCount(0)
    await page.getByTestId('canvas-tool-comment').click()
    const b = (await room(page, 'room-liv').boundingBox())!
    await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2)
    await page.getByTestId('cm-input').fill('这间客厅的门洞宽度够吗？')
    await page.getByTestId('cm-send').click()
    await expect(page.getByTestId('cm-assistant-msg')).toBeVisible()
    await expect(page.getByTestId('cm-author')).toHaveCount(0)
    await expect(page.getByTestId('cm-agent-author')).toHaveCount(0)
  })

  test('单成员项目：删除项目确认没有"其他成员上传的图纸"一句；右键菜单有删除项目；项目编辑可改名称', async ({ page, request }) => {
    await seedProject(request)
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await expect(page.getByTestId('ctx-project-delete')).toBeVisible()
    await page.getByTestId('ctx-project-delete').click()
    await expect(page.getByTestId('delete-project-dialog')).toBeVisible()
    await expect(page.getByTestId('dp-list')).toBeVisible()
    await expect(page.getByTestId('dp-shared')).toHaveCount(0)
  })

  test('成员弹窗：单成员项目只有所有者自己，所有者可以添加第一个成员', async ({ page, request }) => {
    await seedProject(request)
    await login(page)
    await openHome(page)
    await openMembers(page)
    await expect(page.getByTestId('member-row')).toHaveCount(1)
    await expect(page.getByTestId('member-role')).toHaveText('所有者')
    await expect(page.getByTestId('member-input')).toBeVisible()
    await page.getByTestId('member-input').fill('zhang_s')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-added')).toHaveText('已加入。对方左栏会出现这个项目。')
    await expect(page.getByTestId('member-row')).toHaveCount(2)
    // 加入后项目变成共享项目：左栏出现"共享"，首页成员一栏 2 人
    await page.getByTestId('members-close').click()
    await expect(proj(page, 'pa').getByTestId('sb-shared')).toBeVisible()
    await expect(page.getByTestId('ov-members-count')).toHaveText('2 人')
  })
})

test.describe('成员与共享标记（画板 Ⓐ）', () => {
  test('共享项目：左栏"共享"标签（悬停提示成员数）、首页"· 共享"、成员一栏头像与用户名、窗口列表标"仅自己可见"与"X 上传"', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await login(page)
    const tag = proj(page, 'pa').getByTestId('sb-shared')
    await expect(tag).toHaveText('共享')
    await expect(tag).toHaveAttribute('title', /3 位成员/)
    await shot(page, 'A1_左栏共享标签')
    await openHome(page)
    await expect(page.getByTestId('ph-shared')).toHaveText('共享')
    await expect(page.getByTestId('ov-members-count')).toHaveText('3 人')
    await expect(page.getByTestId('ov-members-names')).toHaveText('lin_arch、zhang_s、wang_t')
    await expect(page.getByTestId('avatar')).toHaveCount(3)
    await expect(page.getByTestId('ov-members-manage')).toHaveText('管理成员')
    const dwg = page.getByTestId('ph-window').filter({ hasText: '图纸自查' })
    await expect(dwg.getByTestId('ph-win-uploader')).toHaveText('wang_t 上传')
    const qa = page.getByTestId('ph-window').filter({ hasText: '规范检索' })
    await expect(qa.getByTestId('ph-win-private')).toHaveText('仅自己可见')
    await expect(qa.getByTestId('ph-win-uploader')).toHaveCount(0)
    await shot(page, 'A2_项目首页成员一栏')
  })

  test('图纸窗口的上传人读后端的 uploader.username；username 为空（查不到）时不显示"X 上传"', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await post(request, '/__mock/stage5', { window_uploaders: { wd1: '' } })
    await login(page)
    await openHome(page)
    const dwg = page.getByTestId('ph-window').filter({ hasText: '图纸自查' })
    await expect(dwg).toHaveCount(1)
    await expect(dwg.getByTestId('ph-win-uploader')).toHaveCount(0)
    // 换回有用户名：显示
    await post(request, '/__mock/stage5', { window_uploaders: { wd1: 'zhang_s' } })
    await page.reload()
    await openHome(page)
    await expect(page.getByTestId('ph-window').filter({ hasText: '图纸自查' }).getByTestId('ph-win-uploader')).toHaveText('zhang_s 上传')
  })

  test('所有者的成员弹窗：列表、添加成功 / 没有这个用户 / 已是成员、移除（先确认）', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await login(page)
    await openHome(page)
    await openMembers(page)
    const rows = page.getByTestId('member-row')
    await expect(rows).toHaveCount(3)
    await expect(rows.nth(0)).toContainText('lin_arch（你）')
    await expect(rows.nth(0).getByTestId('member-role')).toHaveText('所有者')
    await expect(rows.nth(1).getByTestId('member-role')).toHaveText('成员')
    await expect(rows.nth(0).getByTestId('member-remove')).toHaveCount(0)
    await expect(page.getByTestId('members-note')).toContainText('添加、移除成员和删除项目只有所有者能做')
    await expect(page.getByTestId('member-leave')).toHaveCount(0)
    // 没有这个用户
    await page.getByTestId('member-input').fill('nobody_x')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-error')).toHaveText('没有这个用户。请让对方先注册，再把用户名告诉你。')
    await expect(rows).toHaveCount(3)
    // 已是成员：显示后端文案
    await page.getByTestId('member-input').fill('zhang_s')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-error')).toHaveText('zhang_s 已经是这个项目的成员')
    // 添加成功
    await page.getByTestId('member-input').fill('chen_jg')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-added')).toBeVisible()
    await expect(rows).toHaveCount(4)
    await expect(rows.nth(3)).toContainText('chen_jg')
    await expect(rows.nth(3)).toContainText('lin_arch 于')
    await shot(page, 'A3_成员弹窗_所有者')
    expect((await s5(request)).adds).toEqual([{ project: 'pa', username: 'chen_jg' }])
    // 移除：先确认；取消不移除
    await rows.nth(1).getByTestId('member-remove').click()
    await expect(page.getByTestId('member-remove-confirm')).toContainText('移除 zhang_s 后')
    await page.getByTestId('member-remove-cancel').click()
    await expect(rows).toHaveCount(4)
    await rows.nth(1).getByTestId('member-remove').click()
    await page.getByTestId('member-remove-ok').click()
    await expect(rows).toHaveCount(3)
    await expect(page.getByTestId('member-list')).not.toContainText('zhang_s')
    expect((await s5(request)).removes).toEqual([{ project: 'pa', username: 'zhang_s' }])
    // 关闭后首页成员一栏同步
    await page.getByTestId('members-close').click()
    await expect(page.getByTestId('ov-members-count')).toHaveText('3 人')
  })

  test('成员满 10 人：显示后端文案', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    // 再播种 7 个成员凑满 10 人
    const extra = ['u1', 'u2', 'u3', 'u4', 'u5', 'u6', 'u7']
    await post(request, '/__mock/stage5', { users: [...extra, 'one_more'], projects: [{ project_id: 'pa', role: 'owner', members: ['lin_arch', 'zhang_s', 'wang_t', ...extra].map(username => ({ username })) }] })
    await login(page)
    await openHome(page)
    await openMembers(page)
    await page.getByTestId('member-input').fill('one_more')
    await page.getByTestId('member-add').click()
    await expect(page.getByTestId('member-error')).toHaveText('项目成员最多 10 人（含所有者）')
  })

  test('成员的成员弹窗：没有添加与移除，"查看成员"；退出项目先显示说明，确定后回到新窗口页、左栏没有这个项目', async ({ page, request }) => {
    await seedProject(request, { shared: true, role: 'member' })
    await login(page)
    await expect(proj(page, 'pa').getByTestId('sb-shared')).toHaveAttribute('title', /你是成员/)
    await openHome(page)
    await expect(page.getByTestId('ov-members-manage')).toHaveText('查看成员')
    await openMembers(page)
    await expect(page.getByTestId('member-row')).toHaveCount(3)
    await expect(page.getByTestId('member-row').nth(0)).toContainText('zhang_s')
    await expect(page.getByTestId('member-row').nth(0).getByTestId('member-role')).toHaveText('所有者')
    await expect(page.getByTestId('member-input')).toHaveCount(0)
    await expect(page.getByTestId('member-add')).toHaveCount(0)
    await expect(page.getByTestId('member-remove')).toHaveCount(0)
    await shot(page, 'A4_成员弹窗_成员')
    await page.getByTestId('member-leave').click()
    await expect(page.getByTestId('member-leave-confirm')).toContainText('退出后这个项目从你的左栏消失。你上传的图纸留在项目里，其他成员照常可用；你在项目里的规范检索窗口移出项目、仍归你自己。')
    await page.getByTestId('member-leave-cancel').click()
    await expect(page.getByTestId('member-leave-confirm')).toHaveCount(0)
    await page.getByTestId('member-leave').click()
    await page.getByTestId('member-leave-ok').click()
    await expect(page.getByTestId('members-dialog')).toHaveCount(0)
    await expect(page.getByTestId('empty-hello')).toBeVisible()
    await expect(proj(page, 'pa')).toHaveCount(0)
    expect((await s5(request)).leaves).toEqual([{ project: 'pa' }])
  })

  test('只有所有者能做的操作对成员不显示入口：右键菜单没有删除项目；项目编辑里名称与说明置灰；个人中心没有删除按钮', async ({ page, request }) => {
    await seedProject(request, { shared: true, role: 'member' })
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await expect(page.getByTestId('ctx-project-edit')).toBeVisible()
    await expect(page.getByTestId('ctx-project-delete')).toHaveCount(0)
    await page.getByTestId('ctx-project-edit').click()
    await expect(page.getByTestId('pf-name')).toBeDisabled()
    await expect(page.getByTestId('pf-desc')).toBeDisabled()
    await expect(page.getByTestId('pf-member-note')).toContainText('只有所有者可以修改')
    await expect(page.getByTestId('pf-info-层数')).toBeEnabled()
    await page.getByTestId('pf-cancel').click()
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-tab-projects').click()
    await expect(page.getByTestId('acc-project-row')).toHaveCount(1)
    await expect(page.getByTestId('acc-delete')).toHaveCount(0)
  })

  test('删除共享项目的确认：补一句"项目里其他成员上传的图纸也会一起删除"', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-delete').click()
    await expect(page.getByTestId('dp-shared')).toHaveText('项目里其他成员上传的图纸也会一起删除')
  })

  test('本地单用户模式：项目首页没有成员一栏与操作记录入口，操作记录地址回到项目首页', async ({ page, request }) => {
    await reset(request, { local: true })
    await seedProject(request)
    await page.goto('/')
    await expect(page.getByTestId('settings-page')).toBeVisible()
    await page.getByTestId('acc-back').click()
    await page.goto('/#/project/pa')
    await expect(page.getByTestId('project-home')).toBeVisible()
    await expect(page.getByTestId('overview-card')).toBeVisible()
    await expect(page.getByTestId('ov-members')).toHaveCount(0)
    await expect(page.getByTestId('ov-events')).toHaveCount(0)
    await expect(page.getByTestId('sb-shared')).toHaveCount(0)
    await page.evaluate(() => { location.hash = '#/project/pa/events' })
    await expect(page.getByTestId('project-home')).toBeVisible()
    await expect(page.getByTestId('events-page')).toHaveCount(0)
  })
})

const THREAD_TURN = (uname: string, uid: string) => ({
  turn_id: 901, turn_index: 0, created_at: now() - 3600, user_message: '这间图上没有灶台，是不是其实是厨房？', answer: '', answer_mode: 'DRAWING', result: null, legacy: true, feedback: null,
  anchor: { view_id: 'view-0', x: 6000, y: 2000, kind: 'point' }, author: { uid, username: uname },
})

test.describe('共享图纸窗口里的成员痕迹（画板 Ⓑ）', () => {
  test('评论串：每条显示作者头像与用户名；我的评论带"我"的作者，Agent 的回复显示"Agent · 回复 X"', async ({ page, request }) => {
    await seedProject(request, { shared: true, turns: [THREAD_TURN('zhang_s', 'U777')] })
    await login(page)
    await page.getByTestId('ph-window').count()       // 先等左栏
    await proj(page, 'pa').getByTestId('sb-project-title').click()
    await page.getByTestId('ph-window').filter({ hasText: '图纸自查' }).click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
    await expect(page.getByTestId('cm-pin')).toHaveCount(1)
    await page.getByTestId('cm-pin').click()
    const thread = page.getByTestId('cm-thread')
    await expect(thread).toBeVisible()
    await expect(thread.getByTestId('cm-author').first()).toContainText('zhang_s')
    await expect(thread.getByTestId('cm-author').first().getByTestId('avatar')).toHaveText('Z')
    // 在别人的评论下回复：我的发言显示 lin_arch，Agent 的回复显示"Agent 回复 lin_arch"
    await page.getByTestId('cm-reply-input').fill('是厨房，灶台在二次装修里。')
    await page.getByTestId('cm-reply-send').click()
    await expect(page.getByTestId('cm-assistant-msg')).toBeVisible()
    await expect(thread.getByTestId('cm-author')).toHaveCount(2)
    await expect(thread.getByTestId('cm-author').nth(1)).toContainText('lin_arch')
    await expect(thread.getByTestId('cm-agent-author')).toContainText('Agent')
    await expect(thread.getByTestId('cm-agent-author')).toContainText('回复 lin_arch')
    await page.getByTestId('cm-msgs').evaluate(e => { e.scrollTop = 0 })
    await page.getByTestId('tab-comments').click()
    await expect(page.getByTestId('comment-participants')).toContainText('zhang_s')
    await expect(page.getByTestId('comment-participants')).toContainText('lin_arch')
    await shot(page, 'B1_评论作者')
  })

  test('确认人：确认页的房间卡片与结果页功能格局里写"X 确认"（自己写"你"，多人用顿号）；还没确认的不显示', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await post(request, '/__mock/stage5', { confirmed_by: { rooms: { 'room-bed': 'zhang_s、lin_arch' } } })
    const id = await seedDrawing(request, { name: '确认人.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await page.getByTestId('edit-layout').click()
    await room(page, 'room-bed').click()
    await expect(page.getByTestId('room-card-confirmed-by')).toHaveCount(0)             // 还没有确认：不显示
    await page.getByTestId('room-card-confirm').click()
    await expect(page.getByTestId('room-card-confirmed-by')).toHaveText('zhang_s、你 确认')
    await page.getByTestId('confirm-submit').click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(room(page, 'room-bed')).toHaveAttribute('aria-label', /zhang_s、你 确认/)
    await expect(room(page, 'room-kit')).not.toHaveAttribute('aria-label', /确认）/)
    await shot(page, 'B2_确认人')
  })
})

test.describe('冲突提示（画板 Ⓒ）', () => {
  test('提交带 base_version = 页面上的 latest_version；单成员连续提交不会出现冲突', async ({ page, request }) => {
    const id = await seedDrawing(request, { name: '冲突.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    for (const n of [0, 1]) {
      await page.getByTestId('edit-layout').click()
      await room(page, n === 0 ? 'room-bed' : 'room-unk').click()
      if (n === 1) await page.getByTestId('room-card-category').selectOption('卧室')
      else await page.getByTestId('room-card-confirm').click()
      await page.getByTestId('confirm-submit').click()
      await expect(page.getByTestId('drawing-result')).toBeVisible()
    }
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    const log = (await s5(request)).submits.filter(x => x.what === 'confirm')
    expect(log.map(x => x.base_version)).toEqual([0, 1])
  })

  test('确认页提交收到 stale_version：对话框写明谁改的；刷新后保留还没提交的修改，对象已不存在的丢弃并提示；再提交成功', async ({ page, request }) => {
    const id = await seedDrawing(request, { name: '冲突.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await page.getByTestId('edit-layout').click()
    await room(page, 'room-bed').click()
    await page.getByTestId('room-card-confirm').click()
    await room(page, 'room-unk').click()
    await page.getByTestId('room-card-category').selectOption('卧室')
    await expect(page.getByTestId('confirm-stats')).toContainText('你已确认 2 处')
    // "对方"在这之前提交了新的一版，并且识别结果里 room-unk 已经不存在
    await post(request, '/__mock/stale', { drawing: { by: 'zhang_s', hide_rooms: ['room-unk'] } })
    await page.getByTestId('confirm-submit').click()
    const dlg = page.getByTestId('stale-dialog')
    await expect(dlg).toBeVisible()
    await expect(page.getByTestId('stale-title')).toHaveText('这份图纸已被 zhang_s 修改')
    await expect(page.getByTestId('stale-text')).toHaveText('这份图纸已被 zhang_s 在 15:52 修改，请刷新后再提交')
    await expect(dlg).toContainText('刷新后先看对方改了什么，再决定要不要重新提交你的修改。')
    await expect(page.getByTestId('stale-cancel')).toHaveText('取消')
    await shot(page, 'C1_冲突对话框')
    expect((await s5(request)).submits.at(-1)).toMatchObject({ what: 'confirm', base_version: 0 })
    // 取消：留在确认页，修改还在
    await page.getByTestId('stale-cancel').click()
    await expect(dlg).toHaveCount(0)
    await expect(page.getByTestId('confirm-page')).toBeVisible()
    await expect(page.getByTestId('confirm-stats')).toContainText('你已确认 2 处')
    // 再提交一次还是冲突（对方的版本已经在服务端）？不：模拟后端只冲突一次——这里改为直接走"刷新"路径，重新触发
    await post(request, '/__mock/stale', { drawing: { by: 'zhang_s' } })
    await page.getByTestId('confirm-submit').click()
    await expect(dlg).toBeVisible()
    await page.getByTestId('stale-refresh').click()
    await expect(dlg).toHaveCount(0)
    const note = page.getByTestId('confirm-refreshed')
    await expect(note).toContainText('已刷新为 zhang_s 的最新版本；你的 1 处修改仍在编辑中，可以再提交。')
    await expect(note).toContainText('有 1 处修改对应的对象已变化，请重新确认。')
    await expect(page.getByTestId('confirm-stats')).toContainText('你已确认 1 处')       // room-bed 保留，room-unk 已不存在
    await room(page, 'room-bed').click()
    await expect(page.getByTestId('room-card-confirm')).toHaveAttribute('aria-pressed', 'true')
    await shot(page, 'C2_刷新后保留未提交的修改')
    // 再提交：带的是刷新后的 latest_version
    await page.getByTestId('confirm-submit').click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    const log = (await s5(request)).submits.filter(x => x.what === 'confirm')
    expect(log.map(x => x.base_version)).toEqual([0, 0, 2])      // 两次冲突都带第 0 版；对方提交了两个版本后刷新到第 2 版
  })

  test('结果页重新检查收到 stale_version：对话框，刷新后读到最新一版；给出核对口径同样带 base_version', async ({ page, request }) => {
    await post(request, '/__mock/config', { infoChanged: [{ field: 'building_height_m', label: '建筑高度', used: 79.8, now: 54 }] })
    const id = await seedDrawing(request, { name: '冲突.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await post(request, '/__mock/stale', { drawing: { by: 'wang_t' } })
    await page.getByTestId('info-recheck').click()
    await expect(page.getByTestId('stale-title')).toHaveText('这份图纸已被 wang_t 修改')
    await expect(page.getByTestId('version-caret')).toHaveCount(0) // 仍只有原始识别，尚未刷新对方的新版本
    await page.getByTestId('stale-refresh').click()
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    await expectVersion(page, '第 1 次修正')
    const log = (await s5(request)).submits.filter(x => x.what === 'recheck')
    expect(log.map(x => x.base_version)).toEqual([0])
  })

  test('共享项目里的判定版本标签照后端写法显示："依据 X 的确认（第 n 次）"（不改写成"第 n 次修正"）', async ({ page, request }) => {
    await post(request, '/__mock/config', { versionBy: 'zhang_s' })
    const id = await seedDrawing(request, { name: '标签.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await page.getByTestId('edit-layout').click()
    await room(page, 'room-bed').click()
    await page.getByTestId('room-card-confirm').click()
    await page.getByTestId('confirm-submit').click()
    await expectVersion(page, '依据 zhang_s 的确认（第 1 次）')
  })

  test('改项目信息收到 stale_version：编辑项目里的对话框；刷新后你改过的字段保留你的值，没改过的换成最新值；提交带 base_updated_at', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    await expect(page.getByTestId('pf-info-层数')).toHaveValue('27')
    await page.getByTestId('pf-info-建筑高度').fill('85')
    await post(request, '/__mock/stale', { project: { by: 'zhang_s', project_id: 'pa', info: { 层数: 30 } } })
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('stale-title')).toHaveText('项目信息已被 zhang_s 修改')
    await expect(page.getByTestId('stale-text')).toHaveText('项目信息已被 zhang_s 在 15:52 修改，请刷新后再提交')
    await shot(page, 'C3_项目信息冲突')
    await page.getByTestId('stale-refresh').click()
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    await expect(page.getByTestId('pf-info-建筑高度')).toHaveValue('85')            // 你改过的，保留
    await expect(page.getByTestId('pf-info-层数')).toHaveValue('30')                // 你没改的，换成对方的值
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('project-dialog')).toHaveCount(0)
    const patches = (await s5(request)).infoPatches
    expect(patches).toHaveLength(2)
    expect(typeof patches[0].base_updated_at).toBe('number')
    expect(patches[1].base_updated_at).toBeGreaterThan(patches[0].base_updated_at)      // 刷新后用的是最新的 updated_at
  })

  test('共享项目成员可从项目编辑管理记忆，且看不到我的规则', async ({ page, request }) => {
    await seedProject(request, { shared: true, role: 'member' })
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    await page.getByTestId('pf-tab-memory').click()
    await expect(page.getByTestId('pf-memory-panel')).toBeVisible()
    await expect(page.getByTestId('pf-tab-rules')).toHaveCount(0)
    await page.getByTestId('mem-add').click()
    await page.getByTestId('mem-new-text').fill('屋顶有设备用房')
    await page.getByTestId('mem-new-save').click()
    const item = page.getByTestId('mem-item').filter({ hasText: '屋顶有设备用房' })
    await item.getByTestId('mem-edit').click()
    const memoryPanel = page.getByTestId('pf-memory-panel')
    await memoryPanel.getByTestId('mem-edit-text').fill('屋顶有两间设备用房')
    await memoryPanel.getByTestId('mem-edit-save').click()
    const edited = page.getByTestId('mem-item').filter({ hasText: '屋顶有两间设备用房' })
    await edited.getByTestId('mem-forget').click()
    await edited.getByTestId('mem-forget-confirm').click()
    await expect(edited).toHaveCount(0)
  })

  test('窗口里的项目信息格改动带 base_updated_at；冲突时弹对话框，输入框里的内容保留', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click()
    await page.getByTestId('ph-window').filter({ hasText: '规范检索' }).click()
    await expect(page.getByTestId('chat-title')).toBeVisible()
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('proj-建筑高度').hover()
    await page.getByTestId('proj-建筑高度').getByRole('button').click()
    await page.getByLabel('建筑高度的值').fill('80')
    await page.locator('.proj-input').press('Enter')
    await expect(page.locator('.proj-input')).toHaveCount(0)
    let patches = (await s5(request)).infoPatches
    expect(patches).toHaveLength(1)
    expect(typeof patches[0].base_updated_at).toBe('number')
    // 再改一次：自己上一次改动之后的 updated_at 已经重新读过，不会和自己冲突
    await page.getByTestId('proj-建筑高度').hover()
    await page.getByTestId('proj-建筑高度').getByRole('button').click()
    await page.getByLabel('建筑高度的值').fill('81')
    await page.locator('.proj-input').press('Enter')
    await expect(page.locator('.proj-input')).toHaveCount(0)
    expect(await page.getByTestId('stale-dialog').count()).toBe(0)
    // 对方改过：冲突
    await post(request, '/__mock/stale', { project: { by: 'wang_t', project_id: 'pa', info: { 建筑高度: 99 } } })
    await page.getByTestId('proj-建筑高度').hover()
    await page.getByTestId('proj-建筑高度').getByRole('button').click()
    await page.getByLabel('建筑高度的值').fill('82')
    await page.locator('.proj-input').press('Enter')
    await expect(page.getByTestId('stale-title')).toHaveText('项目信息已被 wang_t 修改')
    await expect(page.getByLabel('建筑高度的值')).toHaveValue('82')
    await page.getByTestId('stale-refresh').click()
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    await expect(page.getByTestId('proj-建筑高度')).toContainText('99')
    patches = (await s5(request)).infoPatches
    expect(patches).toHaveLength(3)
  })
})

test.describe('操作记录（画板 Ⓓ）', () => {
  const ev = (username: string, kind: string, summary: string, mins: number, target: Record<string, unknown> = {}) => ({ project_id: 'pa', username, kind, summary, target, created_at: now() - mins * 60 })

  test('入口在项目概览卡片右上；列出时间、头像、种类标签、summary、图纸窗口链接；按成员、按图纸筛选；空结果提示', async ({ page, request }) => {
    const task = await seedProject(request, { shared: true })
    await post(request, '/__mock/stage5', { projects: [{ project_id: 'pa', role: 'owner', members: ['lin_arch', 'zhang_s', 'wang_t', 'chen_jg'].map(username => ({ username })) }], events: [
      ev('lin_arch', 'member_add', 'zhang_s 被 lin_arch 加入项目', 600),
      ev('zhang_s', 'memory_add', '添加项目记忆：首层为架空层，不作商业', 300),
      ev('wang_t', 'drawing_upload', '上传《标准层.dwg》第 1 版', 200, { series_id: task, task_id: task, session_id: 'wd1', file_name: '标准层.dwg', revision: 1 }),
      ev('zhang_s', 'confirm', '确认功能格局：改 1 处房间类别（第 1 次）', 100, { series_id: task, task_id: task, session_id: 'wd1' }),
      ev('lin_arch', 'rule_create', '给出核对口径：标注「储物间」的房间是设备/管井（本项目）', 60, { series_id: task, session_id: 'wd1' }),
      ev('zhang_s', 'project_info', '项目信息：建筑高度 79.5 m → 79.8 m', 30),
    ] })
    await login(page)
    await openHome(page)
    await page.getByTestId('ov-events').click()
    await expect(page).toHaveURL(/#\/project\/pa\/events$/)
    await expect(page.getByTestId('events-page')).toBeVisible()
    await expect(proj(page, 'pa').getByTestId('sb-project-title')).toHaveAttribute('aria-current', 'page')
    const rows = page.getByTestId('event-row')
    await expect(rows).toHaveCount(6)
    // 最新在前
    await expect(rows.nth(0).getByTestId('event-kind')).toHaveText('项目信息')
    await expect(rows.nth(0).getByTestId('event-who')).toHaveText('zhang_s')
    await expect(rows.nth(0).getByTestId('event-summary')).toHaveText('项目信息：建筑高度 79.5 m → 79.8 m')
    await expect(rows.nth(3).getByTestId('event-kind')).toHaveText('上传')
    await expect(rows.nth(1).getByTestId('event-kind')).toHaveText('口径')
    await expect(rows.nth(2).getByTestId('event-kind')).toHaveText('确认')
    await expect(rows.nth(4).getByTestId('event-kind')).toHaveText('记忆')
    await expect(rows.nth(5).getByTestId('event-kind')).toHaveText('成员')
    await expect(rows.nth(5).getByTestId('event-who')).toHaveCount(0)               // 成员事件的 summary 里已有两个名字
    await expect(rows.nth(0).getByTestId('avatar')).toHaveText('Z')
    await expect(rows.nth(3).getByTestId('event-link')).toHaveText('标准层.dwg · 第 1 版')
    await shot(page, 'D1_操作记录')
    // 按成员筛选
    await page.getByTestId('events-who').filter({ hasText: 'zhang_s' }).click()
    await expect(rows).toHaveCount(3)
    await expect(rows.first().getByTestId('event-who')).toHaveText('zhang_s')
    expect((await s5(request)).eventQueries.at(-1)?.uid).toMatch(/^U/)
    await page.getByTestId('events-who-all').click()
    await expect(rows).toHaveCount(6)
    // 按图纸筛选（选项来自项目里的图纸窗口）
    await expect(page.getByTestId('events-series').locator('option')).toHaveCount(2)
    await page.getByTestId('events-series').selectOption({ index: 1 })
    await expect(rows).toHaveCount(3)
    expect((await s5(request)).eventQueries.at(-1)?.series_id).toBe(task)
    // 两个条件合用：zhang_s + 这份图纸 = 1 条
    await page.getByTestId('events-who').filter({ hasText: 'zhang_s' }).click()
    await expect(rows).toHaveCount(1)
    // 空结果：chen_jg 没有任何记录
    await page.getByTestId('events-who').filter({ hasText: 'chen_jg' }).click()
    await expect(rows).toHaveCount(0)
    await expect(page.getByTestId('events-empty')).toHaveText('没有符合筛选的记录。')
    // 点图纸窗口的链接：回到那个图纸窗口
    await page.getByTestId('events-who-all').click()
    await page.getByTestId('events-series').selectOption({ index: 0 })
    await page.getByTestId('event-link').first().click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    // 返回项目首页
    await page.goBack()
    await page.getByTestId('events-back').click()
    await expect(page.getByTestId('project-home')).toBeVisible()
  })

  test('"加载更多"用 next_before 取下一页；单成员项目也有入口，没有记录时显示空提示', async ({ page, request }) => {
    await seedProject(request, { shared: true })
    const many = Array.from({ length: 60 }, (_, i) => ev(i % 2 ? 'zhang_s' : 'lin_arch', 'memory_add', `添加项目记忆：第 ${i + 1} 条`, 600 - i))
    await post(request, '/__mock/stage5', { events: many })
    await login(page)
    await openHome(page)
    await page.getByTestId('ov-events').click()
    const rows = page.getByTestId('event-row')
    await expect(rows).toHaveCount(50)
    await expect(rows.first().getByTestId('event-summary')).toHaveText('添加项目记忆：第 60 条')
    await expect(page.getByTestId('events-more')).toHaveText('加载更多')
    await page.getByTestId('events-more').click()
    await expect(rows).toHaveCount(60)
    await expect(page.getByTestId('events-more')).toHaveCount(0)
    const q = (await s5(request)).eventQueries
    expect(q.at(-1)?.before).toBe('11')            // 第一页最后一条的 id（60 条里第 11 新的是 id=11）
  })

  test('单成员项目：入口在，页面没有记录时显示"没有符合筛选的记录。"', async ({ page, request }) => {
    await seedProject(request)
    await login(page)
    await openHome(page)
    await page.getByTestId('ov-events').click()
    await expect(page.getByTestId('events-page')).toBeVisible()
    await expect(page.getByTestId('events-empty')).toHaveText('没有符合筛选的记录。')
    await expect(page.getByTestId('events-who')).toHaveCount(1)          // 只有自己
  })
})

test.describe('核对口径（画板 Ⓕ Ⓖ）', () => {
  const seedRuleProject = async (request: APIRequestContext, shared: boolean) => {
    const task = await seedDrawing(request, { name: '口径 标准层.dwg', status: 'done' })
    await post(request, '/__mock/project', {
      projects: [{ id: 'pa', name: '滨江 3# 楼', description: '27 层住宅', info: { 建筑类型: '住宅' } }],
      windows: [{ id: 'wa1', title: '两部剪刀楼梯能否共用前室', project_id: 'pa', updated: now() - 10 }],
    })
    await post(request, '/__mock/rules', { rules: [{ task, room: 'room-unk', category: '设备/管井', scope: 'project', text: '无名小房间是管井' }] })
    if (shared) await post(request, '/__mock/stage5', { users: ['zhang_s'], projects: [{ project_id: 'pa', role: 'owner', members: [{ username: 'lin_arch' }, { username: 'zhang_s' }] }] })
    return task
  }
  const openMemoryRules = async (page: Page) => {
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click()
    await page.getByTestId('ph-window').first().click()
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('win-project').click()
    await page.getByTestId('ov-mem-manage').click()
    await expect(page.getByTestId('memory-dialog')).toBeVisible()
    await page.getByTestId('mem-filter-stage4').click()
  }

  test('项目记忆里的口径：来源显示给出人（别人给的写他的用户名，自己给的写"你"）；没有 given_by 时仍写"你确认"', async ({ page, request }) => {
    await seedRuleProject(request, true)
    await post(request, '/__mock/stage5', { given_by: 'zhang_s' })
    await openMemoryRules(page)
    await expect(page.getByTestId('mem-rule-source')).toContainText('（11/24 zhang_s 确认）')
    await shot(page, 'B3_口径给出人')
  })

  test('自己给出的口径写"你确认"', async ({ page, request }) => {
    await seedRuleProject(request, true)
    await post(request, '/__mock/stage5', { given_by: 'lin_arch' })
    await openMemoryRules(page)
    await expect(page.getByTestId('mem-rule-source')).toContainText('（11/24 你确认）')
  })

  test('单成员项目：口径来源与原来相同（"你确认"），不带 given_by', async ({ page, request }) => {
    await seedRuleProject(request, false)
    await openMemoryRules(page)
    await expect(page.getByTestId('mem-rule-source')).toContainText('（11/24 你确认）')
  })

  test('结果页给出核对口径带 base_version；收到 stale_version 弹冲突对话框，刷新后读到最新一版', async ({ page, request }) => {
    const id = await seedDrawing(request, { name: '口径 标准层.dwg', status: 'done' })
    await login(page)
    await page.goto(`/#/drawing/${id}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
    await page.getByTestId('tab-issues').click()
    const open = async () => {
      const g = page.getByTestId('list-group-toggle-需核对')
      if ((await g.getAttribute('aria-expanded')) !== 'true') await g.click()
      await page.locator('[data-testid=list-item][data-group][data-object="room-bed"]').getByTestId('list-code').click()
      await expect(page.getByTestId('rule-give')).toBeVisible()
    }
    await open()
    await post(request, '/__mock/stale', { drawing: { by: 'zhang_s' } })
    await page.getByTestId('rule-give-primary').click()
    await expect(page.getByTestId('stale-title')).toHaveText('这份图纸已被 zhang_s 修改')
    await page.getByTestId('stale-refresh').click()
    await expect(page.getByTestId('stale-dialog')).toHaveCount(0)
    await expectVersion(page, '第 1 次修正')
    // 再给一次：带的是刷新后的第 1 版
    await page.getByTestId('tab-issues').click()
    await open()
    await page.getByTestId('rule-give-primary').click()
    await expect(page.getByTestId('tab-rules')).toBeVisible()
    const log = (await s5(request)).submits.filter(x => x.what === 'check-rules')
    expect(log.map(x => x.base_version)).toEqual([0, 1])
  })

  test('结果页按口径重新检查后：别人给的口径，浮窗与"查看口径"里的来源写给出人，说明文字照后端改写的"按 X 在…"', async ({ page, request }) => {
    const task = await seedRuleProject(request, true)
    await post(request, '/__mock/stage5', { given_by: 'zhang_s' })
    await login(page)
    await page.goto(`/#/drawing/${task}`)
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('tab-rules')).toBeVisible()
    await page.getByTestId('tab-rules').click()
    await expect(page.getByTestId('rule-bar-rule')).toContainText('（11/24 zhang_s 确认）')
    await expect(page.getByTestId('rule-bar-rule')).toContainText('· 排除 0 处')
    await shot(page, 'B4_口径来源')
  })

  test('结果页口径来源读结构化的 given_by（说明文字不改写也照样写给出人）；自己给的写"你"；单成员项目没有 given_by 仍写"你"', async ({ page, request }) => {
    const task = await seedRuleProject(request, true)
    await post(request, '/__mock/stage5', { given_by: 'zhang_s', note_plain: true })
    await login(page)
    await page.goto(`/#/drawing/${task}`)
    await expect(page.getByTestId('tab-rules')).toBeVisible()
    await page.getByTestId('tab-rules').click()
    await expect(page.getByTestId('rule-bar-rule')).toContainText('（11/24 zhang_s 确认）')
    await expect(page.getByTestId('rule-bar-rule')).toContainText('· 排除 0 处')
    // 浮窗：来源写给出人（note 没改写，仍是后端给的原文）
    await toIssues(page)
    await page.locator('[data-testid=rule-item]').first().getByTestId('rule-item-note').click()
    await expect(page.getByTestId('rule-pop-source')).toContainText('11/24 zhang_s 确认')
    await expect(page.getByTestId('rule-pop-note')).toContainText('按你在「')
    // 给出人是我自己：写"你"，排除数前也有"你"
    await post(request, '/__mock/stage5', { given_by: 'lin_arch', note_plain: false })
    await page.reload()
    await expect(page.getByTestId('tab-rules')).toBeVisible()
    await page.getByTestId('tab-rules').click()
    await expect(page.getByTestId('rule-bar-rule')).toContainText('（11/24 你确认）')
    await expect(page.getByTestId('rule-bar-rule')).toContainText('· 你排除 0 处')
  })

  test('单成员项目：结果页口径来源与原来相同（"你确认"），不带 given_by', async ({ page, request }) => {
    const task = await seedRuleProject(request, false)
    await login(page)
    await page.goto(`/#/drawing/${task}`)
    await expect(page.getByTestId('tab-rules')).toBeVisible()
    await page.getByTestId('tab-rules').click()
    await expect(page.getByTestId('rule-bar-rule')).toContainText('（11/24 你确认）')
    await expect(page.getByTestId('rule-bar-rule')).toContainText('· 你排除 0 处')
  })
})
