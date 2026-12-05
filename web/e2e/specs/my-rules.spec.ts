// 阶段 7 任务 ③（我的规则前端）：左栏入口与管理页（S8Rules）、项目编辑面板（S8ProjectEdit）、结果页分组与重判（S8Result）、评论回复卡片（S8Comment），
// 以及无我的规则时问题清单、批注浮窗、评论与改前一致。
// 截图：设 MY_RULES_SCREEN_DIR=<目录> 运行即可导出四块画板对应的真实页面截图。
import fs from 'node:fs'
import path from 'node:path'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, fastPoll, login, mockConfig, reset, seedDrawing, toIssues } from '../helpers'

const SHOT_DIR = process.env.MY_RULES_SCREEN_DIR || ''
async function maybeShot(page: Page, name: string) {
  if (!SHOT_DIR) return
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), animations: 'disabled' })
}

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })

const SAMPLE_RULES = [
  {
    rule_id: 'r-tread',
    name: '楼梯踏步宽度',
    object: 'stair',
    filter: {},
    metric: 'tread_mm',
    op: '≥',
    value: 300,
    unit: 'mm',
    when: {},
    uncovered: [],
    level: '问题',
    source: { type: '自定义要求', text: '楼梯踏步宽度不得小于300mm' },
    status: '待验收',
    global: false,
  },
  {
    rule_id: 'r-tread-prov',
    name: '公共楼梯踏步宽度（省标）',
    object: 'stair',
    filter: {},
    metric: 'tread_mm',
    op: '≥',
    value: 280,
    unit: 'mm',
    when: {},
    uncovered: [],
    level: '问题',
    source: { type: '条文', standard_code: 'DB00/T 0000', clause_id: '5.1.3', tier: 'personal', text: '公共楼梯踏步宽度不应小于0.28m。' },
    status: '已验收',
    global: false,
  },
  {
    rule_id: 'r-short',
    name: '卧室短边净宽',
    object: 'room',
    filter: { categories: ['卧室'] },
    metric: 'short_side_m',
    op: '≥',
    value: 1.8,
    unit: 'm',
    when: {},
    uncovered: [],
    level: '问题',
    source: { type: '条文', standard_code: 'GB 55038', clause_id: '4.1.1', tier: 'official', text: '卧室短边净宽不应小于1.80m。' },
    status: '已验收',
    global: true,
  },
  {
    rule_id: 'r-double-bed',
    name: '双人卧室使用面积',
    object: 'room',
    filter: { categories: ['卧室'] },
    metric: 'area_m2',
    op: '≥',
    value: 9,
    unit: 'm²',
    when: {},
    uncovered: ['双人卧室'],
    level: '问题',
    source: { type: '条文', standard_code: 'GB 50096', clause_id: '5.2.1', tier: 'official', text: '1 双人卧室不应小于9m²；2 单人卧室不应小于5m²。' },
    status: '已验收',
    global: false,
  },
]

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test('左栏入口在在线与本地模式均显示并进入我的规则页', async ({ page, request }) => {
  await post(request, '/__mock/my-rules', { rules: SAMPLE_RULES })
  await login(page)

  // 在线模式：在"我的规范库"下面显示"我的规则"
  const libBtn = page.getByTestId('open-library')
  const rulesBtn = page.getByTestId('open-rules')
  await expect(libBtn).toBeVisible()
  await expect(rulesBtn).toBeVisible()
  const lb = (await libBtn.boundingBox())!
  const rb = (await rulesBtn.boundingBox())!
  expect(rb.y).toBeGreaterThan(lb.y)

  await rulesBtn.click()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()
  await expect(page.getByTestId('mr-count')).toHaveText('4 条')
  await expect(page.locator('.sb-brand')).toHaveCSS('font-size', '22px')
  await expect(page.locator('.sb-brand .brand-en')).toHaveCSS('font-size', '18.7px')
  await expect(page.getByTestId('collapse-sidebar')).toBeVisible()
  const brand = (await page.locator('.sb-brand').boundingBox())!
  const collapse = (await page.getByTestId('collapse-sidebar').boundingBox())!
  expect(brand.x + brand.width).toBeLessThanOrEqual(collapse.x)
  if (SHOT_DIR) await page.locator('.sb-head').screenshot({ path: path.join(SHOT_DIR, '左栏顶部.png') })
  await page.goto('/#/account')
  await expect(page.locator('.acc-brand')).toHaveCSS('font-size', '22px')

  // 本地模式同样显示
  await mockConfig(request, { local: true })
  await page.goto('/#/rules')
  await expect(page.getByTestId('open-rules')).toBeVisible()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()
})

