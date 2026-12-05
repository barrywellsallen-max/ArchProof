// 阶段 2 任务 ⑤：项目首页、规范检索窗口新样式（顶部、记忆提示、冲突两按钮、参考卡片）、记忆弹窗、记忆管理（导出 / 导入）、
// 规范检索窗口里上传图纸、左栏过滤新条件。后端用 e2e/mock-server.mjs（mock-projects.mjs 的记忆接口与 /__mock/memory、/__mock/chat-effects 控制接口）。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, dwg, login, mockState, reset, seedDrawing } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request) })

const post = (request: APIRequestContext, path: string, data: unknown) => request.post(`${MOCK}${path}`, { data })
const seed = async (request: APIRequestContext, body: Record<string, unknown>) => (await (await post(request, '/__mock/project', body)).json()).ids as string[]
const seedMem = (request: APIRequestContext, memories: Record<string, unknown>[], limit?: Record<string, number>) => post(request, '/__mock/memory', { memories, limit })
const now = () => Date.now() / 1000
const proj = (page: Page, pid: string) => page.locator(`[data-testid="sb-project"][data-pid="${pid}"]`)
const win = (page: Page, sid: string) => page.locator(`[data-sid="${sid}"]`)

/** 项目 A（滨江 3# 楼）：信息、一个规范检索窗口、一个图纸窗口、三条记忆；项目 B（90 m² 公寓）：空；未放入项目：一个窗口 */
async function seedAll(request: APIRequestContext) {
  const task = await seedDrawing(request, { name: '滨江楼.dwg', status: 'done' })
  await seed(request, {
    projects: [
      { id: 'pa', name: '滨江 3# 楼', description: '27 层剪力墙住宅，一梯四户；施工图阶段自查。', info: { 建筑类型: '住宅', 建筑高度: 79.8, 层数: 27, 用地性质: '居住用地', 所在地区: '杭州', 耐火等级: '一级' } },
      { id: 'pb', name: '90 m² 公寓', info: {} },
    ],
    windows: [
      { id: 'wa1', title: '两部剪刀楼梯能否共用前室', project_id: 'pa', updated: now() - 10 },
      { id: 'wa2', kind: 'drawing', title: '滨江楼.dwg · 第 1 版', project_id: 'pa', drawing_task_id: task, updated: now() - 20 },
      { id: 'wl1', title: '高层住宅阳台栏杆高度', updated: now() - 40 },
    ],
  })
  await seedMem(request, [
    { project_id: 'pa', category: '项目事实', text: '标准层为一梯四户，设两部剪刀楼梯，前室共用', window_title: '两部剪刀楼梯能否共用前室', created: now() - 300 },
    { project_id: 'pa', category: '检查范围', text: '首层为架空层，不作商业；只查住宅标准层', origin: 'manual', created: now() - 200 },
    { project_id: 'pa', category: '回答偏好', text: '阳台均为封闭阳台', origin: 'import', file_name: '旧项目记忆.md', exported_by: 'chen_jz', created: now() - 100 },
    { session_id: 'wl1', category: '项目事实', text: '建筑高度约 45 m，18 层', window_title: '高层住宅阳台栏杆高度', created: now() - 50 },
  ])
}

const openProjectHome = async (page: Page, pid = 'pa') => {
  await proj(page, pid).getByTestId('sb-project-title').click()
  await expect(page.getByTestId('project-home')).toBeVisible()
}

const md = (title: string, rows: string[], head = '<!-- format=1; exported_by=chen_jz; date=20261118 -->') =>
  Buffer.from(`${head}\n# ${title}\n\n| 类别 | 内容 | 来源 |\n| --- | --- | --- |\n${rows.join('\n')}\n`)

