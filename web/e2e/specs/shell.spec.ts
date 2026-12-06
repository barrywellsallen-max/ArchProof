// 阶段 2 任务 ④：新外壳——左栏（项目分组、折叠、右键菜单）、新窗口、新建 / 编辑 / 删除项目、移入项目、删除窗口、个人中心。
// 后端用 e2e/mock-server.mjs（mock-projects.mjs 实现任务 ①、② 的接口，数据放内存）。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, PASSWORD, USER, askAndWait, dwg, login, mockState, openDrawingPage, reset, seedDrawing } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request) })

type Seed = { projects?: Record<string, unknown>[]; windows?: Record<string, unknown>[] }
const seed = async (request: APIRequestContext, body: Seed) => (await (await request.post(`${MOCK}/__mock/project`, { data: body })).json()).ids as string[]
const now = () => Date.now() / 1000

/** 两个项目 + 未放入项目的窗口：项目 A 里有一个规范检索窗口和一个图纸窗口；项目 B 里一个窗口；未放入项目两个窗口 */
async function seedBasic(request: APIRequestContext) {
  const task = await seedDrawing(request, { name: '滨江楼.dwg', status: 'done' })
  await seed(request, {
    projects: [{ id: 'pa', name: '滨江 3# 楼', description: '一类高层住宅', info: { 建筑类型: '住宅', 层数: 30 } }, { id: 'pb', name: '90 m² 公寓', info: {} }],
    windows: [
      { id: 'wa1', title: '两部剪刀楼梯能否共用前室', project_id: 'pa', updated: now() - 10 },
      { id: 'wa2', kind: 'drawing', title: '滨江楼 · 第 1 版', project_id: 'pa', drawing_task_id: task, updated: now() - 20 },
      { id: 'wb1', title: '公寓走廊净宽', project_id: 'pb', updated: now() - 30 },
      { id: 'wl1', title: '高层住宅阳台栏杆高度', updated: now() - 40 },
      { id: 'wl2', title: '住宅电梯设置要求', info: { 层数: 18 }, updated: now() - 50 },
    ],
  })
}

const win = (page: Page, sid: string) => page.locator(`[data-sid="${sid}"]`)
const proj = (page: Page, pid: string) => page.locator(`[data-testid="sb-project"][data-pid="${pid}"]`)