test('我的规则页：列表与详情、全局开关、选图纸试跑与在图上看、确认有效、暂停恢复、删除', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '一类高层 T3 自查.dwg', status: 'done' })
  await post(request, '/__mock/my-rules', { rules: SAMPLE_RULES })
  await login(page)
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()

  // 列表与详情
  await expect(page.getByTestId('mr-list-item')).toHaveCount(4)
  const rows = page.getByTestId('mr-list-item')
  const first = rows.first()
  await expect(first.getByTestId('mr-item-status')).toHaveText('待验收')
  await expect(first.locator('.lib-doc-meta')).toContainText('楼梯梯段 · 踏步宽 ≥ 300 mm')
  await expect(first.locator('.lib-doc-meta')).toHaveCSS('font-size', '14px')
  await expect(rows.nth(1).getByTestId('mr-item-source')).toHaveText('DB00/T 0000 第 5.1.3 条')
  const firstRow = (await first.boundingBox())!
  const secondRow = (await rows.nth(1).boundingBox())!
  expect(firstRow.x).toBe(secondRow.x)
  expect(firstRow.y + firstRow.height).toBeLessThanOrEqual(secondRow.y)
  await expect(page.getByRole('button', { name: '＋ 新建规则', exact: true })).toHaveCount(1)
  await maybeShot(page, '规则列表')
  const firstLink = first.getByRole('link', { name: '楼梯踏步宽度' })
  await firstLink.click()
  await expect(page).toHaveURL(/#\/rules\/r-tread$/)
  await expect(page.getByTestId('mr-list')).toHaveCount(0)
  await page.goBack()
  await expect(page).toHaveURL(/#\/rules$/)
  await expect(rows).toHaveCount(4)
  await firstLink.click()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('楼梯踏步宽度')
  await expect(page.getByTestId('mr-detail-status')).toHaveText('待验收')
  await expect(page.getByTestId('mr-detail-req')).toContainText('300 mm')
  await expect(page.getByTestId('mr-detail-src-head')).toContainText('自定义要求')
  await expect(page.getByTestId('mr-detail-hints')).toContainText('R5')

  // 生效范围只有全局开关，不显示"已在哪些项目启用"
  await expect(page.getByTestId('mr-scope-section')).toContainText('应用到全局图纸自查')
  await expect(page.getByTestId('mr-scope-section')).not.toContainText('已在哪些项目启用')

  // 切换全局开关并刷新确认持久化
  const sw = page.getByTestId('mr-global-switch')
  await expect(sw).toHaveAttribute('aria-checked', 'false')
  await sw.click()
  await expect(sw).toHaveAttribute('aria-checked', 'true')
  await page.reload()
  await expect(page.getByTestId('mr-global-switch')).toHaveAttribute('aria-checked', 'true')

  // 选图纸试跑 → 命中计数与列表
  await page.getByTestId('mr-trial-select').selectOption(tid)
  await page.getByTestId('mr-trial-btn').click()
  await expect(page.getByTestId('mr-trial-result')).toBeVisible()
  await expect(page.getByTestId('mr-trial-stats')).toContainText('满足')
  await expect(page.getByTestId('mr-trial-stats')).toContainText('需核对')
  await expect(page.getByTestId('mr-trial-stats')).toContainText('读不出')
  await expect(page.getByTestId('mr-trial-hit').first()).toContainText('280 mm')
  await expect(page.getByTestId('mr-trial-hit').first()).toContainText('规则待验收，结论最多为需核对')

  // 截一张 S8Rules（试跑后、待验收）真实页面截图
  await maybeShot(page, '01_我的规则页_S8Rules')

  // 点击"在图上看 ›"跳转到图纸结果页
  await page.getByTestId('mr-trial-locate').first().click()
  await expect(page.getByTestId('drawing-result')).toBeVisible()

  // 返回我的规则页点"确认有效"（同修订已试跑过）
  await page.getByTestId('open-rules').click()
  await page.getByTestId('mr-list-item').first().getByRole('link', { name: '楼梯踏步宽度' }).click()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('楼梯踏步宽度')
  await page.getByTestId('mr-confirm-btn').click()
  await expect(page.getByTestId('mr-detail-status')).toHaveText('已验收')
  await expect(page.getByTestId('mr-accepted-text')).toBeVisible()

  // 暂停与恢复
  await page.getByTestId('mr-pause-btn').click()
  await expect(page.getByTestId('mr-detail-status')).toHaveText('已暂停')
  await page.getByTestId('mr-pause-btn').click()
  await expect(page.getByTestId('mr-detail-status')).toHaveText('已验收')

  // 删除（先确认再删）
  await page.getByTestId('mr-delete-btn').click()
  await expect(page.getByTestId('mr-delete-confirm')).toBeVisible()
  await page.getByTestId('mr-delete-yes').click()
  await expect(page.getByTestId('mr-list-item')).toHaveCount(3)
  await page.setViewportSize({ width: 320, height: 760 })
  await expect(page.getByTestId('open-drawer')).toBeVisible()
  const mobileMeta = page.getByTestId('mr-list-item').first().locator('.lib-doc-meta')
  await expect(mobileMeta).toHaveCSS('font-size', '14px')
  expect(await mobileMeta.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
})

test('空状态只从右上角一个新建规则按钮进入表单', async ({ page }) => {
  await login(page)
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()
  await expect(page.getByTestId('mr-empty')).toHaveText('还没有规则。点右上角「＋ 新建规则」，或在图纸窗口的评论里直接告诉助手。')
  await expect(page.getByRole('button', { name: /新建规则/ })).toHaveCount(1)
  await expect(page.getByTestId('mr-new-btn')).toBeVisible()
  await page.getByTestId('mr-new-btn').click()
  await expect(page).toHaveURL(/#\/rules\/new$/)
  await expect(page.getByTestId('mr-form')).toBeVisible()
})

test('新建规则：校验通过收录为待验收，校验不通过显示原因且不能收录', async ({ page }) => {
  await login(page)
  await page.getByTestId('open-rules').click()
  await page.getByTestId('mr-new-btn').click()
  await expect(page).toHaveURL(/#\/rules\/new$/)
  await expect(page.getByTestId('mr-form')).toBeVisible()
  await expect(page.getByTestId('mr-save-btn')).toBeDisabled()

  // 1) 校验不通过：数值在条文中不存在
  await page.getByTestId('mr-f-name').fill('公共楼梯踏步高度')
  await page.getByTestId('mr-f-object').selectOption('stair')
  await page.getByTestId('mr-f-metric').selectOption('riser_mm')
  await page.getByTestId('mr-f-op').selectOption('≤')
  await page.getByTestId('mr-f-value').fill('0.999')
  await page.getByTestId('mr-f-unit').selectOption('m')
  await page.getByTestId('mr-f-std').fill('GB 55038')
  await page.getByTestId('mr-f-clause').fill('4.2.2')
  await page.getByTestId('mr-validate-btn').click()
  await expect(page.getByTestId('mr-val-err')).toBeVisible()
  await expect(page.getByTestId('mr-val-err')).toContainText('对不上')
  await expect(page.getByTestId('mr-save-btn')).toBeDisabled()

  // 2) 校验通过（故意选错比较方向 ≥，后端按原文改正为 ≤）→ 收录为待验收
  await page.getByTestId('mr-f-op').selectOption('≥')
  await page.getByTestId('mr-f-value').fill('0.175')
  await page.getByTestId('mr-validate-btn').click()
  await expect(page.getByTestId('mr-val-ok')).toBeVisible()
  await expect(page.getByTestId('mr-val-ok')).toContainText('0.175 m')
  await expect(page.getByTestId('mr-val-reason')).toContainText('比较方向以来源文字为准改正')
  await expect(page.getByTestId('mr-val-source')).toContainText('0.175m')
  await expect(page.getByTestId('mr-save-btn')).toBeEnabled()

  await page.getByTestId('mr-save-btn').click()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('公共楼梯踏步高度')
  await expect(page.getByTestId('mr-detail-status')).toHaveText('待验收')
  await expect(page.getByTestId('mr-detail-req')).toContainText('≤ 0.175 m')
  await page.getByTestId('mr-edit-btn').click()
  await expect(page.getByRole('heading', { name: '编辑规则' })).toBeVisible()
  await expect(page.getByRole('button', { name: '取消', exact: true })).toHaveCount(1)
  await expect(page.getByTestId('mr-f-std')).toHaveValue('GB 55038')
  await page.getByTestId('mr-f-name').fill('编辑后的公共楼梯踏步高度')
  await page.getByTestId('mr-validate-btn').click()
  await expect(page.getByTestId('mr-val-ok')).toBeVisible()
  await page.getByTestId('mr-save-btn').click()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('编辑后的公共楼梯踏步高度')
})

test('关联条文适用条件提示在校验和重新打开的详情显示，仍可收录', async ({ page }) => {
  const hint = '这条条文只适用于公共楼梯，建议在适用条件里把楼梯类型选为"公共"'
  await page.route(/\/api\/my-rules(?:\/validate)?$/, async route => {
    const response = await route.fetch()
    const data = await response.json()
    if (data.ok) {
      data.warnings.push(hint)
      if (data.rule.rule_id) data.rule.warnings = [hint]
    }
    for (const rule of data.rules ?? []) rule.warnings = [hint]
    await route.fulfill({ response, json: data })
  })
  await login(page)
  await page.getByTestId('open-rules').click()
  await page.getByTestId('mr-new-btn').click()
  await page.getByTestId('mr-f-name').fill('公共楼梯踏步高度')
  await page.getByTestId('mr-f-object').selectOption('stair')
  await page.getByTestId('mr-f-metric').selectOption('riser_mm')
  await page.getByTestId('mr-f-op').selectOption('≤')
  await page.getByTestId('mr-f-value').fill('0.175')
  await page.getByTestId('mr-f-unit').selectOption('m')
  await page.getByTestId('mr-f-std').fill('GB 55038')
  await page.getByTestId('mr-f-clause').fill('4.2.2')
  await page.getByTestId('mr-validate-btn').click()
  await expect(page.getByTestId('mr-form').getByText(hint, { exact: true })).toBeVisible()
  await page.getByTestId('mr-save-btn').click()
  await expect(page.getByTestId('mr-detail-hints')).toContainText(hint)
  await page.reload()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('公共楼梯踏步高度')
  await expect(page.getByTestId('mr-detail-hints')).toContainText(hint)
})

test('试跑图纸过期 409 analysis_expired 时显示固定提示', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '过期图纸.dwg', status: 'done' })
  await post(request, '/__mock/my-rules', { rules: [SAMPLE_RULES[0]], expiredTasks: [tid] })
  await login(page)
  await page.getByTestId('open-rules').click()
  await page.getByTestId('mr-list-item').first().getByRole('link', { name: '楼梯踏步宽度' }).click()
  await page.getByTestId('mr-trial-select').selectOption(tid)
  await page.getByTestId('mr-trial-btn').click()
  await expect(page.getByTestId('mr-trial-err')).toHaveText('读图数据已过期，请重新上传后试跑')
})