test.describe('项目首页', () => {
  test('点左栏项目标题进入首页：标题、说明、窗口列表（类型 / 标题 / 时间）；点 ▾/▸ 只折叠；点窗口打开', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openProjectHome(page)
    await expect(page).toHaveURL(/#\/project\/pa$/)
    await expect(page.getByTestId('ph-name')).toHaveText('滨江 3# 楼')
    await expect(page.getByTestId('ph-desc')).toContainText('27 层剪力墙住宅')
    await expect(proj(page, 'pa').getByTestId('sb-project-title')).toHaveAttribute('aria-current', 'page')
    await expect(page.getByTestId('ph-win-count')).toHaveText('2 个')
    const wins = page.getByTestId('ph-window')
    await expect(wins).toHaveCount(2)
    await expect(wins.first()).toContainText('规范检索')
    await expect(wins.first()).toContainText('两部剪刀楼梯能否共用前室')
    await expect(wins.first()).toContainText(/\d\d\/\d\d \d\d:\d\d/)
    await expect(wins.nth(1)).toContainText('图纸自查')
    await expect(page.getByTestId('ov-retention')).toHaveText('图纸文件保留 24 小时，检查结果保留 7 天。')
    // ▾/▸ 只折叠，不离开首页
    await proj(page, 'pa').getByTestId('sb-project-toggle').click()
    await expect(proj(page, 'pa').getByTestId('sb-project-windows')).toHaveCount(0)
    await expect(page.getByTestId('project-home')).toBeVisible()
    // 点窗口：规范检索窗口读取历史，图纸窗口进入图纸页
    await wins.first().click()
    await expect(page.getByTestId('user-msg')).toBeVisible()
    await expect(page.getByTestId('win-project')).toHaveText('滨江 3# 楼')
    await page.getByTestId('win-project').click()                                   // 顶部项目名回到项目首页
    await expect(page.getByTestId('project-home')).toBeVisible()
    await page.getByTestId('ph-window').nth(1).click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
  })

  test('在本项目中新开窗口：回车发送，第一条消息带 project_id，进入规范检索窗口并出现在项目里', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openProjectHome(page)
    await expect(page.getByTestId('input')).toHaveAttribute('placeholder', /在本项目中新开窗口/)
    await expect(page.getByTestId('nw-side-note')).toHaveText('会带上本项目的信息与记忆')
    await expect(page.getByTestId('nw-project')).toHaveCount(0)                   // 项目固定，没有"放入项目"下拉
    await page.getByTestId('input').fill('消防电梯前室')
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('qa-answer')).toBeVisible()
    const st = await mockState(request)
    expect(st.chats.at(-1).project_id).toBe('pa')
    await expect(page.getByTestId('win-project')).toHaveText('滨江 3# 楼')
    await expect(page.getByTestId('chat-title')).toHaveText('消防电梯前室')
    await expect(proj(page, 'pa').getByTestId('history-item')).toHaveCount(2)         // 原有 1 个规范检索窗口 + 新窗口
  })

  test('在本项目中上传图纸：回车进入上传页并预填文件，上传带 project_id', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openProjectHome(page)
    await page.getByTestId('nw-file-input').setInputFiles(dwg('新版.dwg'))
    await expect(page.getByTestId('nw-file-name')).toHaveText('新版.dwg')
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('drawing-upload')).toBeVisible()
    await expect(page.getByTestId('picked-file')).toHaveText('新版.dwg')
    await page.getByTestId('agree-privacy').check()
    await page.getByTestId('start-check').click()
    await expect(page).toHaveURL(/#\/drawing\/[^/]+$/)
    const st = await mockState(request)
    const t = (st.drawing as { name: string; uploaded?: { fields: Record<string, string> } }[]).find(x => x.name === '新版.dwg')!
    expect(t.uploaded!.fields.project_id).toBe('pa')
  })

  test('项目概览卡：项目信息 / 项目记忆（前几条 + 管理）/ 图纸（文件名、版本、三个数）；三段可折叠，整卡可收起', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openProjectHome(page)
    const card = page.getByTestId('overview-card')
    await expect(card).toContainText('项目概览')
    await expect(card.getByTestId('ov-建筑类型')).toContainText('住宅')
    await expect(card.getByTestId('ov-建筑高度')).toContainText('79.8 m')
    await expect(card.getByTestId('ov-层数')).toContainText('27')
    await expect(card.getByTestId('ov-mem-item')).toHaveCount(3)
    await expect(card.getByTestId('ov-mem-item').first()).toContainText('阳台均为封闭阳台')          // 最近更新的在前
    await expect(card.getByTestId('ov-drawing-name')).toContainText('滨江楼.dwg')
    await expect(card.getByTestId('ov-drawing')).toContainText('第 1 版')
    await expect(card.getByTestId('ov-count-issue')).toContainText('问题')
    await expect(card.getByTestId('ov-count-advice')).toContainText('建议')
    await expect(card.getByTestId('ov-count-check')).toContainText('需核对')
    // 三段各自折叠
    for (const k of ['info', 'mem', 'dwg']) {
      await card.getByTestId(`ov-${k}-toggle`).click()
      await expect(card.getByTestId(`ov-${k}-toggle`)).toHaveAttribute('aria-expanded', 'false')
    }
    await expect(card.getByTestId('ov-info-grid')).toHaveCount(0)
    await expect(card.getByTestId('ov-mem-item')).toHaveCount(0)
    await expect(card.getByTestId('ov-drawing')).toHaveCount(0)
    await card.getByTestId('ov-info-toggle').click()
    await expect(card.getByTestId('ov-info-grid')).toBeVisible()
    // 整卡收起 / 展开
    await page.getByTestId('overview-close').click()
    await expect(page.getByTestId('overview-card')).toHaveCount(0)
    await expect(page.getByTestId('overview-open')).toContainText('项目概览')
    await page.getByTestId('overview-open').click()
    await expect(page.getByTestId('overview-card')).toBeVisible()
    // "管理"打开记忆弹窗（项目记忆 3 条）
    await page.getByTestId('ov-mem-toggle').click()
    await page.getByTestId('ov-mem-manage').click()
    await expect(page.getByTestId('memory-dialog')).toHaveAttribute('data-scope', 'project')
    await expect(page.getByTestId('mem-count')).toHaveText('3 条')
    await expect(page.getByTestId('mem-sub')).toContainText('滨江 3# 楼')
  })

  test('空项目：窗口列表与概览卡给出说明', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openProjectHome(page, 'pb')
    await expect(page.getByTestId('ph-win-empty')).toBeVisible()
    await expect(page.getByTestId('ov-mem-empty')).toBeVisible()
    await expect(page.getByTestId('ov-dwg-empty')).toBeVisible()
  })
})