test.describe('左栏', () => {
  test('项目分组：标题 ▾/▸ 折叠并显示窗口数；窗口有两种图标；未放入项目分组；当前窗口高亮', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await expect(page.getByTestId('sb-project')).toHaveCount(2)
    const a = proj(page, 'pa'), b = proj(page, 'pb')
    // 第一个项目默认展开，其余折叠；折叠时标题旁显示窗口数
    await expect(a.getByTestId('sb-project-windows')).toBeVisible()
    await expect(a.getByTestId('sb-project-toggle')).toHaveText('▾')
    await expect(b.getByTestId('sb-project-windows')).toHaveCount(0)
    await expect(b.getByTestId('sb-project-toggle')).toHaveText('▸')
    await expect(b.getByTestId('sb-project-count')).toHaveText('1')
    await expect(a.getByTestId('sb-project-count')).toHaveCount(0)
    await b.getByTestId('sb-project-toggle').click()                          // 阶段 2 任务 ⑤：点标题文字进项目首页，折叠 / 展开只点 ▾/▸
    await expect(b.getByTestId('sb-project-windows')).toBeVisible()
    await a.getByTestId('sb-project-toggle').click()
    await expect(a.getByTestId('sb-project-windows')).toHaveCount(0)
    await expect(a.getByTestId('sb-project-count')).toHaveText('2')
    await a.getByTestId('sb-project-toggle').click()
    // 两种窗口图标
    await expect(win(page, 'wa1').getByTestId('win-kind')).toHaveAttribute('aria-label', '规范检索窗口')
    await expect(win(page, 'wa2').getByTestId('win-kind')).toHaveAttribute('aria-label', '图纸自查窗口')
    // 未放入项目分组
    await expect(page.getByTestId('history-item')).toHaveCount(4)             // wa1 + wb1（展开后）+ wl1 + wl2：规范检索窗口
    await expect(page.getByTestId('history-list').getByTestId('history-item')).toHaveCount(2)
    // 点窗口打开它并高亮
    await win(page, 'wl2').getByRole('button').click()
    await expect(page.getByTestId('user-msg')).toBeVisible()
    await expect(win(page, 'wl2')).toHaveAttribute('aria-current', 'true')
    await expect(win(page, 'wl1')).not.toHaveAttribute('aria-current', 'true')
  })

  test('没有项目、没有窗口时：分组下有说明；窗口带"项目信息不一致"小标注', async ({ page, request }) => {
    await login(page)
    await expect(page.getByTestId('sb-projects-empty')).toBeVisible()
    await expect(page.getByTestId('history-empty')).toBeVisible()
    await seed(request, { projects: [{ id: 'pa', name: '项目甲' }], windows: [{ id: 'wm', title: '层数不一致的窗口', project_id: 'pa', mismatch: true }] })
    await page.reload()
    await expect(win(page, 'wm').getByTestId('info-mismatch-tag')).toHaveText('项目信息不一致')
  })

  test('点项目里的图纸窗口：取关联任务后进入图纸页；点规范检索窗口读取历史', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wa2').getByRole('button').click()
    await expect(page.getByTestId('drawing-result')).toBeVisible()
    await expect(page.getByTestId('result-file')).toHaveText('滨江楼.dwg')
    await expect(win(page, 'wa2')).toHaveAttribute('aria-current', 'true')
    await win(page, 'wa1').getByRole('button').click()
    await expect(page.getByTestId('user-msg')).toBeVisible()
    await expect(win(page, 'wa1')).toHaveAttribute('aria-current', 'true')
  })

  test('右键菜单：项目标题 = 项目编辑 / 删除项目；未放入项目的窗口 = 移入项目 / 重命名 / 删除窗口；项目里的窗口 = 重命名 / 删除窗口', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    const menu = page.getByTestId('ctx-menu')
    await expect(menu).toContainText('项目编辑')
    await expect(menu).toContainText('删除项目…')
    await expect(menu.getByRole('menuitem')).toHaveCount(2)
    await page.keyboard.press('Escape')
    await expect(menu).toHaveCount(0)
    await win(page, 'wl1').click({ button: 'right' })
    await expect(menu.getByRole('menuitem')).toHaveCount(3)
    await expect(page.getByTestId('ctx-move')).toContainText('移入项目')
    await expect(page.getByTestId('ctx-rename-window')).toContainText('重命名')
    await expect(page.getByTestId('ctx-delete-window')).toBeVisible()
    await page.getByTestId('ctx-move').click()
    const sub = page.getByTestId('ctx-submenu')
    await expect(sub.getByTestId('ctx-target')).toHaveCount(2)
    await expect(sub.getByTestId('ctx-target').first()).toHaveText('滨江 3# 楼')
    await expect(sub.getByTestId('ctx-new-project-move')).toHaveText('＋ 新建项目并移入')
    await page.getByTestId('menu-cover').click({ position: { x: 5, y: 5 } })
    await expect(menu).toHaveCount(0)
    await win(page, 'wa1').click({ button: 'right' })
    await expect(menu.getByRole('menuitem')).toHaveCount(2)
    await expect(page.getByTestId('ctx-rename-window')).toContainText('重命名')
    await expect(menu).toContainText('删除窗口')
    await expect(page.getByTestId('ctx-move')).toHaveCount(0)
  })
})