test('空规则列表只保留右上角新建入口，窄屏抽屉品牌与关闭按钮不重叠', async ({ page }) => {
  await login(page)
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-count')).toHaveText('0 条')
  await expect(page.getByTestId('mr-empty')).toHaveText('还没有规则。点右上角「＋ 新建规则」，或在图纸窗口的评论里直接告诉助手。')
  await expect(page.getByRole('button', { name: '＋ 新建规则', exact: true })).toHaveCount(1)
  await maybeShot(page, '规则空状态')
  await page.setViewportSize({ width: 320, height: 760 })
  const drawerToggle = page.getByTestId('open-drawer')
  await expect(drawerToggle).toBeVisible()
  const titleBox = (await page.getByRole('heading', { name: '我的规则' }).boundingBox())!
  const newButtonBox = (await page.getByTestId('mr-new-btn').boundingBox())!
  expect(titleBox.x + titleBox.width).toBeLessThanOrEqual(newButtonBox.x)
  expect(newButtonBox.x + newButtonBox.width).toBeLessThanOrEqual(320)
  await drawerToggle.click()
  await expect(page.locator('.sb-drawer')).toHaveCSS('transform', 'none')
  const brand = page.locator('.sb-brand')
  await expect(brand).toHaveCSS('font-size', '22px')
  await expect(brand).toHaveCSS('white-space', 'nowrap')
  const brandBox = (await brand.boundingBox())!
  const buttonBox = (await page.getByTestId('drawer-close').boundingBox())!
  expect(brandBox.x).toBeGreaterThanOrEqual(0)
  expect(brandBox.x + brandBox.width).toBeLessThanOrEqual(buttonBox.x)
  expect(buttonBox.x + buttonBox.width).toBeLessThanOrEqual(320)
  await maybeShot(page, '窄屏抽屉')
  await page.getByTestId('drawer-close').click()
  await expect(brand).toHaveCount(0)
})

