// 各面板（项目记忆、核对口径、我的规则、我的规范库、项目首页与操作记录）缓存即时显示、手动刷新按钮、失败不清空、写操作更新与退出清缓存（追加）
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, fastPoll, login, logout, openLibrary, reset, seedDrawing, seedLib } from '../helpers'

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })

async function watchSelectors(page: Page, selector: string) {
  await page.evaluate((sel) => {
    const w = window as unknown as { __sawPanelLoad?: boolean; __panelObs?: MutationObserver }
    w.__sawPanelLoad = !!document.querySelector(sel)
    w.__panelObs?.disconnect()
    w.__panelObs = new MutationObserver(() => {
      if (document.querySelector(sel)) w.__sawPanelLoad = true
    })
    w.__panelObs.observe(document.body, { childList: true, subtree: true })
  }, selector)
}

async function didSeeSelector(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const w = window as unknown as { __sawPanelLoad?: boolean; __panelObs?: MutationObserver }
    w.__panelObs?.disconnect()
    return !!w.__sawPanelLoad
  })
}

async function openProjectEdit(page: Page, pid: string) {
  await page.locator(`[data-pid="${pid}"] [data-testid="sb-project-title"]`).click({ button: 'right' })
  await page.getByTestId('ctx-project-edit').click()
  await expect(page.getByTestId('project-dialog')).toBeVisible()
}

const SAMPLE_MY_RULES = [
  {
    rule_id: 'r-tread',
    name: '楼梯踏步宽度',
    object: 'stair',
    metric: 'tread_width',
    op: '≥',
    value: 260,
    unit: 'mm',
    level: '问题',
    status: '待验收',
    global: false,
    when: {},
    source: { type: '条文', standard_code: 'GB 50096-2011', clause_id: '6.3.1', text: '楼梯梯段净宽不应小于 1.10m' },
  },
  {
    rule_id: 'r-door',
    name: '户门净宽',
    object: 'door',
    metric: 'clear_width',
    op: '≥',
    value: 950,
    unit: 'mm',
    level: '建议',
    status: '已验收',
    global: false,
    when: {},
    source: { type: '自定', text: '甲方统一要求' },
  },
]

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test('项目记忆：缓存命中无读取提示、手动刷新更新、失败不清空、新增更新缓存与记忆管理刷新', async ({ page, request }) => {
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '锦江住宅一期', info: { 建筑类型: '住宅', 层数: 18 } }],
  })
  await post(request, '/__mock/memory', {
    memories: [
      { project_id: 'pa', category: '项目事实', text: '首层架空做公共活动空间', origin: 'manual' },
    ],
  })
  await login(page)

  // 首次打开项目编辑 → 项目记忆
  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-memory').click()
  await expect(page.getByTestId('mem-item')).toContainText(['首层架空做公共活动空间'])
  await page.getByTestId('mem-close').click()
  await expect(page.getByTestId('project-dialog')).toHaveCount(0)

  // 二次打开：挂起后端请求，验证立即显示缓存且无 pf-loading / mem-loading
  let releaseProj!: () => void
  const projGate = new Promise<void>(r => { releaseProj = r })
  let releaseMem!: () => void
  const memGate = new Promise<void>(r => { releaseMem = r })
  let memHits = 0
  let failMem = false
  let extraMem: string | null = null

  await page.route('**/api/projects/pa', async route => {
    if (route.request().method() === 'GET') await projGate
    await route.continue()
  })
  await page.route('**/api/projects/pa/memories', async route => {
    if (route.request().method() === 'GET') {
      memHits++
      if (memHits === 1) {
        await memGate
        await route.continue()
        return
      }
      if (failMem) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '记忆服务临时故障' }) })
        return
      }
      if (extraMem) {
        const resp = await route.fetch()
        const body = await resp.json()
        body.memories = [{ id: 'm-srv', category: '检查范围', text: extraMem, origin: 'manual', created_at: Date.now() / 1000, updated_at: Date.now() / 1000, uses: 0 }, ...body.memories]
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
        return
      }
    }
    await route.continue()
  })

  await watchSelectors(page, '[data-testid="pf-loading"], [data-testid="mem-loading"]')
  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-memory').click()
  await expect(page.getByTestId('mem-item')).toContainText(['首层架空做公共活动空间'])
  expect(await didSeeSelector(page)).toBe(false)
  releaseProj()
  releaseMem()
  await page.waitForTimeout(100)

  // 点手动刷新：强制重请求并显示服务端新增条目
  const beforeRefreshHits = memHits
  extraMem = '服务端同步新增的地下室要求'
  await page.getByTestId('pf-memory-refresh').click()
  await expect(page.getByTestId('mem-item')).toContainText(['服务端同步新增的地下室要求', '首层架空做公共活动空间'])
  expect(memHits).toBeGreaterThan(beforeRefreshHits)

  // 刷新失败：展示错误但不清空已有内容
  failMem = true
  await page.getByTestId('pf-memory-refresh').click()
  await expect(page.getByTestId('mem-error')).toContainText('记忆服务临时故障')
  await expect(page.getByTestId('mem-item')).toContainText(['服务端同步新增的地下室要求', '首层架空做公共活动空间'])

  // 写操作新增记忆后，关闭再打开立即看到新条目
  failMem = false
  extraMem = null
  await page.unroute('**/api/projects/pa')
  await page.unroute('**/api/projects/pa/memories')
  await page.getByTestId('mem-add').click()
  await page.getByTestId('mem-new-text').fill('户门净宽按950mm核对')
  await page.getByTestId('mem-new-save').click()
  await expect(page.getByTestId('mem-item')).toContainText(['户门净宽按950mm核对'])
  await page.getByTestId('mem-close').click()

  // 再次打开时挂起请求，新记忆已在缓存中立即显示
  await page.route('**/api/projects/pa/memories', async () => { /* 挂起 */ })
  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-memory').click()
  await expect(page.getByTestId('mem-item')).toContainText(['户门净宽按950mm核对'])
  await page.getByTestId('mem-close').click()
  await page.unroute('**/api/projects/pa/memories')

  // 个人中心「记忆管理」：刷新成功与刷新失败不清空表格
  await page.getByTestId('open-account').click()
  await page.getByTestId('acc-tab-memory').click()
  await expect(page.getByTestId('mm-row')).toContainText('锦江住宅一期')
  await expect(page.getByTestId('mm-count')).toHaveText('2 条')

  let failProj = true
  await page.route('**/api/projects/pa', async route => {
    if (failProj) {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '项目记忆汇总刷新失败' }) })
      return
    }
    await route.continue()
  })
  await page.getByTestId('mm-refresh').click()
  await expect(page.getByTestId('mm-error')).toContainText('项目记忆汇总刷新失败')
  await expect(page.getByTestId('mm-row')).toContainText('锦江住宅一期')

  failProj = false
  await page.getByTestId('mm-refresh').click()
  await expect(page.getByTestId('mm-error')).toHaveCount(0)
})