test.describe('新窗口与新建项目', () => {
  test('新窗口：标题、输入框、上传图纸按钮、不放入项目下拉与说明、示例问题、底部规范清单与免责声明', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    const nw = page.getByTestId('new-window')
    await expect(nw.getByRole('heading')).toHaveText('今天查规范，还是自查图纸？')
    await expect(page.getByTestId('nw-attach')).toContainText('上传图纸')
    await expect(page.getByTestId('nw-project')).toContainText('不放入项目')
    await expect(page.getByTestId('nw-hint')).toContainText('不放入项目时，记忆只在这个窗口内有效')
    await page.getByTestId('nw-project').click()
    await expect(page.getByTestId('nw-project-option')).toHaveCount(3)          // 不放入项目 + 两个项目
    await page.getByTestId('nw-project-option').nth(1).click()
    await expect(page.getByTestId('nw-project')).toContainText('滨江 3# 楼')
    await expect(page.getByTestId('nw-hint')).toContainText('这个窗口会放入「滨江 3# 楼」，与项目里的其他窗口共用项目记忆与项目信息。')
    await expect(page.getByTestId('nw-examples').getByRole('button')).toHaveCount(3)
    await expect(nw).toContainText('已收录规范 13 本')
    await expect(nw).toContainText('AI 可能会犯错，结果仅供参考。')
    await page.getByTestId('open-standards').click()                              // 已收录规范清单入口（原表头）
    await expect(page.getByTestId('standards-dialog')).toBeVisible()
  })

  test('新建项目：名称必填；后端 400（重名）显示 detail；创建后进入新窗口并默认选中，第一条消息带 project_id', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await page.getByTestId('sb-new-project').click()
    await expect(page.getByTestId('project-dialog')).toContainText('新建项目')
    await expect(page.getByTestId('pf-submit')).toBeDisabled()                  // 名称必填
    await page.getByTestId('pf-name').fill('滨江 3# 楼')                         // 与已有项目重名
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('pf-error')).toHaveText('已有同名项目，请换一个名称')
    await page.getByTestId('pf-name').fill('新项目乙')
    await page.getByTestId('pf-desc').fill('说明文字')
    await page.getByTestId('pf-info-建筑类型').fill('住宅')
    await page.getByTestId('pf-info-层数').fill('18')
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('project-dialog')).toHaveCount(0)
    await expect(page.getByTestId('sb-project')).toHaveCount(3)
    await expect(page.getByTestId('new-window')).toBeVisible()                    // 进入新窗口
    await expect(page.getByTestId('nw-project')).toContainText('新项目乙')         // 默认选中这个项目
    await askAndWait(page, '电梯有什么要求')
    const chats = (await mockState(request)).chats as { project_id: string | null }[]
    expect(chats).toHaveLength(1)
    expect(chats[0]!.project_id).toBeTruthy()
    // 左栏里这个项目下出现这个窗口
    await expect(page.getByTestId('sb-project').first().getByTestId('history-item')).toHaveCount(1)
    // 不放入项目时第一条消息不带 project_id
    await page.getByTestId('new-chat').click()
    await askAndWait(page, '楼梯呢')
    expect(((await mockState(request)).chats as { project_id: string | null }[])[1]!.project_id).toBeNull()
  })

  test('新窗口选了图纸：输入框显示文件名（可移除）、占位文字变化；回车进入上传页并预填文件，上传带 project_id 并在左栏出现图纸窗口', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await page.getByTestId('nw-project').click()
    await page.getByTestId('nw-project-option').nth(2).click()                    // 90 m² 公寓
    await page.getByTestId('nw-file-input').setInputFiles({ name: '读图.txt', mimeType: 'text/plain', buffer: Buffer.alloc(8) })
    await expect(page.getByTestId('nw-file-error')).toContainText('仅接受 .dwg')
    await page.getByTestId('nw-file-input').setInputFiles(dwg('新图.dwg'))
    await expect(page.getByTestId('nw-file-name')).toHaveText('新图.dwg')
    await expect(page.getByTestId('input')).toHaveAttribute('placeholder', /按回车开始图纸自查/)
    await page.getByTestId('nw-file-remove').click()
    await expect(page.getByTestId('nw-file')).toHaveCount(0)
    await expect(page.getByTestId('input')).toHaveAttribute('placeholder', /直接输入规范问题/)
    await page.getByTestId('nw-file-input').setInputFiles(dwg('新图.dwg'))
    await page.getByTestId('input').press('Enter')
    await expect(page.getByTestId('drawing-upload')).toBeVisible()
    await expect(page.getByTestId('picked-file')).toHaveText('新图.dwg')            // 预填，不用再选一次
    await page.getByTestId('agree-privacy').check()
    await page.getByTestId('start-check').click()
    await expect(page).toHaveURL(/#\/drawing\/[^/]+$/)
    const st = await mockState(request)
    const t = (st.drawing as { name: string; uploaded?: { fields: Record<string, string> } }[]).find(x => x.name === '新图.dwg')!
    expect(t.uploaded!.fields.project_id).toBe('pb')
    await expect(proj(page, 'pb').getByTestId('history-drawing')).toHaveCount(1)
    await expect(proj(page, 'pb').getByTestId('history-drawing')).toContainText('新图 · 第 1 版')
  })

  test('不放入项目时上传图纸：先建窗口再带 session_id，图纸窗口出现在"未放入项目"里', async ({ page, request }) => {
    await login(page)
    await page.getByTestId('nw-file-input').setInputFiles(dwg('独立图.dwg'))
    await page.getByTestId('send').click()
    await expect(page.getByTestId('drawing-upload')).toBeVisible()
    await page.getByTestId('agree-privacy').check()
    await page.getByTestId('start-check').click()
    await expect(page).toHaveURL(/#\/drawing\/[^/]+$/)
    const st = await mockState(request)
    const t = (st.drawing as { name: string; uploaded?: { fields: Record<string, string> } }[]).find(x => x.name === '独立图.dwg')!
    expect(t.uploaded!.fields.session_id).toBeTruthy()
    expect(t.uploaded!.fields.project_id).toBeUndefined()
    await expect(page.getByTestId('history-list').getByTestId('history-drawing')).toContainText('独立图 · 第 1 版')
  })
})