test('自动查找条文支持直接填入、保留手填内容、候选列表与无结果提示', async ({ page }) => {
  const sample = { standard_code: 'GB 55038', clause_id: '4.2.2', tier: 'official', snippet: '模拟候选条文原文。\n  1\t楼梯要求。' }
  const display = '模拟候选条文原文。 1 楼梯要求。'
  let results = [sample]
  let validations = 0
  page.on('request', request => { if (request.url().endsWith('/api/my-rules/validate')) validations++ })
  let release!: () => void
  const responseReady = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/my-rules/find-clause', async route => {
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataJSON()).toMatchObject({ object: 'stair', metric: 'tread_mm', library: 'official' })
    await responseReady
    await route.fulfill({ json: { candidates: results } })
  })
  await login(page)
  await page.getByTestId('open-rules').click()
  await page.getByTestId('mr-new-btn').click()
  await page.getByTestId('mr-f-metric').selectOption('tread_mm')
  await page.getByTestId('mr-f-op').selectOption('≥')
  await page.getByTestId('mr-f-value').fill('260')
  const find = page.getByRole('button', { name: '自动查找条文' })
  await expect(find).toHaveCSS('width', '40px')
  await expect(find).toHaveCSS('height', '40px')
  await maybeShot(page, '新建规则')
  try {
    await find.click()
    await expect(find).toBeDisabled()
  } finally {
    release()
  }
  const code = page.getByTestId('mr-f-std')
  const clause = page.getByTestId('mr-f-clause')
  await expect(code).toHaveValue(sample.standard_code)
  await expect(clause).toHaveValue(sample.clause_id)
  const found = page.getByText('已自动找到：', { exact: false })
  await expect(found).toBeVisible()
  expect(await found.textContent()).toBe(`已自动找到：GB 55038 第 4.2.2 条「${display}」`)
  await expect(page.getByTestId('mr-save-btn')).toBeDisabled()
  await maybeShot(page, '自动查找_单条')

  await code.fill('手填编号')
  await find.click()
  const choices = page.getByTestId('mr-find-results')
  await expect(choices).toBeVisible()
  expect(await choices.getByRole('button', { name: /GB 55038/ }).textContent()).toBe(`GB 55038 第 4.2.2 条「${display}」`)
  await expect(code).toHaveValue('手填编号')
  await choices.getByRole('button', { name: '都不是' }).click()
  await expect(choices).toHaveCount(0)
  await expect(code).toHaveValue('手填编号')

  results = [sample, { ...sample, standard_code: 'GB 50096', clause_id: '6.3.2' }]
  await find.click()
  await expect(choices.getByRole('button')).toHaveCount(3)
  await maybeShot(page, '自动查找_多条')
  await choices.getByRole('button', { name: /GB 50096 第 6.3.2 条/ }).click()
  await expect(code).toHaveValue('GB 50096')
  await expect(clause).toHaveValue('6.3.2')
  await expect(choices).toHaveCount(0)

  results = []
  await find.click()
  await expect(page.getByText('没找到合适条文，可改用「自定义要求」')).toBeVisible()
  await maybeShot(page, '自动查找_无结果')
  await page.getByTestId('mr-f-src-custom').check()
  await expect(find).toHaveCount(0)
  expect(validations).toBe(0)
})