test('核对口径：图纸查看口径刷新与失败不清空、套用位置详情缓存与刷新', async ({ page, request }) => {
  const taskId = await seedDrawing(request, { name: '口径 标准层.dwg', status: 'done' })
  await post(request, '/__mock/project', { projects: [{ id: 'pa', name: '口径测试项目' }] })
  const ruleSeedResp = await post(request, '/__mock/rules', {
    rules: [{
      task: taskId,
      room: 'room-unk',
      category: '设备/管井',
      scope: 'project',
      text: '无名暗间按管井核对',
    }],
  })
  const ruleId = ((await ruleSeedResp.json()).ids as string[])[0]
  await login(page)

  // 图纸结果页「查看口径」标签
  await page.goto(`/#/drawing/${taskId}`)
  await expect(page.getByTestId('tab-rules')).toBeVisible()
  await page.getByTestId('tab-rules').click()
  await expect(page.getByTestId('rule-bar-rule')).toContainText('无名暗间按管井核对')

  // 刷新成功（重新请求任务和待生效建议并展示更新后的措辞）
  let rulesRefreshCount = 0
  let failRules = false
  let customText: string | null = null
  await page.route(`**/api/drawing/check/${taskId}`, async route => {
    if (route.request().method() === 'GET') {
      rulesRefreshCount++
      if (failRules) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '口径刷新暂时失败' }) })
        return
      }
      if (customText) {
        const resp = await route.fetch()
        const body = await resp.json()
        if (body.result?.check_rules?.rules?.[0]) body.result.check_rules.rules[0].text = customText
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
        return
      }
    }
    await route.continue()
  })

  customText = '无名暗间按设备管井核对（已更新）'
  await page.getByTestId('rules-tab-refresh').click()
  await expect(page.getByTestId('rule-bar-rule')).toContainText('无名暗间按设备管井核对（已更新）')
  expect(rulesRefreshCount).toBeGreaterThanOrEqual(1)

  // 刷新失败：展示错误但不清空已有口径
  failRules = true
  await page.getByTestId('rules-tab-refresh').click()
  await expect(page.getByTestId('rules-tab-error')).toContainText('口径刷新暂时失败')
  await expect(page.getByTestId('rule-bar-rule')).toContainText('无名暗间按设备管井核对（已更新）')
  await page.unroute(`**/api/drawing/check/${taskId}`)

  // 项目记忆弹窗「核对口径」套用位置详情：缓存命中不出现读取提示 + 刷新按钮 + 失败不清空
  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-memory').click()
  await page.getByTestId('mem-filter-stage4').click()
  await expect(page.getByTestId('mem-rule')).toHaveCount(1)
  await page.getByTestId('mem-rule-places-btn').click()
  await expect(page.getByTestId('mem-rule-places')).toBeVisible()
  await expect(page.getByTestId('mem-rule-places')).not.toContainText('正在读取……')
  await page.getByTestId('mem-close').click()

  // 关闭弹窗再打开，挂起 places 请求，验证缓存命中无 loading
  let failPlaces = false
  let placesHits = 0
  let releasePlaces!: () => void
  const placesGate = new Promise<void>(r => { releasePlaces = r })
  await page.route(`**/api/drawing/check-rules/${ruleId}/places`, async route => {
    placesHits++
    if (placesHits === 1) {
      await placesGate
      await route.continue()
      return
    }
    if (failPlaces) {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '套用位置刷新失败' }) })
      return
    }
    const resp = await route.fetch()
    const body = await resp.json()
    body.applied = [{ place: '标准层 · 新增套用位置', file_name: '平面图A.dwg', revision: 1, task_id: taskId }]
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
  })

  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-memory').click()
  await page.getByTestId('mem-filter-stage4').click()
  await watchSelectors(page, '[data-testid="mem-rule-places-loading"]')
  await page.getByTestId('mem-rule-places-btn').click()
  await expect(page.getByTestId('mem-rule-places')).toBeVisible()
  expect(await didSeeSelector(page)).toBe(false)
  releasePlaces()
  await page.waitForTimeout(80)

  // 点刷新套用位置：展示最新结果
  await page.getByTestId('mem-rule-places-refresh').click()
  await expect(page.getByTestId('mem-rule-places')).toContainText('标准层 · 新增套用位置')

  // 刷新套用位置失败：显示错误且不清空已有位置
  failPlaces = true
  await page.getByTestId('mem-rule-places-refresh').click()
  await expect(page.getByTestId('mem-rule-error')).toContainText('套用位置刷新失败')
  await expect(page.getByTestId('mem-rule-places')).toContainText('标准层 · 新增套用位置')
})