test.describe('项目编辑与删除', () => {
  test('项目编辑：预填现有值；保存时提交全部 6 个字段（清空的字段不再提交）；重名显示 detail', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-edit').click()
    await expect(page.getByTestId('project-dialog')).toContainText('项目编辑')
    await expect(page.getByTestId('pf-name')).toHaveValue('滨江 3# 楼')
    await expect(page.getByTestId('pf-desc')).toHaveValue('一类高层住宅')
    await expect(page.getByTestId('pf-info-建筑类型')).toHaveValue('住宅')
    await expect(page.getByTestId('pf-info-层数')).toHaveValue('30')
    await expect(page.getByTestId('pf-info-所在地区')).toHaveValue('')
    await page.getByTestId('pf-name').fill('90 m² 公寓')
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('pf-error')).toHaveText('已有同名项目，请换一个名称')
    await page.getByTestId('pf-name').fill('滨江 3# 楼（改）')
    await page.getByTestId('pf-info-层数').fill('')
    await page.getByTestId('pf-info-所在地区').fill('杭州')
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('project-dialog')).toHaveCount(0)
    await expect(proj(page, 'pa').getByTestId('sb-project-title')).toContainText('滨江 3# 楼（改）')
    const patch = ((await mockState(request)).pj.moves as { patch?: string; body: { name: string; info: Record<string, unknown> } }[]).filter(m => m.patch).at(-1)!
    expect(patch.body.name).toBe('滨江 3# 楼（改）')
    expect(patch.body.info).toEqual({ 建筑类型: '住宅', 所在地区: '杭州' })
  })

  test('删除项目：列出将删除的内容；名称一致才能删；一键填入名称；删除后左栏刷新，当前窗口在被删项目里时回到新窗口', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wa1').getByRole('button').click()                              // 打开项目 A 里的窗口
    await expect(page.getByTestId('user-msg')).toBeVisible()
    await proj(page, 'pa').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-delete').click()
    const dlg = page.getByTestId('delete-project-dialog')
    await expect(dlg).toContainText('删除项目「滨江 3# 楼」？')
    await expect(page.getByTestId('dp-windows')).toHaveText('2 个窗口（规范检索 1、图纸自查 1）及其中的对话')
    await expect(page.getByTestId('dp-drawings')).toContainText('图纸检查结果 1 版')
    await expect(page.getByTestId('dp-memories')).toContainText('项目信息与项目记忆 0 条')
    await expect(page.getByTestId('dp-confirm')).toBeDisabled()
    await page.getByTestId('dp-name-input').fill('滨江 3# 楼 ')                      // 名称不一致
    await expect(page.getByTestId('dp-confirm')).toBeDisabled()
    await page.getByTestId('dp-fill').click()                                       // 一键填入名称
    await expect(page.getByTestId('dp-name-input')).toHaveValue('滨江 3# 楼')
    await expect(page.getByTestId('dp-confirm')).toBeEnabled()
    await page.getByTestId('dp-confirm').click()
    await expect(dlg).toHaveCount(0)
    await expect(page.getByTestId('sb-project')).toHaveCount(1)
    await expect(page.getByTestId('new-window')).toBeVisible()                      // 当前窗口在被删项目里：回到新窗口
    expect((await mockState(request)).pj.deletes).toEqual([{ project: 'pa', windows: 2 }])
  })

  test('删除项目：有图纸排队或检查中返回 409，显示后端的 detail，什么都不删', async ({ page, request }) => {
    await seed(request, { projects: [{ id: 'pr', name: '检查中的项目' }], windows: [{ id: 'wr', kind: 'drawing', title: '检查中 · 第 1 版', project_id: 'pr', running: true }] })
    await login(page)
    await proj(page, 'pr').getByTestId('sb-project-title').click({ button: 'right' })
    await page.getByTestId('ctx-project-delete').click()
    await page.getByTestId('dp-fill').click()
    await page.getByTestId('dp-confirm').click()
    await expect(page.getByTestId('dp-error')).toHaveText('项目里有图纸正在排队或检查，请等检查完成后再删除。')
    await expect(page.getByTestId('delete-project-dialog')).toBeVisible()
    await page.getByTestId('dp-cancel').click()
    await expect(page.getByTestId('sb-project')).toHaveCount(1)
  })
})

