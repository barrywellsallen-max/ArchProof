// 左栏切换窗口的对话缓存、新建窗口即时可用、竞态保护、延迟读取提示与图纸切回优化
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, askAndWait, fastPoll, login, logout, mockConfig, newChat, openHistory, reset, seedDrawing } from '../helpers'

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })
const winItem = (page: Page, sid: string) => page.locator(`[data-sid="${sid}"]`)

test('当前对话切去图纸并超时后释放工作区消息，浏览器返回也按冷窗口重新加载', async ({ page, request }) => {
  await page.addInitScript(() => { (window as unknown as { __JZ_KEEP_ALIVE_MS: number }).__JZ_KEEP_ALIVE_MS = 1200 })
  const task = await seedDrawing(request, { name: 'cache-return.dwg', status: 'done' })
  await seedTwoLongSessions(request)
  await login(page)
  await openHistory(page, winItem(page, 'cache-a'))
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await page.waitForTimeout(2400)
  await page.route('**/api/session/cache-a/turns', async r => { await new Promise(resolve => setTimeout(resolve, 650)); await r.continue() })
  await page.goto('/#/')
  await expect(page.getByTestId('window-loading')).toBeVisible()
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
})


test('保持运行时出现新版图纸，切回静默读取新图纸而非继续显示旧任务', async ({ page, request }) => {
  const old = await seedDrawing(request, { name: '旧版图纸.dwg', status: 'done' })
  const next = await seedDrawing(request, { name: '新版图纸.dwg', status: 'done' })
  await seedTwoLongSessions(request)
  await login(page)
  await page.goto(`/#/drawing/${old}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await openHistory(page, winItem(page, 'cache-a'))
  await page.route(`**/api/drawing/check/${old}`, async r => {
    const res = await r.fetch()
    await r.fulfill({ response: res, json: { ...await res.json(), latest_revision_task_id: next } })
  })
  await page.goto(`/#/drawing/${old}`)
  await expect(page.getByTestId('drawing-result')).toContainText('新版图纸')
  await expect(page.getByTestId('drawing-split')).not.toHaveAttribute('inert', '')
  await page.unrouteAll({ behavior: 'wait' })
})


test('切回有打开浮窗的图纸发现新版时保留现场，点击提示才更新', async ({ page, request }) => {
  const task = await seedDrawing(request, { name: 'cache.dwg', status: 'done' })
  await seedTwoLongSessions(request)
  await login(page)
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await page.getByTestId('map-mode-plan').click()
  await page.getByTestId('canvas-tool-comment').click()
  const box = await page.getByTestId('canvas-room').first().boundingBox()
  await page.mouse.click(box!.x + box!.width / 2, box!.y + box!.height / 2)
  await expect(page.getByTestId('cm-card')).toBeVisible()
  await page.getByTestId('cm-input').fill('尚未提交的输入')
  await openHistory(page, winItem(page, 'cache-a'))
  const r = await page.request.post(`${MOCK}/api/drawing/check/${task}/recheck`, { data: { building: { building_height_m: 80 }, base_version: 0 } })
  expect(r.ok(), await r.text()).toBe(true)
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('drawing-split')).not.toHaveAttribute('inert', '')
  await expect(page.getByRole('button', { name: '已有新版本，点此更新' })).toBeVisible()
  await page.getByRole('button', { name: '已有新版本，点此更新' }).click()
  await page.getByTestId('revision-1').click()
  await expect(page.getByTestId('version-1')).toHaveAttribute('aria-checked', 'true')
})