test.describe('规范检索窗口', () => {
  const ask = async (page: Page, text = '消防电梯前室') => {
    await page.getByTestId('input').fill(text)
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('qa-answer')).toBeVisible()
  }
  const startInProject = async (page: Page, text?: string) => { await openProjectHome(page); await ask(page, text) }

  test('顶部：项目内窗口显示"项目名 / 窗口标题"；项目内外均无记忆按钮', async ({ page, request }) => {
    await seedAll(request)
    await post(request, '/__mock/chat-effects', { memory_notice: '已记入项目记忆：地下室不在本次自查范围', memory: { category: '检查范围', text: '地下室不在本次自查范围' } })
    await login(page)
    await startInProject(page)
    await expect(page.getByTestId('win-project')).toHaveText('滨江 3# 楼')
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('win-project').click()
    await page.getByTestId('ov-mem-manage').click()
    await expect(page.getByTestId('mem-count')).toHaveText('4 条')
    await page.getByTestId('mem-close').click()
    // 未放入项目的窗口
    await page.getByTestId('new-chat').click()
    await expect(page.getByTestId('nw-project')).toContainText('不放入项目')
    await ask(page, '消防电梯前室')
    await expect(page.getByTestId('win-project')).toHaveCount(0)
    await expect(page.getByTestId('chat-title')).toHaveText('消防电梯前室')
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await expect(page.getByTestId('memory-count')).toHaveCount(0)
  })

  test('记忆提示：回答上方一行"已记入项目记忆：…"，点"查看"打开记忆弹窗；没有写入时不显示', async ({ page, request }) => {
    await seedAll(request)
    await post(request, '/__mock/chat-effects', { memory_notice: '已记入项目记忆：地下室不在本次自查范围', memory_updates: [{ id: 'x', category: '检查范围', text: '地下室不在本次自查范围', replaced: [] }], memory: { category: '检查范围', text: '地下室不在本次自查范围' } })
    await login(page)
    await startInProject(page)
    const note = page.getByTestId('memory-notice')
    await expect(note).toContainText('已记入项目记忆：地下室不在本次自查范围')
    await expect(note.getByRole('button', { name: '撤销' })).toHaveCount(0)             // 不提供撤销
    await page.getByTestId('memory-notice-view').click()
    await expect(page.getByTestId('memory-dialog')).toBeVisible()
    await expect(page.getByTestId('mem-list')).toContainText('地下室不在本次自查范围')
    await page.getByTestId('mem-close').click()
    await expect(page.getByTestId('memory-dialog')).toHaveCount(0)
    // 下一轮没有写入：没有提示行
    await page.getByTestId('input').fill('建筑防火有哪些要求')
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('assistant-msg')).toHaveCount(2)
    await expect(page.getByTestId('memory-notice')).toHaveCount(1)
  })

  test('未放入项目的回答记忆提示打开本窗口记忆', async ({ page, request }) => {
    await seedAll(request)
    await post(request, '/__mock/chat-effects', {
      memory_notice: '已记入本窗口记忆：先给结论',
      memory_updates: [{ id: 'x', category: '回答偏好', text: '先给结论', replaced: [] }],
      memory: { category: '回答偏好', text: '先给结论' },
    })
    await login(page)
    await page.getByTestId('new-chat').click()
    await ask(page)
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('memory-notice-view').click()
    await expect(page.getByTestId('memory-dialog')).toHaveAttribute('data-scope', 'window')
    await expect(page.getByTestId('mem-list')).toContainText('先给结论')
  })

  test('冲突：本轮说的值与项目信息不同——显示一行说明与两个按钮，"把项目信息改为 54 m"调 PATCH /api/projects/{id}', async ({ page, request }) => {
    await seedAll(request)
    await post(request, '/__mock/chat-effects', { project_conflicts: [{ field: '建筑高度', project_value: 79.8, turn_value: 54 }] })
    await login(page)
    await startInProject(page, '高度按 54 m 算，要几部消防电梯？')
    const c = page.getByTestId('project-conflict')
    await expect(c).toContainText('本轮按你这次说的 建筑高度 54 m 回答（项目信息里是 79.8 m）')
    await expect(page.getByTestId('conflict-update')).toHaveText('把项目信息改为 54 m')
    await expect(page.getByTestId('conflict-once')).toHaveText('只用于本轮')
    // 参考卡片里的项目信息格标"本轮"
    await expect(page.getByTestId('proj-建筑高度')).toHaveAttribute('data-turn', '1')
    await expect(page.getByTestId('proj-建筑高度')).toContainText('本轮')
    await page.getByTestId('conflict-update').click()
    await expect(page.getByTestId('conflict-done')).toHaveText('已把项目信息的建筑高度改为 54 m，项目里的其他窗口之后也按 54 m。')
    await expect(page.getByTestId('project-conflict')).toHaveCount(0)
    await expect(page.getByTestId('proj-建筑高度')).not.toHaveAttribute('data-turn', '1')
    const st = await mockState(request)
    const patch = st.pj.moves.find((m: { patch?: string }) => m.patch === 'pa')
    expect(patch.body.info['建筑高度']).toBe(54)
    expect(patch.body.info['层数']).toBe(27)                                         // info 是整体替换：其余字段一并提交
    // 项目首页的概览卡读到新值
    await page.getByTestId('win-project').click()
    await expect(page.getByTestId('ov-建筑高度')).toContainText('54 m')
  })

  test('冲突：选"只用于本轮"——不调接口，按钮区变为一行结果；历史对话恢复时仍显示说明，但按钮不再可点', async ({ page, request }) => {
    await seedAll(request)
    await post(request, '/__mock/chat-effects', { project_conflicts: [{ field: '建筑高度', project_value: 79.8, turn_value: 54 }] })
    await login(page)
    await startInProject(page, '高度按 54 m 算，要几部消防电梯？')
    await page.getByTestId('conflict-once').click()
    await expect(page.getByTestId('conflict-done')).toHaveText('本轮按 54 m 回答，项目信息仍为 79.8 m。')
    const st = await mockState(request)
    expect(st.pj.moves.filter((m: { patch?: string }) => m.patch === 'pa')).toHaveLength(0)
    // 刷新后从左栏打开这个窗口：说明保留，没有按钮
    await page.reload()
    await expect(page.getByTestId('sidebar')).toBeVisible()
    await proj(page, 'pa').getByTestId('history-item').first().getByRole('button').click()
    await expect(page.getByTestId('project-conflict')).toContainText('本轮按你这次说的 建筑高度 54 m 回答')
    await expect(page.getByTestId('conflict-update')).toHaveCount(0)
    await expect(page.getByTestId('conflict-once')).toHaveCount(0)
  })

  test('参考卡片：引用原文 / 项目信息两段可折叠，整卡可收起；点回答里的编号定位原文', async ({ page, request }) => {
    await login(page)
    await page.getByTestId('input').fill('电梯有什么要求')
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('qa-answer')).toBeVisible()
    const card = page.getByTestId('side-panel')
    await expect(card).toContainText('参考')
    await expect(card.getByTestId('cites-count')).not.toHaveText('0')
    await page.getByTestId('chip-c1').first().click()
    await expect(page.getByTestId('cite-card-c1')).toHaveAttribute('data-active', '1')
    await card.getByTestId('ref-cites-toggle').click()
    await expect(page.getByTestId('cite-card-c1')).toHaveCount(0)
    await card.getByTestId('ref-cites-toggle').click()
    await expect(page.getByTestId('cite-card-c1')).toBeVisible()
    await card.getByTestId('ref-info-toggle').click()
    await expect(page.getByTestId('proj-grid')).toHaveCount(0)
    await card.getByTestId('ref-info-toggle').click()
    await expect(page.getByTestId('proj-grid')).toBeVisible()
    await page.getByTestId('collapse-side').click()
    await expect(page.getByTestId('expand-side')).toContainText('参考 · 引用原文')
    await page.getByTestId('expand-side').click()
    await expect(page.getByTestId('side-panel')).toBeVisible()
  })

  test('输入区：上传图纸 + 输入框 + 发送；选了图纸按回车，本窗口带 session_id 上传并变为图纸窗口', async ({ page, request }) => {
    await login(page)
    await ask(page, '消防电梯前室')
    await expect(page.getByTestId('chat-attach')).toContainText('上传图纸')
    await expect(page.getByTestId('composer-note')).toContainText('AI 可能会犯错，结果仅供参考，请以规范原文为准。')
    await page.getByTestId('chat-file-input').setInputFiles({ name: '读图.txt', mimeType: 'text/plain', buffer: Buffer.alloc(8) })
    await expect(page.getByTestId('chat-file-error')).toContainText('仅接受 .dwg')
    await page.getByTestId('chat-file-input').setInputFiles(dwg('改图.dwg'))
    await expect(page.getByTestId('chat-file-name')).toHaveText('改图.dwg')
    await expect(page.getByTestId('input')).toHaveAttribute('placeholder', /本窗口将变为图纸自查窗口/)
    await page.getByTestId('chat-file-remove').click()
    await expect(page.getByTestId('chat-file')).toHaveCount(0)
    await page.getByTestId('chat-file-input').setInputFiles(dwg('改图.dwg'))
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('drawing-upload')).toBeVisible()
    await expect(page.getByTestId('picked-file')).toHaveText('改图.dwg')
    await page.getByTestId('agree-privacy').check()
    await page.getByTestId('start-check').click()
    await expect(page).toHaveURL(/#\/drawing\/[^/]+$/)
    const st = await mockState(request)
    const t = (st.drawing as { name: string; uploaded?: { fields: Record<string, string> } }[]).find(x => x.name === '改图.dwg')!
    const sid = t.uploaded!.fields.session_id
    expect(sid).toBeTruthy()
    expect(t.uploaded!.fields.project_id).toBeUndefined()
    expect((st.sessions as { id: string; kind: string }[]).find(s => s.id === sid)!.kind).toBe('drawing')
    // 左栏：这个窗口现在是图纸自查窗口
    await expect(page.getByTestId('history-list').getByTestId('history-drawing')).toContainText('改图 · 第 1 版')
    await expect(page.getByTestId('history-list').getByTestId('history-item')).toHaveCount(0)
  })
})