test('我的规则：列表与项目编辑标签缓存即时显示、手动刷新、失败不清空与写操作更新缓存', async ({ page, request }) => {
  await post(request, '/__mock/project', { projects: [{ id: 'pa', name: '规则测试项目' }] })
  await post(request, '/__mock/my-rules', { rules: SAMPLE_MY_RULES, projectRules: { pa: ['r-tread'] } })
  await login(page)

  // 首次进入我的规则页
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-list-item')).toHaveCount(2)

  // 切回新窗口再进入我的规则页：挂起接口，验证无 mr-loading
  await page.getByTestId('new-chat').click()
  let releaseList!: () => void
  const listGate = new Promise<void>(r => { releaseList = r })
  let listHits = 0
  let failList = false
  let renameFirst: string | null = null
  await page.route('**/api/my-rules', async route => {
    if (route.request().method() === 'GET') {
      listHits++
      if (listHits === 1) {
        await listGate
        await route.continue()
        return
      }
      if (failList) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '规则列表刷新失败' }) })
        return
      }
      if (renameFirst) {
        const resp = await route.fetch()
        const body = await resp.json()
        body.rules[0].name = renameFirst
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
        return
      }
    }
    await route.continue()
  })

  await watchSelectors(page, '[data-testid="mr-loading"]')
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-list-item')).toHaveCount(2)
  expect(await didSeeSelector(page)).toBe(false)
  releaseList()
  await page.waitForTimeout(80)

  // 点刷新按钮更新内容
  renameFirst = '楼梯踏步宽度（最新）'
  await page.getByTestId('mr-refresh').click()
  await expect(page.getByTestId('mr-list-item').first()).toContainText('楼梯踏步宽度（最新）')

  // 刷新失败不清空已有列表
  failList = true
  await page.getByTestId('mr-refresh').click()
  await expect(page.getByTestId('mr-refresh-error')).toContainText('规则列表刷新失败')
  await expect(page.getByTestId('mr-list-item')).toHaveCount(2)
  await page.unroute('**/api/my-rules')

  // 进入规则详情并测试暂停（写操作更新缓存）+ 详情刷新按钮
  await page.getByTestId('mr-list-item').first().click()
  await expect(page.getByTestId('mr-detail')).toBeVisible()
  await page.getByTestId('mr-pause-btn').click()
  await expect(page.getByTestId('mr-detail-status')).toHaveText('已暂停')

  // 切走再回来（挂起 GET /api/my-rules）：缓存中已是「已暂停」
  await page.getByTestId('new-chat').click()
  await page.route('**/api/my-rules', async () => { /* 挂起 */ })
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-list-item').first().getByTestId('mr-item-status')).toHaveText('已暂停')
  await page.unroute('**/api/my-rules')

  // 项目编辑弹窗「我的规则」标签：首次加载、二次缓存命中无读取提示、刷新与失败不清空
  await openProjectEdit(page, 'pa')
  await page.getByTestId('pf-tab-rules').click()
  await expect(page.getByTestId('pf-rule-row')).toHaveCount(2)
  await page.getByTestId('pf-cancel').click()

  let prHits = 0
  let failPr = false
  let releasePr!: () => void
  const prGate = new Promise<void>(r => { releasePr = r })
  await page.route('**/api/my-rules/projects/pa', async route => {
    if (route.request().method() === 'GET') {
      prHits++
      if (prHits === 1) {
        await prGate
        await route.continue()
        return
      }
      if (failPr) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '项目规则刷新失败' }) })
        return
      }
    }
    await route.continue()
  })

  await openProjectEdit(page, 'pa')
  await watchSelectors(page, '[data-testid="pf-rules-loading"]')
  await page.getByTestId('pf-tab-rules').click()
  await expect(page.getByTestId('pf-rule-row')).toHaveCount(2)
  expect(await didSeeSelector(page)).toBe(false)
  releasePr()
  await page.waitForTimeout(80)

  failPr = true
  await page.getByTestId('pf-rules-refresh').click()
  await expect(page.getByTestId('pf-rules-error')).toContainText('项目规则刷新失败')
  await expect(page.getByTestId('pf-rule-row')).toHaveCount(2)
})