test('评论 processing 在隐藏窗口继续轮询，完成后切回直接看到新版本', async ({ page, request }) => {
  await page.addInitScript(() => { (window as unknown as { __JZ_KEEP_ALIVE_MS: number }).__JZ_KEEP_ALIVE_MS = 1200 })
  await seedTwoLongSessions(request)
  const task = await seedDrawing(request, { name: '口径 自主修改.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
  let completed = false
  let completedReads = 0
  await page.route('**/api/session/*/comments', async r => {
    const res = await r.fetch()
    const data = await res.json()
    if (!completed) {
      for (const thread of data.threads) for (const turn of thread.turns) {
        if (turn.result?.applied_change) { turn.result.applied_change.status = 'processing'; delete turn.result.drawing }
      }
    } else completedReads++
    await r.fulfill({ response: res, json: data })
  })
  await page.route('**/api/chat/stream', async r => {
    const res = await r.fetch()
    const text = (await res.text()).split('\n').map(line => {
      if (!line.startsWith('data:')) return line
      const data = JSON.parse(line.slice(5))
      if (data.applied_change) { data.applied_change.status = 'processing'; delete data.drawing }
      return 'data: ' + JSON.stringify(data)
    }).join('\n')
    await r.fulfill({ response: res, body: text })
  })
  await page.getByTestId('map-mode-plan').click()
  await page.getByTestId('canvas-tool-comment').click()
  const room = await page.locator('[data-testid="canvas-room"][data-id="room-unk"]').boundingBox()
  await page.mouse.click(room!.x + room!.width / 2, room!.y + room!.height / 2)
  await page.getByTestId('cm-input').fill('这种小房间都是管井')
  await page.getByTestId('cm-send').click()
  await expect(page.getByTestId('cm-assistant-msg')).toBeVisible()
  let backgroundReads = 0
  page.on('request', r => { if (/\/comments$/.test(new URL(r.url()).pathname)) backgroundReads++ })
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('cm-card')).toHaveCount(0)
  await expect.poll(() => backgroundReads).toBeGreaterThan(0)
  completed = true
  await expect.poll(() => completedReads).toBeGreaterThan(0)
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('drawing-split')).not.toHaveAttribute('inert', '')
  await expect(page.getByTestId('cm-applied-change')).toBeVisible()
  await expect(page.getByTestId('cm-change-undo')).toBeVisible()
})


test('生成中的规范窗口切走不中断，多个窗口各自生成；切回继续进度且停止仍可用', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)
  await openHistory(page, winItem(page, 'cache-a'))
  await mockConfig(request, { hold: true })
  await page.getByTestId('input').fill('消防电梯前室')
  await page.getByTestId('send').click()
  await expect(page.getByTestId('progress')).toBeVisible()
  const failed: string[] = []
  page.on('requestfailed', r => { if (r.url().includes('/chat/stream')) failed.push(r.url()) })
  await openHistory(page, winItem(page, 'cache-b'))
  await page.getByTestId('input').fill('楼梯间')
  await page.getByTestId('send').click()
  await expect(page.getByTestId('progress')).toBeVisible()
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('progress')).toBeVisible()
  expect(failed).toEqual([])
  await page.getByTestId('stop').click()
  await expect(page.getByTestId('note-info')).toContainText('已停止生成')
  await openHistory(page, winItem(page, 'cache-b'))
  await expect(page.getByTestId('progress')).toBeVisible()
  await request.post(`${MOCK}/__mock/release`)
  await expect(page.getByTestId('progress')).toHaveCount(0)
  await expect(page.getByTestId('assistant-msg')).toHaveCount(9)
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
})

test('未打开的图纸与对话在期限后释放，重开延迟显示统一加载提示且不拦点击', async ({ page, request }) => {
  await page.addInitScript(() => { (window as unknown as { __JZ_KEEP_ALIVE_MS: number }).__JZ_KEEP_ALIVE_MS = 1200 })
  const task = await seedDrawing(request, { name: '释放测试.dwg', status: 'done' })
  await seedTwoLongSessions(request)
  await login(page)
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('drawing-result')).toHaveCount(0)
  await openHistory(page, winItem(page, 'cache-b'))
  await page.waitForTimeout(2400)
  let release!: () => void
  const gate = new Promise<void>(r => { release = r })
  await page.route(`**/api/drawing/check/${task}`, async r => { await gate; await r.continue() })
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('window-loading')).toHaveText('窗口加载中')
  await expect(page.getByTestId('window-loading')).toHaveCSS('pointer-events', 'none')
  release()
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await page.unrouteAll({ behavior: 'wait' })
  await page.route('**/api/session/cache-a/turns', async r => { await new Promise(resolve => setTimeout(resolve, 650)); await r.continue() })
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('window-loading')).toBeVisible()
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
})