test.describe('左栏过滤', () => {
  test('只过滤"关联了图纸的规范检索窗口（kind=qa）"；kind=drawing 的窗口正常显示', async ({ page, request }) => {
    const task = await seedDrawing(request, { name: '关联.dwg', status: 'done' })
    await seed(request, {
      windows: [
        { id: 'wq', title: '普通规范检索窗口', updated: now() - 10 },
        { id: 'wlinked', title: '图纸助手里的对话', drawing_task_id: task, updated: now() - 20 },               // 后端修好前：kind=qa 且关联了图纸
        { id: 'wd', kind: 'drawing', title: '关联 · 第 1 版', drawing_task_id: task, updated: now() - 30 },    // 后端修好后：kind=drawing
      ],
    })
    await login(page)
    await expect(win(page, 'wq')).toHaveCount(1)
    await expect(win(page, 'wlinked')).toHaveCount(0)
    await expect(win(page, 'wd')).toHaveCount(1)
  })
})

test.describe('记忆弹窗', () => {
  const open = async (page: Page) => {
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('win-project').click()
    await page.getByTestId('ov-mem-manage').click()
    await expect(page.getByTestId('memory-dialog')).toBeVisible()
  }
  const enterWindow = async (page: Page) => {
    await openProjectHome(page)
    await page.getByTestId('ph-window').first().click()
    await expect(page.getByTestId('user-msg')).toBeVisible()
  }

  test('项目记忆：标题与共用说明、类别筛选（含核对口径标签）、每条的来源与参考次数', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await enterWindow(page)
    await open(page)
    await expect(page.getByTestId('mem-title')).toContainText('项目记忆')
    await expect(page.getByTestId('mem-count')).toHaveText('3 条')
    await expect(page.getByTestId('mem-sub')).toContainText('滨江 3# 楼')
    await expect(page.getByTestId('mem-sub')).toContainText('2 个窗口共用（规范检索 1、图纸自查 1）')
    await expect(page.getByTestId('mem-note')).toContainText('只在本项目内使用')
    await expect(page.getByTestId('mem-item')).toHaveCount(3)
    await expect(page.getByTestId('mem-filter-stage4')).toHaveText('核对口径 0')      // 阶段 4：核对口径标签（项目里没有口径时是 0，数据来自口径接口，见 drawing-rules-stage4.spec.ts）
    // 筛选
    await page.getByTestId('mem-filter-检查范围').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(1)
    await expect(page.getByTestId('mem-text')).toContainText('首层为架空层')
    await expect(page.getByTestId('mem-source')).toContainText('你添加')
    await page.getByTestId('mem-filter-回答偏好').click()
    await expect(page.getByTestId('mem-source')).toContainText('导入自「旧项目记忆.md」')
    await expect(page.getByTestId('mem-source')).toContainText('导出人 chen_jz')
    await page.getByTestId('mem-filter-全部').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(3)
    await expect(page.getByTestId('mem-source').last()).toContainText('来自窗口「两部剪刀楼梯能否共用前室」')
    await expect(page.getByTestId('mem-uses').first()).toHaveText('还没有被参考')
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('memory-dialog')).toHaveCount(0)
  })

  test('添加（类别 + ≤60 字）、编辑、忘记（先确认）；条数同步到项目首页', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await enterWindow(page)
    await open(page)
    // 添加
    await page.getByTestId('mem-add').click()
    await page.getByTestId('mem-new-category').selectOption('回答偏好')
    await page.getByTestId('mem-new-text').fill('回答里先给结论再给条文')
    await expect(page.getByTestId('mem-new-len')).toHaveText('11 / 60')
    await page.getByTestId('mem-new-save').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(4)
    await expect(page.getByTestId('mem-item').first()).toContainText('回答偏好')
    await expect(page.getByTestId('mem-item').first()).toContainText('你添加')
    // 编辑
    await page.getByTestId('mem-item').first().getByTestId('mem-edit').click()
    await expect(page.getByTestId('mem-edit-text')).toHaveValue('回答里先给结论再给条文')
    await page.getByTestId('mem-edit-text').fill('回答先给结论，再列条文')
    await page.getByTestId('mem-edit-category').selectOption('检查范围')
    await page.getByTestId('mem-edit-save').click()
    await expect(page.getByTestId('mem-item').first()).toContainText('回答先给结论，再列条文')
    await expect(page.getByTestId('mem-item').first().getByTestId('mem-cat')).toHaveText('检查范围')
    // 忘记：先确认，取消不删
    await page.getByTestId('mem-item').first().getByTestId('mem-forget').click()
    await expect(page.getByTestId('mem-forget-box')).toContainText('项目里的所有窗口之后都不再参考它；已经给出的回答与检查结果不变')
    await page.getByTestId('mem-forget-cancel').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(4)
    await page.getByTestId('mem-item').first().getByTestId('mem-forget').click()
    await page.getByTestId('mem-forget-confirm').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(3)
    const st = await mockState(request)
    expect(st.pj.memOps.map((o: { op: string }) => o.op)).toEqual(['add', 'edit', 'forget'])
    await page.getByTestId('mem-close').click()
    await expect(page.getByTestId('ov-mem-more')).toHaveText('共 3 条')
  })

  test('右键项目编辑的项目记忆标签显示实时条数，支持添加、忘记和本项目导入导出', async ({ page, request }, testInfo) => {
    await seedAll(request)
    await login(page)
    await enterWindow(page)
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.screenshot({ path: testInfo.outputPath('规范检索窗口顶栏.png') })
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    const count = page.getByTestId('pf-memory-count')
    await expect(count).toHaveText('3')
    await page.getByTestId('pf-tab-memory').click()
    await expect(page.getByTestId('pf-memory-panel').getByTestId('mem-item')).toHaveCount(3)
    await page.screenshot({ path: testInfo.outputPath('项目编辑的项目记忆标签.png') })
    await page.getByTestId('mem-add').click()
    await page.getByTestId('mem-new-text').fill('地下室只做疏散自查')
    await page.getByTestId('mem-new-save').click()
    await expect(count).toHaveText('4')
    await page.getByTestId('mem-item').filter({ hasText: '地下室只做疏散自查' }).getByTestId('mem-forget').click()
    await page.getByTestId('mem-forget-confirm').click()
    await expect(count).toHaveText('3')
    await expect((await mockState(request)).pj.memOps.map((o: { op: string }) => o.op)).toEqual(['add', 'forget'])
    const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('mm-export').click()])
    expect(download.suggestedFilename()).toMatch(/^滨江 3# 楼_项目记忆_\d{8}\.md$/)
    await page.getByTestId('mm-file-input').setInputFiles({
      name: '项目记忆.md', mimeType: 'text/markdown',
      buffer: md('导出项目', ['| 项目事实 | 场地南侧设有消防车道 | |']),
    })
    await expect(page.getByTestId('mm-preview')).toBeVisible()
    await expect(page.getByTestId('mm-target')).toHaveCount(0)
    await page.getByTestId('mm-confirm').click()
    await expect(page.getByTestId('mm-msg')).toContainText('已导入 1 条记忆到「滨江 3# 楼」')
    await expect(page.getByTestId('mem-list')).toContainText('场地南侧设有消防车道')
    await expect(count).toHaveText('4')
  })

  test('项目编辑读取延迟时显示读取状态且项目记忆标签可点，读到后回填名称与条数', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    let release!: () => void
    const held = new Promise<void>(r => { release = r })
    await page.route('**/api/projects/pa', async route => {
      if (route.request().method() !== 'GET') return route.continue()
      await held
      await route.continue()
    })
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    await expect(page.getByTestId('pf-loading')).toContainText('正在读取项目信息')
    await expect(page.getByTestId('pf-loading')).toHaveAttribute('role', 'status')
    await expect(page.getByTestId('pf-name')).toBeDisabled()
    await expect(page.getByTestId('pf-submit')).toBeDisabled()
    const memTab = page.getByTestId('pf-tab-memory')
    await expect(memTab).toBeEnabled()
    await expect(memTab).toHaveText('项目记忆')
    await expect(memTab).not.toContainText('…')
    await memTab.click()
    await expect(page.getByTestId('pf-memory-panel')).toBeVisible()
    await expect(page.getByTestId('pf-memory-panel').getByTestId('mem-item')).toHaveCount(3)
    await expect(page.getByTestId('pf-memory-count')).toHaveText('3')
    await expect(page.getByTestId('mem-sub')).not.toContainText('null')
    release()
    await expect(page.getByTestId('mem-sub')).toHaveText('滨江 3# 楼')
    await page.getByTestId('pf-tab-basic').click()
    await expect(page.getByTestId('pf-loading')).toHaveCount(0)
    await expect(page.getByTestId('pf-name')).toHaveValue('滨江 3# 楼')
    await expect(page.getByTestId('pf-name')).toBeEnabled()
    await expect(page.getByTestId('pf-submit')).toBeEnabled()
    await expect(page.getByTestId('pf-memory-count')).toHaveText('3')
  })

  test('项目编辑读取超 10 秒与失败时出现重试，重试后正常读出并丢弃旧请求', async ({ page, request }) => {
    await seedAll(request)
    await page.clock.install()
    await login(page)
    let calls = 0
    let resolveFirst!: () => void
    const firstHeld = new Promise<void>(r => { resolveFirst = r })
    await page.route('**/api/projects/pa', async route => {
      if (route.request().method() !== 'GET') return route.continue()
      calls += 1
      if (calls === 1) {
        const res = await route.fetch()
        const data = await res.json()
        await firstHeld
        await route.fulfill({ response: res, json: { ...data, name: '旧请求项目名称' } })
        return
      }
      if (calls === 2) {
        await route.fulfill({ status: 500, json: { detail: '项目信息读取失败，请稍后重试' } })
        return
      }
      await route.continue()
    })
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    await expect(page.getByTestId('pf-loading')).toContainText('正在读取项目信息')
    await page.clock.fastForward(10_500)
    await expect(page.getByTestId('pf-loading')).toContainText('读取较慢，仍在等待')
    await expect(page.getByTestId('pf-retry')).toBeVisible()
    await page.getByTestId('pf-retry').click()
    await expect(page.getByTestId('pf-error')).toContainText('项目信息读取失败，请稍后重试')
    await expect(page.getByTestId('pf-retry')).toBeVisible()
    await page.getByTestId('pf-retry').click()
    await expect(page.getByTestId('pf-name')).toHaveValue('滨江 3# 楼')
    await expect(page.getByTestId('pf-memory-count')).toHaveText('3')
    resolveFirst()
    await expect(page.getByTestId('pf-name')).toHaveValue('滨江 3# 楼')
  })

  test('后端 400 / 409（重复、已满上限）显示后端的 detail', async ({ page, request }) => {
    await seedAll(request)
    await seedMem(request, [], { project: 3 })
    await login(page)
    await enterWindow(page)
    await open(page)
    await page.getByTestId('mem-add').click()
    await page.getByTestId('mem-new-text').fill('阳台均为封闭阳台')
    await page.getByTestId('mem-new-save').click()
    await expect(page.getByTestId('mem-error')).toHaveText('已有相同的记忆')
    await page.getByTestId('mem-new-text').fill('一梯四户')
    await page.getByTestId('mem-new-save').click()
    await expect(page.getByTestId('mem-error')).toHaveText('项目记忆已达 3 条上限，请先忘记一些再添加。')
    await expect(page.getByTestId('mem-item')).toHaveCount(3)
  })

  test('本窗口记忆：未放入项目的窗口，说明写明只在这个窗口内使用', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await win(page, 'wl1').getByRole('button').click()
    await expect(page.getByTestId('user-msg')).toBeVisible()
    await expect(page.getByTestId('win-project')).toHaveCount(0)
    await expect(page.getByTestId('open-memory')).toHaveCount(0)
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-tab-memory').click()
    await expect(page.getByTestId('mm-win-text')).toHaveText('1 个窗口共 1 条窗口记忆')
    await page.getByTestId('mm-win-view').click()
    await page.getByTestId('mm-win-open').click()
    await expect(page.getByTestId('memory-dialog')).toHaveAttribute('data-scope', 'window')
    await expect(page.getByTestId('mem-title')).toContainText('本窗口记忆')
    await expect(page.getByTestId('mem-note')).toContainText('只在这个窗口内使用')
    await expect(page.getByTestId('mem-note')).toContainText('移入项目')
    await page.getByTestId('mem-add').click()
    await page.getByTestId('mem-new-text').fill('一梯两户，每户设一部入户电梯厅')
    await page.getByTestId('mem-new-save').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(2)
    const added = page.getByTestId('mem-item').filter({ hasText: '一梯两户，每户设一部入户电梯厅' })
    await added.getByTestId('mem-edit').click()
    await page.getByTestId('mem-edit-text').fill('一梯两户，电梯厅共用')
    await page.getByTestId('mem-edit-save').click()
    await page.getByTestId('mem-item').filter({ hasText: '一梯两户，电梯厅共用' }).getByTestId('mem-forget').click()
    await expect(page.getByTestId('mem-forget-box')).toContainText('这个窗口之后不再参考它')
    await page.getByTestId('mem-forget-confirm').click()
    await expect(page.getByTestId('mem-item')).toHaveCount(1)
  })
})