test('我的规范库：我的文件与项目共享列表缓存即时显示、手动刷新、失败不清空与删除更新缓存', async ({ page, request }) => {
  await seedLib(request, [
    { name: '规范A.pdf', confirmed: true, info: { name: '住宅建筑设计规范', code: 'GB 50096-2011' } },
    { name: '规范B.pdf', confirmed: true, info: { name: '无障碍设计规范', code: 'GB 50763-2012' } },
  ])
  await post(request, '/__mock/library-share', {
    shared_to_me: [{
      project_id: 'pa',
      name: '西湖住宅项目',
      docs: [{ doc_id: 'sh1', title: '浙江省节能标准', code: 'DB 33/1015-2021', uploader: { uid: 'u2', username: 'zhangsan' }, shared_at: 1700000000 }],
    }],
  })
  await login(page)
  await openLibrary(page)
  await expect(page.getByTestId('lib-doc')).toHaveCount(2)
  await expect(page.getByTestId('lib-shared-doc')).toHaveCount(1)

  // 切走再回到我的规范库：挂起接口，验证无 lib-list-loading 且立刻显示两块列表
  await page.getByTestId('new-chat').click()
  let docsHits = 0
  let failDocs = false
  let renameDoc: string | null = null
  let releaseDocs!: () => void
  const docsGate = new Promise<void>(r => { releaseDocs = r })
  await page.route('**/api/library/docs', async route => {
    if (route.request().method() === 'GET') {
      docsHits++
      if (docsHits === 1) {
        await docsGate
        await route.continue()
        return
      }
      if (failDocs) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '文件列表刷新失败' }) })
        return
      }
      if (renameDoc) {
        const resp = await route.fetch()
        const body = await resp.json()
        body.docs[0].info.name = renameDoc
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
        return
      }
    }
    await route.continue()
  })

  let sharedHits = 0
  let failShared = false
  let renameShared: string | null = null
  let releaseShared!: () => void
  const sharedGate = new Promise<void>(r => { releaseShared = r })
  await page.route('**/api/library/shared', async route => {
    sharedHits++
    if (sharedHits === 1) {
      await sharedGate
      await route.continue()
      return
    }
    if (failShared) {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '共享列表刷新失败' }) })
      return
    }
    if (renameShared) {
      const resp = await route.fetch()
      const body = await resp.json()
      body.projects[0].docs[0].title = renameShared
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
      return
    }
    await route.continue()
  })

  await watchSelectors(page, '[data-testid="lib-list-loading"]')
  await openLibrary(page)
  await expect(page.getByTestId('lib-doc')).toHaveCount(2)
  await expect(page.getByTestId('lib-shared-doc')).toHaveCount(1)
  expect(await didSeeSelector(page)).toBe(false)
  releaseDocs()
  releaseShared()
  await page.waitForTimeout(80)

  // 点我的文件刷新按钮：更新最新名称；失败时不清空列表
  renameDoc = '住宅建筑设计规范（已刷新）'
  await page.getByTestId('lib-refresh').click()
  await expect(page.getByTestId('lib-doc-open').first()).toHaveText('住宅建筑设计规范（已刷新）')

  failDocs = true
  await page.getByTestId('lib-refresh').click()
  await expect(page.getByTestId('lib-list-error')).toContainText('文件列表刷新失败')
  await expect(page.getByTestId('lib-doc')).toHaveCount(2)

  // 点共享列表刷新按钮：更新最新名称；失败时不清空列表
  renameShared = '浙江省节能标准（已刷新）'
  await page.getByTestId('lib-shared-refresh').click()
  await expect(page.getByTestId('lib-shared-doc-open').first()).toHaveText('浙江省节能标准（已刷新）')

  failShared = true
  await page.getByTestId('lib-shared-refresh').click()
  await expect(page.getByTestId('lib-shared-error')).toContainText('共享列表刷新失败')
  await expect(page.getByTestId('lib-shared-doc')).toHaveCount(1)

  // 删除一本文件后，切走再回来（挂起 GET）缓存已更新为 1 本
  await page.unroute('**/api/library/docs')
  await page.unroute('**/api/library/shared')
  await page.getByTestId('lib-doc-delete').last().click()
  await page.getByTestId('lib-delete-ok').click()
  await expect(page.getByTestId('lib-doc')).toHaveCount(1)

  await page.getByTestId('new-chat').click()
  await page.route('**/api/library/docs', async () => { /* 挂起 */ })
  await openLibrary(page)
  await expect(page.getByTestId('lib-doc')).toHaveCount(1)
})