test('有进行中的回答不按空闲期限释放，隐藏图纸实例仍连接文档且切回不锁页', async ({ page, request }) => {
  await page.addInitScript(() => { (window as unknown as { __JZ_KEEP_ALIVE_MS: number }).__JZ_KEEP_ALIVE_MS = 1200 })
  await seedTwoLongSessions(request)
  const task = await seedDrawing(request, { name: '保留运行.dwg', status: 'done' })
  await login(page)
  await openHistory(page, winItem(page, 'cache-a'))
  await mockConfig(request, { hold: true })
  await page.getByTestId('input').fill('消防电梯前室')
  await page.getByTestId('send').click()
  await expect(page.getByTestId('progress')).toBeVisible()
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await page.evaluate(() => { (window as unknown as { retainedNode: Element | null }).retainedNode = document.querySelector('[data-testid="canvas-stage"]') })
  await openHistory(page, winItem(page, 'cache-b'))
  await expect(page.getByTestId('canvas-stage')).toHaveCount(0)
  expect(await page.evaluate(() => (window as unknown as { retainedNode: Element }).retainedNode.isConnected)).toBe(true)
  await page.waitForTimeout(2400)
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('progress')).toBeVisible()
  await request.post(`${MOCK}/__mock/release`)
  await expect(page.getByTestId('assistant-msg')).toHaveCount(9)
  expect((await (await request.get(`${MOCK}/__mock/state`)).json()).cancels).toEqual([])
})


function makeTurn(turnId: number, idx: number, question: string, answerText: string) {
  return {
    turn_id: turnId,
    turn_index: idx,
    created_at: 1765000000 + idx * 60,
    user_message: question,
    answer: `【简要回答】\n\n${answerText}`,
    answer_mode: 'CHAT',
    result: {
      session_id: '',
      turn_id: turnId,
      turn_index: idx,
      original_question: question,
      rewritten_question: question,
      answer: `【简要回答】\n\n${answerText}`,
      answer_mode: 'CHAT',
      route: 'CHAT',
      lead: '',
      structured: { kind: 'chat', text: answerText },
      citations: [],
      deprecation_notices: [],
      outline: [],
      folded_groups: [],
      folded_items: [],
      clause: null,
      search: null,
      project_info: {},
      project_updates: [],
      degraded: [],
    },
    legacy: false,
    feedback: null,
  }
}

async function seedTwoLongSessions(request: APIRequestContext) {
  const mkLong = (prefix: string, baseId: number) =>
    Array.from({ length: 8 }, (_, i) =>
      makeTurn(
        baseId + i,
        i,
        `${prefix} 第 ${i + 1} 轮问题`,
        `${prefix} 第 ${i + 1} 轮回答。` + '这是一段用于撑开对话区滚动高度的规范说明文字。'.repeat(12),
      ),
    )
  await post(request, '/__mock/seed', {
    sessions: [
      { id: 'cache-a', turns: mkLong('窗口A', 1001) },
      { id: 'cache-b', turns: mkLong('窗口B', 2001) },
    ],
  })
}

async function watchLoading(page: Page) {
  await page.evaluate(() => {
    const w = window as unknown as { __sawLoading?: boolean; __loadObs?: MutationObserver }
    w.__sawLoading = !!document.querySelector('[data-testid="window-loading"]')
    w.__loadObs?.disconnect()
    w.__loadObs = new MutationObserver(() => {
      if (document.querySelector('[data-testid="window-loading"]')) w.__sawLoading = true
    })
    w.__loadObs.observe(document.body, { childList: true, subtree: true })
  })
}

async function didSeeLoading(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const w = window as unknown as { __sawLoading?: boolean; __loadObs?: MutationObserver }
    w.__loadObs?.disconnect()
    return !!w.__sawLoading
  })
}

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test('缓存命中立即渲染不显示读取提示，恢复滚动位置且后台未变化时不跳动', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口A 第 1 轮问题')

  // 将 A 滚动到中间位置
  const targetTop = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="messages"]') as HTMLElement
    el.scrollTop = 260
    return el.scrollTop
  })
  expect(targetTop).toBeGreaterThan(100)

  // 切到 B
  await openHistory(page, winItem(page, 'cache-b'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口B 第 1 轮问题')

  // 延迟 A 的后台校验 900ms，验证切回 A 立即可见且无读取提示
  let releaseReval!: () => void
  const revalGate = new Promise<void>(r => { releaseReval = r })
  let revalHits = 0
  await page.route('**/api/session/cache-a/turns', async route => {
    revalHits++
    await revalGate
    await route.continue()
  })

  await watchLoading(page)
  const t0 = Date.now()
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口A 第 1 轮问题')
  expect(Date.now() - t0).toBeLessThan(600)
  await expect(page.getByTestId('window-loading')).toHaveCount(0)

  const restoredTop = await page.evaluate(() => (document.querySelector('[data-testid="messages"]') as HTMLElement).scrollTop)
  expect(Math.abs(restoredTop - targetTop)).toBeLessThanOrEqual(5)

  // 放行后台校验（内容未变化），确认不出现读取提示且不跳动滚动位置
  releaseReval()
  await expect.poll(() => revalHits).toBe(1)
  await page.waitForTimeout(150)
  const afterTop = await page.evaluate(() => (document.querySelector('[data-testid="messages"]') as HTMLElement).scrollTop)
  expect(Math.abs(afterTop - targetTop)).toBeLessThanOrEqual(5)
  expect(await didSeeLoading(page)).toBe(false)
  await page.unrouteAll({ behavior: 'wait' })
})