test('对象、指标与名称都为空时不发条文查找请求', async ({ page }) => {
  await page.route('**/api/my-rules/catalog', route => route.fulfill({ json: { objects: {}, categories: [] } }))
  let calls = 0
  await page.route('**/api/my-rules/find-clause', route => {
    calls++
    return route.fulfill({ json: { candidates: [] } })
  })
  await login(page)
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-count')).toHaveText('0 条')
  await page.getByTestId('mr-new-btn').click()
  await page.getByTestId('mr-f-name').fill('')
  await page.getByTestId('mr-find-clause').click()
  await expect(page.getByText('请先填写名称、对象或指标')).toBeVisible()
  expect(calls).toBe(0)
})

test('项目编辑弹窗：所有者可见我的规则标签、同对象同指标分组与更严提示、勾选保存；成员看不到', async ({ page, request }) => {
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '滨江 3# 楼 · 一类高层住宅', description: '27 层剪力墙住宅', info: { 建筑类型: '住宅' } }],
    windows: [],
  })
  await post(request, '/__mock/stage5', {
    users: ['zhang_s'],
    projects: [{ project_id: 'pa', role: 'owner', members: [{ username: 'lin_arch' }, { username: 'zhang_s' }] }],
  })
  await post(request, '/__mock/my-rules', {
    rules: SAMPLE_RULES,
    projectRules: { pa: ['r-tread', 'r-short'] },
  })
  await login(page)

  // 右键打开项目编辑
  await page.locator('[data-testid="sb-project"][data-pid="pa"] [data-testid="sb-project-title"]').click({ button: 'right' })
  await page.getByTestId('ctx-project-edit').click()
  await expect(page.getByTestId('project-dialog')).toBeVisible()
  await expect(page.getByTestId('pf-tab-rules')).toBeVisible()
  await expect(page.getByTestId('pf-rules-count')).toHaveText('2')

  // 切到"我的规则"标签
  await page.getByTestId('pf-tab-rules').click()
  await expect(page.getByTestId('pf-rules-panel')).toBeVisible()
  // 同对象同指标分组 + "比另一条更严"提示
  const dupGroup = page.locator('[data-testid="pf-rule-group"][data-dup="1"]')
  await expect(dupGroup).toBeVisible()
  await expect(dupGroup).toContainText('同对象同指标')
  await expect(dupGroup.getByTestId('pf-rule-stricter')).toHaveText('比另一条更严')

  await maybeShot(page, '02_项目编辑_我的规则_S8ProjectEdit')

  // 勾选 r-tread-prov 并保存
  await page.getByTestId('pf-rule-check-r-tread-prov').check()
  await expect(page.getByTestId('pf-rules-count')).toHaveText('3')
  await page.getByTestId('pf-submit').click()
  await expect(page.getByTestId('project-dialog')).toHaveCount(0)

  // 校验 mock 收到 PUT /api/my-rules/projects/pa
  const log = await (await request.get(`${MOCK}/__mock/my-rules`)).json()
  expect(log.projectPuts).toHaveLength(1)
  expect(log.projectPuts[0].rule_ids.sort()).toEqual(['r-short', 'r-tread', 'r-tread-prov'])

  // 切换为共享项目成员：看不到"我的规则"标签
  await post(request, '/__mock/stage5', {
    users: ['zhang_s'],
    projects: [{ project_id: 'pa', role: 'member', members: [{ username: 'zhang_s' }, { username: 'lin_arch' }] }],
  })
  await page.reload()
  await page.locator('[data-testid="sb-project"][data-pid="pa"] [data-testid="sb-project-title"]').click({ button: 'right' })
  await page.getByTestId('ctx-project-edit').click()
  await expect(page.getByTestId('project-dialog')).toBeVisible()
  await expect(page.getByTestId('pf-member-note')).toBeVisible()
  await expect(page.getByTestId('pf-tab-rules')).toHaveCount(0)
})