test.describe('记忆管理', () => {
  const openMgmt = async (page: Page) => {
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-tab-memory').click()
    await expect(page.getByTestId('acc-memory')).toBeVisible()
  }
  test('项目表：项目 / 记忆条数 / 最近写入；"查看与编辑"打开记忆弹窗；"导出"下载 项目名_项目记忆_日期.md', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openMgmt(page)
    const rowA = page.locator('[data-testid="mm-row"][data-pid="pa"]')
    await expect(rowA.getByTestId('mm-name')).toHaveText('滨江 3# 楼')
    await expect(rowA.getByTestId('mm-count')).toHaveText('3 条')
    await expect(rowA.getByTestId('mm-last')).toContainText(/\d\d\/\d\d \d\d:\d\d/)
    const rowB = page.locator('[data-testid="mm-row"][data-pid="pb"]')
    await expect(rowB.getByTestId('mm-count')).toHaveText('0 条')
    await expect(rowB.getByTestId('mm-export')).toBeDisabled()                         // 没有记忆不导出
    // 导出
    const [dl] = await Promise.all([page.waitForEvent('download'), rowA.getByTestId('mm-export').click()])
    expect(dl.suggestedFilename()).toMatch(/^滨江 3# 楼_项目记忆_\d{8}\.md$/)
    await expect(page.getByTestId('mm-msg')).toContainText('已导出「滨江 3# 楼_项目记忆_')
    // 导出全部项目记忆（zip）
    const [dlAll] = await Promise.all([page.waitForEvent('download'), page.getByTestId('memory-export-all').click()])
    expect(dlAll.suggestedFilename()).toMatch(/^全部项目记忆_\d{8}\.zip$/)
    await expect(page.getByTestId('mm-msg')).toContainText('已导出「全部项目记忆_')
    // 查看与编辑
    await rowA.getByTestId('mm-view').click()
    await expect(page.getByTestId('memory-dialog')).toHaveAttribute('data-scope', 'project')
    await page.getByTestId('mem-forget').first().click()
    await page.getByTestId('mem-forget-confirm').click()
    await page.getByTestId('mem-close').click()
    await expect(rowA.getByTestId('mm-count')).toHaveText('2 条')
    // 未放入项目的窗口
    await expect(page.getByTestId('mm-win-text')).toHaveText('1 个窗口共 1 条窗口记忆')
    await page.getByTestId('mm-win-view').click()
    await page.getByTestId('mm-win-open').click()
    await expect(page.getByTestId('memory-dialog')).toHaveAttribute('data-scope', 'window')
  })

  test('导入：预览（文件名、条数、导出人、日期、条目可勾选）→ 选项目 → 导入 N 条，显示导入与跳过结果', async ({ page, request }) => {
    await seedAll(request)
    await seedMem(request, [{ project_id: 'pb', category: '项目事实', text: '地下室不在本次自查范围' }])
    await login(page)
    await openMgmt(page)
    await page.getByTestId('mm-file-input').setInputFiles({
      name: '滨江3#楼_项目记忆_20261118.md', mimeType: 'text/markdown',
      buffer: md('滨江 3# 楼', ['| 项目事实 | 标准层为一梯四户，设两部剪刀楼梯 | 窗口A |', '| 检查范围 | 地下室不在本次自查范围 | 手动添加 |', '| 回答偏好 | 回答里先给结论再给条文 | |']),
    })
    await expect(page.getByTestId('mm-preview')).toBeVisible()
    await expect(page.getByTestId('mm-preview-file')).toHaveText('滨江3#楼_项目记忆_20261118.md')
    await expect(page.getByTestId('mm-preview-meta')).toContainText('3 条记忆')
    await expect(page.getByTestId('mm-preview-meta')).toContainText('导出人 chen_jz')
    await expect(page.getByTestId('mm-preview-meta')).toContainText('11/18')
    await expect(page.getByTestId('mm-preview-check')).toHaveCount(3)
    await expect(page.getByTestId('mm-confirm')).toHaveText('导入 3 条')
    await page.getByTestId('mm-preview-check').nth(2).uncheck()
    await expect(page.getByTestId('mm-confirm')).toHaveText('导入 2 条')
    await page.getByTestId('mm-target').selectOption({ label: '90 m² 公寓' })
    await page.getByTestId('mm-confirm').click()
    // 第 2 条与目标项目里已有的记忆重复，被后端跳过
    await expect(page.getByTestId('mm-msg')).toContainText('已导入 1 条记忆到「90 m² 公寓」')
    await expect(page.getByTestId('mm-msg')).toContainText('跳过 1 条（重复）')
    await expect(page.getByTestId('mm-preview')).toHaveCount(0)
    await expect(page.locator('[data-testid="mm-row"][data-pid="pb"]').getByTestId('mm-count')).toHaveText('2 条')
  })

  test('导入：格式不对时显示后端的 detail；预览可取消', async ({ page, request }) => {
    await seedAll(request)
    await login(page)
    await openMgmt(page)
    await page.getByTestId('mm-file-input').setInputFiles({ name: '不是记忆.md', mimeType: 'text/markdown', buffer: Buffer.from('# 随便写的\n\n没有格式标记') })
    await expect(page.getByTestId('mm-error')).toContainText('format=1')
    await expect(page.getByTestId('mm-preview')).toHaveCount(0)
    await page.getByTestId('mm-file-input').setInputFiles({ name: '滨江.md', mimeType: 'text/markdown', buffer: md('滨江 3# 楼', ['| 项目事实 | 一梯四户 | |']) })
    await expect(page.getByTestId('mm-preview')).toBeVisible()
    await expect(page.getByTestId('mm-error')).toHaveCount(0)
    await page.getByTestId('mm-cancel').click()
    await expect(page.getByTestId('mm-preview')).toHaveCount(0)
  })

  test('本地版设置里也有记忆管理分区（本地模式）', async ({ page, request }) => {
    await seedAll(request)
    await request.post(`${MOCK}/__mock/config`, { data: { local: true } })
    await page.goto('/#/settings')
    await expect(page.getByTestId('settings-shell')).toBeVisible()
    await page.getByTestId('acc-tab-memory').click()
    await expect(page.getByTestId('acc-memory')).toBeVisible()
    await expect(page.locator('[data-testid="mm-row"][data-pid="pa"]').getByTestId('mm-count')).toHaveText('3 条')
    const [dlAll] = await Promise.all([page.waitForEvent('download'), page.getByTestId('memory-export-all').click()])
    expect(dlAll.suggestedFilename()).toMatch(/^全部项目记忆_\d{8}\.zip$/)
  })

  test('没有任何项目记忆时"导出全部项目记忆"按钮灰显', async ({ page, request }) => {
    await seed(request, { projects: [{ id: 'p0', name: '空项目', info: {} }] })
    await login(page)
    await openMgmt(page)
    await expect(page.getByTestId('memory-export-all')).toBeDisabled()
  })
})