test('后台校验返回变化时静默更新对话内容', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
  await openHistory(page, winItem(page, 'cache-b'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口B 第 1 轮问题')

  let release!: () => void
  const gate = new Promise<void>(r => { release = r })
  await page.route('**/api/session/cache-a/turns', async route => {
    await gate
    const resp = await route.fetch()
    const body = await resp.json()
    body.turns.push(makeTurn(1999, 8, '窗口A 后台新增问题', '后台校验拉取到的新增回复'))
    await route.fulfill({ json: body })
  })

  await watchLoading(page)
  await openHistory(page, winItem(page, 'cache-a'))
  // 先立即展示缓存里的 8 轮
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
  await expect(page.getByTestId('window-loading')).toHaveCount(0)

  // 放行后台校验：静默更新为 9 轮
  release()
  await expect(page.getByTestId('user-msg')).toHaveCount(9)
  await expect(page.getByTestId('user-msg').last()).toHaveText('窗口A 后台新增问题')
  expect(await didSeeLoading(page)).toBe(false)
  await page.unrouteAll({ behavior: 'wait' })
})

test('发送消息后直接更新缓存，切走再切回无需等待即可显示最新一轮', async ({ page }) => {
  await login(page)
  await askAndWait(page, '电梯有什么要求')
  const firstSid = await page.getByTestId('history-item').first().getAttribute('data-sid')
  expect(firstSid).toBeTruthy()

  await newChat(page)
  await askAndWait(page, '我在做一个18层住宅')

  // 切回第一个窗口并追问一轮
  await openHistory(page, winItem(page, firstSid!))
  await expect(page.getByTestId('user-msg')).toHaveCount(1)
  await askAndWait(page, '楼梯呢')
  await expect(page.getByTestId('user-msg')).toHaveCount(2)

  // 切去第二个窗口，再延迟第一个窗口的 /turns 校验 1500ms 后切回
  const otherItem = page.getByTestId('history-item').filter({ hasText: '我在做一个18层住宅' })
  await openHistory(page, otherItem)
  await expect(page.getByTestId('user-msg')).toHaveText('我在做一个18层住宅')

  let release!: () => void
  const gate = new Promise<void>(r => { release = r })
  await page.route(`**/api/session/${firstSid}/turns`, async route => {
    await gate
    await route.continue()
  })

  await watchLoading(page)
  await openHistory(page, winItem(page, firstSid!))
  // 后台请求尚未放行，缓存中已包含最新追问“楼梯呢”
  await expect(page.getByTestId('user-msg')).toHaveCount(2)
  await expect(page.getByTestId('user-msg').last()).toHaveText('楼梯呢')
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  release()
  await page.waitForTimeout(100)
  expect(await didSeeLoading(page)).toBe(false)
  await page.unrouteAll({ behavior: 'wait' })
})

test('共享项目窗口切回先显示缓存且必定后台重新请求', async ({ page, request }) => {
  await post(request, '/__mock/project', {
    projects: [{ id: 'ps', name: '共享测试项目', info: { 建筑类型: '住宅' } }],
    windows: [
      { id: 'sq1', kind: 'qa', title: '共享项目窗口一', project_id: 'ps', turns: [makeTurn(3001, 0, '共享项目窗口一', '原始回答一')] },
      { id: 'sq2', kind: 'qa', title: '共享项目窗口二', project_id: 'ps', turns: [makeTurn(3002, 0, '共享项目窗口二', '原始回答二')] },
    ],
  })
  await post(request, '/__mock/stage5', {
    users: ['zhang_s'],
    projects: [{ project_id: 'ps', role: 'owner', members: [{ username: 'lin_arch' }, { username: 'zhang_s' }] }],
  })
  await login(page)

  await expect(page.getByTestId('sb-shared')).toBeVisible()
  await openHistory(page, winItem(page, 'sq1'))
  await expect(page.getByTestId('user-msg')).toHaveText('共享项目窗口一')
  await openHistory(page, winItem(page, 'sq2'))
  await expect(page.getByTestId('user-msg')).toHaveText('共享项目窗口二')

  let revalCount = 0
  let release!: () => void
  const gate = new Promise<void>(r => { release = r })
  await page.route('**/api/session/sq1/turns', async route => {
    revalCount++
    await gate
    const resp = await route.fetch()
    const body = await resp.json()
    body.turns.push(makeTurn(3009, 1, '队友补充提问', '队友补充后的新回复'))
    await route.fulfill({ json: body })
  })

  await watchLoading(page)
  await openHistory(page, winItem(page, 'sq1'))
  await expect(page.getByTestId('user-msg')).toHaveText('共享项目窗口一')
  await expect.poll(() => revalCount).toBe(1)
  release()
  await expect(page.getByTestId('user-msg')).toHaveCount(2)
  await expect(page.getByTestId('user-msg').last()).toHaveText('队友补充提问')
  expect(await didSeeLoading(page)).toBe(false)
  await page.unrouteAll({ behavior: 'wait' })
})

test('退出登录后清空对话缓存，重新登录后不会显示旧缓存', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  // 先打开 A 写入缓存
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口A 第 1 轮问题')

  // 退出登录并重新登录
  await logout(page)
  await expect(page.getByTestId('login-submit')).toBeVisible()
  await login(page)

  // 拦截 A 的 /turns 挂起超过 350ms：若缓存已清空，点击 A 后不能立刻出现旧消息且会显示延迟读取提示
  let release!: () => void
  const gate = new Promise<void>(r => { release = r })
  await page.route('**/api/session/cache-a/turns', async route => {
    await gate
    await route.continue()
  })

  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg')).toHaveCount(0)
  await expect(page.getByTestId('window-loading')).toBeVisible()

  release()
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  await page.unrouteAll({ behavior: 'wait' })
})