test.describe('移入项目与删除窗口', () => {
  test('移入项目（无差异）：直接移入，窗口出现在项目里', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wl1').click({ button: 'right' })
    await page.getByTestId('ctx-move').click()
    await page.getByTestId('ctx-target').nth(1).click()                              // 项目 B（90 m² 公寓）：按更新时间排在后面
    await expect(page.getByTestId('mismatch-dialog')).toHaveCount(0)
    await expect(page.getByTestId('history-list').getByTestId('history-item')).toHaveCount(1)
    await page.getByTestId('sb-project').nth(1).getByTestId('sb-project-title').click()
    await expect.poll(async () => ((await mockState(request)).pj.moves as { session?: string }[]).length).toBe(1)
    const m = ((await mockState(request)).pj.moves as { session: string; project: string; info_choice: string | null }[])[0]!
    expect(m.session).toBe('wl1')
  })

  test('移入项目（有差异）：弹出差异（字段、窗口里的值、项目里的值），“按项目信息修改”再调一次', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wl2').click({ button: 'right' })                                // 窗口里层数 18，项目 A 里层数 30
    await page.getByTestId('ctx-move').click()
    await page.getByTestId('ctx-target').first().click()
    const dlg = page.getByTestId('mismatch-dialog')
    await expect(dlg).toBeVisible()
    await expect(dlg).toContainText('滨江 3# 楼')
    await expect(page.getByTestId('mm-row')).toHaveCount(1)
    await expect(page.getByTestId('mm-row')).toContainText('层数')
    await expect(page.getByTestId('mm-row')).toContainText('18')
    await expect(page.getByTestId('mm-row')).toContainText('30')
    await page.getByTestId('mm-use-project').click()
    await expect(dlg).toHaveCount(0)
    await expect(proj(page, 'pa').getByTestId('sb-project-windows').locator('[data-sid="wl2"]')).toBeVisible()
    await expect(win(page, 'wl2').getByTestId('info-mismatch-tag')).toHaveCount(0)
    expect(((await mockState(request)).pj.moves as { info_choice?: string | null }[]).at(-1)!.info_choice).toBe('use_project')
  })

  test('移入项目（有差异）：选“保持不变”，窗口标题旁出现“项目信息不一致”', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wl2').click({ button: 'right' })
    await page.getByTestId('ctx-move').click()
    await page.getByTestId('ctx-target').first().click()
    await page.getByTestId('mm-keep').click()
    await expect(page.getByTestId('mismatch-dialog')).toHaveCount(0)
    await expect(win(page, 'wl2').getByTestId('info-mismatch-tag')).toHaveText('项目信息不一致')
    expect(((await mockState(request)).pj.moves as { info_choice?: string | null }[]).at(-1)!.info_choice).toBe('keep')
  })

  test('“＋ 新建项目并移入”：创建后直接把右键的窗口移入，不进新窗口', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await win(page, 'wl1').click({ button: 'right' })
    await page.getByTestId('ctx-move').click()
    await page.getByTestId('ctx-new-project-move').click()
    await page.getByTestId('pf-name').fill('由窗口新建的项目')
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('project-dialog')).toHaveCount(0)
    await expect(page.getByTestId('sb-project')).toHaveCount(3)
    await expect(page.getByTestId('history-list').getByTestId('history-item')).toHaveCount(1)       // wl1 已离开“未放入项目”
    const m = ((await mockState(request)).pj.moves as { session?: string }[]).filter(x => x.session)
    expect(m.at(-1)!.session).toBe('wl1')
  })

  test('删除窗口：确认后删除；图纸窗口的确认文案写明“检查结果与图纸文件一并删除”；409 显示后端 detail', async ({ page, request }) => {
    const task = await seedDrawing(request, { name: '要删的图.dwg', status: 'done' })
    await seed(request, { windows: [
      { id: 'wq', title: '普通窗口', updated: now() - 5 },
      { id: 'wd', kind: 'drawing', title: '要删的图 · 第 1 版', drawing_task_id: task, updated: now() - 6 },
      { id: 'wrun', kind: 'drawing', title: '检查中的图 · 第 1 版', running: true, updated: now() - 7 },
    ] })
    await login(page)
    await win(page, 'wq').click({ button: 'right' })
    await page.getByTestId('ctx-delete-window').click()
    await expect(page.getByTestId('dw-text')).toHaveText('窗口里的对话将被删除，删除后无法恢复。')
    await page.getByTestId('dw-cancel').click()
    await expect(win(page, 'wq')).toHaveCount(1)
    await win(page, 'wd').click({ button: 'right' })
    await page.getByTestId('ctx-delete-window').click()
    await expect(page.getByTestId('dw-text')).toContainText('检查结果与图纸文件一并删除')
    await page.getByTestId('dw-confirm').click()
    await expect(win(page, 'wd')).toHaveCount(0)
    await win(page, 'wrun').click({ button: 'right' })
    await page.getByTestId('ctx-delete-window').click()
    await page.getByTestId('dw-confirm').click()
    await expect(page.getByTestId('dw-error')).toHaveText('这份图纸正在排队或检查，请等检查完成后再删除。')
    await page.getByTestId('dw-cancel').click()
    await expect(win(page, 'wrun')).toHaveCount(1)
  })
})