test('结果页我的规则分组：官方计数不变、我的规则另起一行、待验收标签、规则链接、定位与浮窗、重新判定', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '一类高层 T3 自查.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '滨江 3# 楼', info: { 建筑类型: '住宅' } }],
    windows: [{ id: 'wd1', kind: 'drawing', title: '一类高层 T3 自查.dwg · 第 1 版', project_id: 'pa', drawing_task_id: tid }],
  })
  await post(request, '/__mock/my-rules', {
    rules: [SAMPLE_RULES[0], SAMPLE_RULES[2]], // r-tread (待验收) + r-short (已验收)
    projectRules: { pa: ['r-tread', 'r-short'] },
    taskMyRules: { [tid]: 'auto' },
  })
  // 再新增一条已勾选但尚未参与本次判定的规则，触发顶部"我的规则有变化"提示
  await post(request, '/__mock/my-rules', {
    rules: [SAMPLE_RULES[0], SAMPLE_RULES[2], SAMPLE_RULES[3]],
    projectRules: { pa: ['r-tread', 'r-short', 'r-double-bed'] },
  })

  await login(page)
  await page.locator('[data-testid="history-drawing"][data-sid="wd1"] button').click()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)

  // 顶部变化提示条
  await expect(page.getByTestId('my-rules-changed-banner')).toBeVisible()
  await expect(page.getByTestId('my-rules-changed-banner')).toContainText('我的规则有变化')

  // 顶部官方计数与另起一行的我的规则计数
  await expect(page.getByTestId('issue-counts')).toBeVisible()
  await expect(page.getByTestId('my-rules-counts')).toContainText('我的规则：问题 0 · 需核对 3')

  // 我的规则分组
  const group = page.getByTestId('list-group-my-rules')
  await expect(group).toBeVisible()
  await expect(group.getByTestId('my-rule-list-item')).toHaveCount(3)

  // 展开第一条（待验收）：有"我的规则""待验收""自定义要求"标签、规则链接、√/×/评论图标，并定位弹出浮窗
  const firstItem = group.getByTestId('my-rule-list-item').first()
  await firstItem.locator('.il-main').click()
  await expect(firstItem.getByTestId('my-rule-tags')).toContainText('我的规则')
  await expect(firstItem.getByTestId('my-rule-pending-tag')).toHaveText('待验收')
  await expect(firstItem.getByTestId('my-rule-source-tag')).toHaveText('自定义要求')
  await expect(firstItem.getByTestId('my-rule-link')).toContainText('规则：楼梯踏步宽度')
  await expect(firstItem.getByTestId('fb-resolved')).toBeVisible()
  await expect(firstItem.getByTestId('fb-disagree')).toBeVisible()
  await expect(firstItem.getByTestId('fb-comment')).toBeVisible()

  // 批注浮窗也弹出且带我的规则标签
  await expect(page.getByTestId('anno-pop')).toBeVisible()
  await expect(page.getByTestId('pop-my-rule-tags')).toContainText('我的规则')
  await expect(firstItem.getByTestId('my-rule-finding')).toContainText('规则待验收，结论最多为需核对')
  await expect(page.getByTestId('pop-code')).toHaveText('M-01')
  await expect(page.getByTestId('pop-line2')).toContainText('规则待验收，结论最多为需核对')
  await expect(page.getByTestId('anno-label-selected')).toHaveText('M-01')
  const dots = await Promise.all(['问题', '建议'].map(status =>
    page.getByTestId(`list-group-${status}`).locator('.tidy-dot').first().evaluate(dot => {
      const { width, height } = dot.getBoundingClientRect()
      return [width, height]
    }),
  ))
  expect(dots).toEqual([[8, 8], [8, 8]])
  const secondItem = group.getByTestId('my-rule-list-item').nth(1)
  await secondItem.locator('.il-main').click()
  await expect(secondItem.getByTestId('my-rule-finding')).toHaveText('踏步宽 270 mm；标注与测量值不一致，需核对')
  await firstItem.locator('.il-main').click()

  // 收起官方问题/建议组后截图，完整呈现顶部变化提示、官方计数、我的规则计数与分组及浮窗
  if (SHOT_DIR) {
    await page.getByTestId('list-group-toggle-问题').click()
    await page.getByTestId('list-group-toggle-建议').click()
    await maybeShot(page, '03_结果页_我的规则分组_S8Result')
  }

  // 点击"重新判定"：调接口、不计次数、更新为 4 条命中、提示条消失
  await page.getByTestId('my-rules-rejudge').click()
  await expect(page.getByTestId('my-rules-changed-banner')).toHaveCount(0)
  await expect(group.getByTestId('my-rule-list-item')).toHaveCount(4)
  const log = await (await request.get(`${MOCK}/__mock/my-rules`)).json()
  expect(log.rejudges).toHaveLength(1)

  // 点"规则：××"链接跳到我的规则页并选中该规则（第一条仍处于展开状态）
  await group.getByTestId('my-rule-link').first().click()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('楼梯踏步宽度')
})