test('竞态（A→B）：A 的 turns 延迟 2 秒，点 A 后立刻点 B，最终显示 B 且 A 晚到只写缓存不覆盖界面', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  let aFinished = false
  await page.route('**/api/session/cache-a/turns', async route => {
    await new Promise(r => setTimeout(r, 2000))
    const resp = await route.fetch()
    await route.fulfill({ response: resp })
    aFinished = true
  })

  await openHistory(page, winItem(page, 'cache-a'))
  await openHistory(page, winItem(page, 'cache-b'))

  // B 快速显示
  await expect(page.getByTestId('user-msg')).toHaveCount(8)
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口B 第 1 轮问题')

  // 等待 A 的 2 秒延迟请求真正返回
  await expect.poll(() => aFinished, { timeout: 6000 }).toBe(true)
  await page.waitForTimeout(200)

  // 界面仍然稳定停在 B，未被晚到的 A 覆盖
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口B 第 1 轮问题')
  await expect(winItem(page, 'cache-b')).toHaveAttribute('aria-current', 'true')

  // 此时再点 A：因为晚到的结果已写入缓存，挂起后续校验也能立即渲染 A
  await page.unroute('**/api/session/cache-a/turns')
  let releaseSecondA!: () => void
  const gateA = new Promise<void>(r => { releaseSecondA = r })
  await page.route('**/api/session/cache-a/turns', async route => {
    await gateA
    await route.continue()
  })
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口A 第 1 轮问题')
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  releaseSecondA()
  await page.unrouteAll({ behavior: 'wait' })
})