test.describe('个人中心', () => {
  test('左下角账号进入个人中心：不显示左栏；账号、项目管理、记忆管理三个分区；返回应用', async ({ page, request }) => {
    await seedBasic(request)
    await login(page)
    await page.getByTestId('open-account').click()
    await expect(page).toHaveURL(/#\/account$/)
    await expect(page.getByTestId('account-page')).toBeVisible()
    await expect(page.locator('.acc-brand')).toHaveText('筑查 ArchProof')            // 个人中心与左栏品牌一致
    await expect(page.getByTestId('sidebar')).toHaveCount(0)
    await expect(page.getByTestId('acc-back')).toContainText('返回应用')
    await expect(page.getByTestId('acc-username')).toHaveText(USER)
    await expect(page.getByTestId('acc-meta')).toContainText('已设置密保问题')
    await expect(page.getByTestId('acc-tab-account')).toBeVisible()
    await expect(page.getByTestId('acc-tab-projects')).toBeVisible()
    await expect(page.getByTestId('acc-tab-memory')).toBeVisible()                  // 阶段 2 任务 ⑤：记忆管理分区（详见 pages.spec.ts）
    // 项目管理：项目 / 窗口 / 图纸 / 记忆 / 最近使用 / 操作
    await page.getByTestId('acc-tab-projects').click()
    await expect(page.getByTestId('acc-project-count')).toHaveText('2 个项目')
    const row = page.locator('[data-testid="acc-project-row"][data-pid="pa"]')
    await expect(row.getByTestId('acc-project-name')).toHaveText('滨江 3# 楼')
    await expect(row.getByTestId('acc-project-windows')).toHaveText('2')
    await expect(row.getByTestId('acc-project-drawings')).toContainText('1 份')
    await row.getByTestId('acc-edit').click()                                       // 与左栏共用的编辑对话框
    await expect(page.getByTestId('pf-name')).toHaveValue('滨江 3# 楼')
    await page.getByTestId('pf-cancel').click()
    await row.getByTestId('acc-delete').click()
    await expect(page.getByTestId('delete-project-dialog')).toBeVisible()
    await page.getByTestId('dp-cancel').click()
    await page.getByTestId('acc-new-project').click()
    await page.getByTestId('pf-name').fill('从个人中心新建')
    await page.getByTestId('pf-submit').click()
    await expect(page.getByTestId('new-window')).toBeVisible()                      // 创建后进入新窗口
    await expect(page.getByTestId('nw-project')).toContainText('从个人中心新建')
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-back').click()
    await expect(page.getByTestId('sidebar')).toBeVisible()
  })

  test('修改密码：旧密码错误显示后端提示；成功后用新密码重新登录；两次新密码不一致不提交', async ({ page, request }) => {
    await login(page)
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-change-password').click()
    await page.getByTestId('pw-old').fill('错误的旧密码')
    await page.getByTestId('pw-new').fill('new-password-2026')
    await page.getByTestId('pw-confirm').fill('another-2026')
    await page.getByTestId('pw-submit').click()
    await expect(page.getByTestId('pw-error')).toHaveText('两次输入的新密码不一致')
    await page.getByTestId('pw-confirm').fill('new-password-2026')
    await page.getByTestId('pw-submit').click()
    await expect(page.getByTestId('pw-error')).toHaveText('当前密码不正确。')
    await page.getByTestId('pw-old').fill(PASSWORD)
    await page.getByTestId('pw-submit').click()
    await expect(page.getByTestId('pw-dialog')).toHaveCount(0)
    await expect(page.getByTestId('acc-msg')).toHaveText('密码已修改')
    await page.getByTestId('logout').click()
    await expect(page.getByTestId('login-form')).toBeVisible()
    await page.getByTestId('username-input').fill(USER)
    await page.getByTestId('password-input').fill(PASSWORD)                         // 旧密码不能再用
    await page.getByTestId('login-submit').click()
    await expect(page.getByTestId('login-form')).toBeVisible()
    await page.getByTestId('password-input').fill('new-password-2026')
    await page.getByTestId('login-submit').click()
    await expect(page.getByTestId('chat-page')).toBeVisible()
    expect(request).toBeTruthy()
  })

  test('修改密保问题；退出登录回到登录页，再登录从新窗口开始', async ({ page }) => {
    await login(page)
    await page.getByTestId('open-account').click()
    await page.getByTestId('acc-change-secq').click()
    await expect(page.getByTestId('secq-dialog')).toContainText('修改密保问题')
    await page.getByTestId('secq-question').selectOption('你小学班主任的姓氏是什么？')
    await page.getByTestId('secq-answer').fill('王')
    await page.getByTestId('secq-submit').click()
    await expect(page.getByTestId('secq-dialog')).toHaveCount(0)
    await expect(page.getByTestId('acc-msg')).toHaveText('密保问题已更新')
    await page.getByTestId('logout').click()
    await expect(page.getByTestId('login-form')).toBeVisible()
    await page.getByTestId('username-input').fill(USER)
    await page.getByTestId('password-input').fill(PASSWORD)
    await page.getByTestId('login-submit').click()
    await expect(page.getByTestId('new-window')).toBeVisible()
    await openDrawingPage(page)
  })

  test('在线模式没有设置页：#/settings 回到新窗口', async ({ page }) => {
    await login(page)
    await page.evaluate(() => { location.hash = '#/settings' })
    await expect(page.getByTestId('new-window')).toBeVisible()
    await expect(page.getByTestId('settings-page')).toHaveCount(0)
  })
})