test('项目首页、操作记录缓存与刷新按钮，以及退出登录清空全部面板缓存', async ({ page, request }) => {
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '滨江二期项目', description: '原始说明', info: { 建筑类型: '住宅', 层数: 24 } }],
  })
  await post(request, '/__mock/memory', {
    memories: [{ project_id: 'pa', category: '项目事实', text: '底层为商业网点', origin: 'manual' }],
  })
  await post(request, '/__mock/stage5', {
    projects: [{ project_id: 'pa', role: 'owner', members: [{ username: 'lin_arch', role: 'owner' }] }],
    events: [
      { project_id: 'pa', kind: 'project_info', username: 'lin_arch', summary: '修改了项目信息：层数 = 24', created_at: Date.now() / 1000 - 120 },
    ],
  })
  await post(request, '/__mock/my-rules', { rules: SAMPLE_MY_RULES })
  await login(page)

  // 首次进项目首页与操作记录页
  await page.locator('[data-pid="pa"] [data-testid="sb-project-title"]').click()
  await expect(page.getByTestId('ph-desc')).toHaveText('原始说明')
  await expect(page.getByTestId('ov-mem-item')).toContainText(['底层为商业网点'])

  await page.getByTestId('ov-events').click()
  await expect(page.getByTestId('event-row')).toHaveCount(1)

  // 返回项目首页，再进操作记录页（挂起 events 请求），验证无 events-loading
  await page.getByTestId('events-back').click()
  await expect(page.getByTestId('project-home')).toBeVisible()

  let evHits = 0
  let failEv = false
  let addEvent: string | null = null
  let releaseEv!: () => void
  const evGate = new Promise<void>(r => { releaseEv = r })
  await page.route('**/api/projects/pa/events*', async route => {
    evHits++
    if (evHits === 1) {
      await evGate
      await route.continue()
      return
    }
    if (failEv) {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '操作记录刷新失败' }) })
      return
    }
    if (addEvent) {
      const resp = await route.fetch()
      const body = await resp.json()
      body.events = [{ id: 99, kind: 'memory_add', username: 'lin_arch', summary: addEvent, created_at: Date.now() / 1000 }, ...body.events]
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
      return
    }
    await route.continue()
  })

  await watchSelectors(page, '[data-testid="events-loading"]')
  await page.getByTestId('ov-events').click()
  await expect(page.getByTestId('event-row')).toHaveCount(1)
  expect(await didSeeSelector(page)).toBe(false)
  releaseEv()
  await page.waitForTimeout(80)

  // 点操作记录刷新：出现新记录；失败时不清空
  addEvent = '添加了项目记忆：消防车道宽度 4m'
  await page.getByTestId('events-refresh').click()
  await expect(page.getByTestId('event-row')).toHaveCount(2)
  await expect(page.getByTestId('event-row').first()).toContainText('消防车道宽度 4m')

  failEv = true
  await page.getByTestId('events-refresh').click()
  await expect(page.getByTestId('events-error')).toContainText('操作记录刷新失败')
  await expect(page.getByTestId('event-row')).toHaveCount(2)
  await page.unroute('**/api/projects/pa/events*')

  // 回到项目首页：测试 project-refresh 与 ov-mem-refresh 的成功更新与失败不清空
  await page.getByTestId('events-back').click()
  await expect(page.getByTestId('project-home')).toBeVisible()

  let failProj = false
  let newDesc: string | null = null
  await page.route('**/api/projects/pa', async route => {
    if (route.request().method() === 'GET') {
      if (failProj) {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: '项目首页刷新失败' }) })
        return
      }
      if (newDesc) {
        const resp = await route.fetch()
        const body = await resp.json()
        body.description = newDesc
        body.memories = [{ id: 'm-new', category: '项目事实', text: '刷新后的项目记忆', origin: 'manual', created_at: Date.now() / 1000, updated_at: Date.now() / 1000, uses: 0 }, ...(body.memories || [])]
        body.memories_total = body.memories.length
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
        return
      }
    }
    await route.continue()
  })

  newDesc = '刷新后的项目说明'
  await page.getByTestId('project-refresh').click()
  await expect(page.getByTestId('ph-desc')).toHaveText('刷新后的项目说明')
  await expect(page.getByTestId('ov-mem-item')).toContainText(['刷新后的项目记忆'])

  failProj = true
  await page.getByTestId('project-refresh').click()
  await expect(page.getByTestId('ph-error')).toContainText('项目首页刷新失败')
  await expect(page.getByTestId('ph-desc')).toHaveText('刷新后的项目说明')

  await page.getByTestId('ov-mem-refresh').click()
  await expect(page.getByTestId('ov-mem-error')).toContainText('项目首页刷新失败')
  await expect(page.getByTestId('ov-mem-item')).toContainText(['刷新后的项目记忆'])
  await page.unroute('**/api/projects/pa')

  // 先预热我的规则缓存，然后退出登录并重新登录，验证面板缓存已被清空
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-list-item')).toHaveCount(2)

  await logout(page)
  await login(page)

  let releaseAfterLogout!: () => void
  const afterLogoutGate = new Promise<void>(r => { releaseAfterLogout = r })
  await page.route('**/api/my-rules', async route => {
    await afterLogoutGate
    await route.continue()
  })
  await page.getByTestId('open-rules').click()
  await expect(page.getByTestId('mr-loading')).toBeVisible()
  releaseAfterLogout()
  await expect(page.getByTestId('mr-list-item')).toHaveCount(2)
})