test('竞态（A→新建窗口）：A 的 turns 延迟 2 秒，点 A 后立刻点新建窗口，直接显示空白新窗口无读取提示且不被覆盖', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  await page.route('**/api/session/cache-a/turns', async route => {
    await new Promise(r => setTimeout(r, 2000))
    try {
      await route.continue()
    } catch { /* 请求已被新建窗口中止 */ }
  })

  await openHistory(page, winItem(page, 'cache-a'))
  await watchLoading(page)
  await page.getByTestId('new-chat').click()

  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  await expect(page.getByTestId('user-msg')).toHaveCount(0)

  // 等超过 2 秒，确认空白新窗口不被 A 覆盖、不出现读取提示
  await page.waitForTimeout(2300)
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  await expect(page.getByTestId('user-msg')).toHaveCount(0)
  expect(await didSeeLoading(page)).toBe(false)
  await page.unrouteAll({ behavior: 'wait' })
})

test('无缓存读取提示延迟约 300ms：快请求不闪烁，慢请求超过 300ms 才出现', async ({ page, request }) => {
  await seedTwoLongSessions(request)
  await login(page)

  // 快速请求（50ms）：不应闪出读取提示
  await page.route('**/api/session/cache-a/turns', async route => {
    await new Promise(r => setTimeout(r, 50))
    await route.continue()
  })
  await watchLoading(page)
  await openHistory(page, winItem(page, 'cache-a'))
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口A 第 1 轮问题')
  expect(await didSeeLoading(page)).toBe(false)

  // 慢请求（挂起 600ms）：120ms 时未出现，450ms 时已出现，返回后消失
  let releaseB!: () => void
  const gateB = new Promise<void>(r => { releaseB = r })
  await page.route('**/api/session/cache-b/turns', async route => {
    await gateB
    await route.continue()
  })
  await openHistory(page, winItem(page, 'cache-b'))
  await page.waitForTimeout(120)
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  await expect(page.getByTestId('window-loading')).toBeVisible({ timeout: 1000 })
  releaseB()
  await expect(page.getByTestId('user-msg').first()).toHaveText('窗口B 第 1 轮问题')
  await expect(page.getByTestId('window-loading')).toHaveCount(0)
  await page.unrouteAll({ behavior: 'wait' })
})

test('图纸窗口切回免前置 /session/{sid}/drawing 请求，且规范检索点赞不误清图纸缓存', async ({ page, request }) => {
  const taskId = await seedDrawing(request, { status: 'done', name: 'switch-cache.dwg' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'p-mix', name: '混合切换项目', info: {} }],
    windows: [
      { id: 'wd-mix', kind: 'drawing', title: 'switch-cache.dwg · 第 1 版', project_id: 'p-mix', drawing_task_id: taskId },
      { id: 'wq-mix', kind: 'qa', title: '混合切换规范问题', project_id: 'p-mix', turns: [makeTurn(4001, 0, '混合切换规范问题', '规范回答内容')] },
    ],
  })

  let sessionDrawingReqs = 0
  let canvasReqs = 0
  let drawingWindowReqs = 0
  page.on('request', r => {
    const p = new URL(r.url()).pathname
    if (p === '/api/session/wd-mix/drawing') sessionDrawingReqs++
    if (p.endsWith(`/${taskId}/canvas`)) canvasReqs++
    if (p === `/api/drawing/window/${taskId}`) drawingWindowReqs++
  })

  await login(page)
  // 首次点图纸窗口 C
  await openHistory(page, winItem(page, 'wd-mix'))
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await expect(page.getByTestId('drawing-split')).not.toHaveAttribute('inert', '')

  // 切去规范检索窗口并做一次点赞写操作（不应误清图纸缓存）
  await openHistory(page, winItem(page, 'wq-mix'))
  await expect(page.getByTestId('user-msg')).toHaveText('混合切换规范问题')
  await page.getByTestId('assistant-msg').last().getByTestId('fb-up').click()
  await expect(page.getByTestId('assistant-msg').last().getByTestId('fb-up')).toHaveAttribute('aria-pressed', 'true')

  const snapSessionDrawing = sessionDrawingReqs
  const snapCanvas = canvasReqs
  const snapDrawingWindow = drawingWindowReqs

  // 切回图纸窗口 C：不再先请求 /api/session/wd-mix/drawing，不再重复请求 /drawing/window，也不重读 /canvas
  await openHistory(page, winItem(page, 'wd-mix'))
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('canvas-stage')).toBeVisible()
  await expect(page.getByTestId('drawing-split')).not.toHaveAttribute('inert', '')

  expect(sessionDrawingReqs).toBe(snapSessionDrawing)
  expect(canvasReqs).toBe(snapCanvas)
  expect(drawingWindowReqs).toBe(snapDrawingWindow)
})