test('项目首页图纸卡与结果顶栏使用同一计数', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '项目计数.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'counts', name: '计数核对' }],
    windows: [{ id: 'wd-counts', kind: 'drawing', title: '项目计数.dwg', project_id: 'counts', drawing_task_id: tid }],
  })
  await login(page)
  await page.goto('/#/project/counts')
  const statuses = ['问题', '建议', '需核对']
  const cards = ['issue', 'advice', 'check'].map(id => page.getByTestId(`ov-count-${id}`))
  await expect(cards[0]).toBeVisible()
  const projectCounts = await Promise.all(cards.map(card => card.innerText()))
  await page.getByTestId('ov-drawing').click()
  await toIssues(page)
  for (const [i, status] of statuses.entries()) {
    await expect(page.getByTestId(`issue-count-${status}`)).toHaveText(projectCounts[i])
  }
})

test('评论回复卡片：收录成功与读不出属性两种形态（chat 最外层与 comments 恢复位置）', async ({ page, request }) => {
  const hint = '这条条文只适用于公共楼梯，建议在适用条件里把楼梯类型选为"公共"'
  const notes = `官方规则 R5 也在查这一项\n${hint}`
  const tid = await seedDrawing(request, { name: '评论规则.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${tid}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.locator('[data-testid="canvas-room"][data-id="room-liv"]')).toBeVisible()

  // 1) 评论收录成功：校验 POST /api/chat/stream 最终结果最外层 my_rule 与卡片渲染
  await page.getByTestId('canvas-tool-comment').click()
  const box = (await page.locator('[data-testid="canvas-room"][data-id="room-liv"]').boundingBox())!
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
  await page.getByTestId('cm-input').fill('按 GB 55038 第 4.2.2 条，把楼梯踏步宽度记录为我的规则')
  const streamRespP = page.waitForResponse(r => r.url().endsWith('/api/chat/stream') && r.request().method() === 'POST')
  await page.getByTestId('cm-send').click()
  const streamText = (await (await streamRespP).body()).toString('utf8')
  const resultMatch = /event: result\ndata: (.+)\n/.exec(streamText)
  expect(resultMatch).toBeTruthy()
  const streamResult = JSON.parse(resultMatch![1])
  expect(Array.isArray(streamResult.my_rule)).toBe(false)
  expect(streamResult.my_rule).toMatchObject({
    result: 'saved',
    name: '楼梯踏步宽度',
    status: '待验收',
    source_label: 'GB 55038 第 4.2.2 条',
    trial: { counts: { 满足: 10, 需核对: 2, 读不出: 0, 问题: 0, 建议: 0 } },
    message: notes,
    scope_warnings: [hint],
  })

  // 同时校验非流式 POST /api/chat 最外层 my_rule
  const chatResp = await page.request.post('/api/chat', {
    data: {
      session_id: streamResult.session_id,
      drawing_task_id: tid,
      message: '楼梯踏步宽度不得小于300mm，把这个记录为我的规则',
      anchor: { view_id: null, x: 100, y: 100, kind: 'point' },
    },
  })
  expect(chatResp.ok()).toBe(true)
  const chatBody = await chatResp.json()
  expect(Array.isArray(chatBody.my_rule)).toBe(false)
  expect(chatBody.my_rule.result).toBe('saved')
  expect(chatBody.my_rule.message).toBe('官方规则 R5 也在查这一项')

  const savedCard = page.getByTestId('cm-my-rule-saved')
  await expect(savedCard).toBeVisible()
  await expect(savedCard).toContainText('已收录到「我的规则」')
  await expect(savedCard.getByTestId('cm-my-rule-name')).toHaveText('楼梯踏步宽度')
  await expect(savedCard.getByTestId('cm-my-rule-status')).toHaveText('待验收')
  await expect(savedCard.getByTestId('cm-my-rule-source')).toHaveText('GB 55038 第 4.2.2 条')
  await expect(savedCard.getByTestId('cm-my-rule-summary')).toContainText('踏步宽 ≥ 260 mm')
  await expect(savedCard.getByTestId('cm-my-rule-stats')).toContainText('满足')
  await expect(savedCard.getByTestId('cm-my-rule-stats')).toContainText('需核对')
  await expect(savedCard.getByTestId('cm-my-rule-stats')).toContainText('读不出')
  await expect(savedCard.getByTestId('cm-my-rule-go')).toHaveText('去「我的规则」验收 ›')
  await expect(savedCard.getByText(hint, { exact: true })).toBeVisible()
  await expect(savedCard).not.toContainText('官方规则 R5')
  await expect(page.getByTestId('cm-thread').locator('.answer-body')).toHaveCount(0)

  await maybeShot(page, '04_评论回复卡片_S8Comment')

  // 2) 同评论串回复读不出属性：只显示固定一句
  await page.getByTestId('cm-reply-input').fill('楼梯间窗地比不应小于 1/7，记录为我的规则')
  await page.getByTestId('cm-reply-send').click()
  const unsupported = page.getByTestId('cm-my-rule-unsupported')
  await expect(unsupported).toBeVisible()
  await expect(unsupported).toHaveText('图纸自查暂无该项数据，无法制定规则')

  // 3) 刷新页面从 GET /api/session/{sid}/comments 恢复：校验 threads[].turns[].result.my_rule 与卡片重绘
  const commentsRespP = page.waitForResponse(r => /\/api\/session\/[^/]+\/comments$/.test(r.url()) && r.request().method() === 'GET')
  await page.reload()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  const commentsBody = await (await commentsRespP).json()
  expect(commentsBody.threads).toHaveLength(1)
  expect(commentsBody.threads[0].turns).toHaveLength(2)
  expect(commentsBody.threads[0].turns[0].result.my_rule).toMatchObject({
    result: 'saved',
    name: '楼梯踏步宽度',
    status: '待验收',
    message: notes,
    scope_warnings: [hint],
  })
  expect(commentsBody.threads[0].turns[1].result.my_rule).toEqual({
    result: 'unsupported',
    message: '图纸自查暂无该项数据，无法制定规则',
  })

  await page.getByTestId('cm-pin').first().click()
  const restoredSaved = page.getByTestId('cm-my-rule-saved')
  await expect(restoredSaved).toBeVisible()
  await expect(restoredSaved.getByText(hint, { exact: true })).toBeVisible()
  await expect(restoredSaved).not.toContainText('官方规则 R5')
  await expect(page.getByTestId('cm-my-rule-unsupported')).toHaveText('图纸自查暂无该项数据，无法制定规则')

  // 点"去「我的规则」验收 ›"跳转对应规则
  await restoredSaved.getByTestId('cm-my-rule-go').click()
  await expect(page.getByTestId('my-rules-page')).toBeVisible()
  await expect(page.getByTestId('mr-detail-name')).toHaveText('楼梯踏步宽度')
})

test('没有我的规则时：问题清单、批注浮窗、评论与改前完全一致', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '无我的规则对照.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${tid}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)

  // 问题清单里不出现任何"我的规则"元素
  await expect(page.getByTestId('list-group-my-rules')).toHaveCount(0)
  await expect(page.getByTestId('my-rules-counts')).toHaveCount(0)
  await expect(page.getByTestId('my-rules-changed-banner')).toHaveCount(0)

  // 点击官方批注弹出浮窗：没有我的规则标签或链接
  await page.locator('[data-testid="list-item"][data-rule="R4"]').first().locator('.il-main').click()
  await expect(page.getByTestId('anno-pop')).toBeVisible()
  await expect(page.getByTestId('pop-my-rule-tags')).toHaveCount(0)
  await expect(page.getByTestId('pop-my-rule-link')).toHaveCount(0)
  await page.getByTestId('pop-close').click()

  // 写普通评论：不出现 my_rule 卡片
  await page.getByTestId('canvas-tool-comment').click()
  const box = (await page.locator('[data-testid="canvas-stage"]').boundingBox())!
  await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.4)
  await page.getByTestId('cm-input').fill('这里门宽是多少？')
  await page.getByTestId('cm-send').click()
  await expect(page.getByTestId('cm-assistant-msg')).toBeVisible()
  await expect(page.getByTestId('cm-my-rule-saved')).toHaveCount(0)
  await expect(page.getByTestId('cm-my-rule-unsupported')).toHaveCount(0)
})
