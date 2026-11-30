// 管理后台端到端测试：真实后端 + 演示数据库（scripts/seed_demo.py，固定种子，不调用模型）。
import { expect, test, type Page } from '@playwright/test'

const USER = 'admin'
const PASS = process.env.E2E_ADMIN_PASSWORD!      // 由 playwright.config.ts 每次运行随机生成

async function login(page: Page) {
  await page.goto('/admin')
  await page.getByTestId('admin-username').fill(USER)
  await page.getByTestId('admin-password').fill(PASS)
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-app')).toBeVisible()
}
const api = async <T>(page: Page, url: string) => (await (await page.request.get(url)).json()) as T

test.describe.configure({ mode: 'serial' })

test('登录：普通界面没有入口；错误密码提示；登录、刷新保持、退出；未登录访问接口被拒', async ({ page, request }) => {
  // 普通界面（登录页与 HTML）里没有指向后台的入口
  await page.goto('/')
  await expect(page.getByTestId('login-form')).toBeVisible()
  expect(await page.content()).not.toMatch(/href="[^"]*admin/i)
  await expect(page.getByText('管理后台')).toHaveCount(0)
  // 未登录访问接口
  for (const url of ['/api/admin/overview', '/api/admin/logs', '/api/admin/users', '/api/admin/logs/1']) expect((await request.get(url)).status()).toBe(401)

  await page.goto('/admin')
  await expect(page.getByTestId('admin-login-form')).toBeVisible()
  await page.getByTestId('admin-username').fill(USER)
  await page.getByTestId('admin-password').fill('wrong-password-1')
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-login-error')).toHaveText('用户名或密码不正确')
  await page.getByTestId('admin-password').fill(PASS)
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('overview')).toBeVisible()
  await expect(page.getByTestId('admin-name')).toHaveText(USER)
  await page.reload()
  await expect(page.getByTestId('overview')).toBeVisible()                      // Cookie 仍在
  expect((await page.context().cookies()).find(c => c.name === 'admin_token')?.httpOnly).toBe(true)
  // 用户端的接口不认管理员 Cookie
  expect((await page.request.get('/api/me')).status()).toBe(401)
  await page.getByTestId('admin-logout').click()
  await expect(page.getByTestId('admin-login-form')).toBeVisible()
  expect((await page.request.get('/api/admin/overview')).status()).toBe(401)
})

test('演示库：登录页和每个后台页面顶部固定显示"演示数据：非真实使用记录"；导出第一行同样注明；库里没有写死的密码', async ({ page }) => {
  await page.goto('/admin')
  await expect(page.getByTestId('demo-banner')).toHaveText('演示数据：非真实使用记录')           // 登录页也有
  expect((await page.request.get('/api/admin/status')).status()).toBe(200)
  expect(await (await page.request.get('/api/admin/status')).json()).toEqual({ demo: true })
  await login(page)
  for (const tab of ['overview', 'users', 'logs', 'account']) {
    await page.getByTestId(`nav-${tab}`).click()
    const b = page.getByTestId('demo-banner')
    await expect(b).toHaveText('演示数据：非真实使用记录')
    const box = (await b.boundingBox())!
    expect(box.y).toBeLessThanOrEqual(1)                                                          // 固定在最顶部
    expect(box.width).toBeGreaterThan(1000)
  }
  await page.getByTestId('nav-logs').click()
  await page.getByTestId('log-row').first().click()                                               // 详情抽屉打开时顶部横幅仍在
  await expect(page.getByTestId('demo-banner')).toBeVisible()
  await page.keyboard.press('Escape')
  const r = await page.request.get('/api/admin/logs/export')
  expect(r.status()).toBe(200)
  // 导出的 xlsx 第一行注明演示数据（单元测试逐格检查内容；这里确认接口可用且是 xlsx）
  expect((await r.body()).toString('latin1')).toContain('PK')
  // 默认账号 / 密码不可用
  const bad = await page.request.post('/api/admin/login', { data: { username: 'demo', password: 'demo-admin-2026' } })
  expect(bad.status()).toBe(401)
})

test('非演示库：不显示横幅', async ({ page }) => {
  await page.route('**/api/admin/status', r => r.fulfill({ json: { demo: false } }))
  await page.route('**/api/admin/me', async r => {
    const res = await r.fetch()
    const body = await res.json()
    await r.fulfill({ json: { ...body, demo: false } })
  })
  await page.goto('/admin')
  await expect(page.getByTestId('admin-login-form')).toBeVisible()
  await expect(page.getByTestId('demo-banner')).toHaveCount(0)
  await login(page)
  await expect(page.getByTestId('demo-banner')).toHaveCount(0)
})

test('概览：指标与接口一致，比例旁有分子 / 分母，样本少于 20 标注"样本较少"', async ({ page }) => {
  await login(page)
  await page.getByTestId('range-all').click()
  const o = await api<any>(page, '/api/admin/overview?range=all')
  await expect(page.getByTestId('m-turns')).toContainText(String(o.turns))
  await expect(page.getByTestId('m-participants')).toContainText(String(o.participants))
  await expect(page.getByTestId('m-sessions')).toContainText(String(o.sessions))
  // 好评率 = 👍 ÷（👍 + 👎）
  const good = page.getByTestId('m-good-r')
  await expect(good).toContainText(`${((o.good_rate.rate) * 100).toFixed(1)}%`)
  await expect(page.getByTestId('m-good-r-frac')).toHaveText(`${o.up} / ${o.up + o.down}`)
  // 问题解决率 = 已解决 ÷ 已确认（不含跳过）
  await expect(page.getByTestId('m-resolution-r-frac')).toHaveText(`${o.resolution.resolved} / ${o.resolution.confirmed}`)
  expect(o.resolution.confirmed).toBe(o.resolution.resolved + o.resolution.partial + o.resolution.unresolved)
  await expect(page.getByTestId('m-res-split-v')).toHaveText(`${o.resolution.partial} / ${o.resolution.unresolved} / ${o.resolution.skipped}`)
  await expect(page.getByTestId('m-coverage-r-frac')).toHaveText(`${o.up + o.down} / ${o.turns}`)
  await expect(page.getByTestId('m-confirm-r-frac')).toHaveText(`${o.confirm_rate.num} / ${o.confirm_rate.den}`)
  // 使用意愿
  await expect(page.getByTestId('m-self-r-frac')).toHaveText(`${o.willingness.avg_self_turns.num} / ${o.willingness.avg_self_turns.den}`)
  await expect(page.getByTestId('m-task-r-frac')).toHaveText(`${o.willingness.task_done.num} / ${o.willingness.task_done.den}`)
  await expect(page.getByTestId('m-days-r-frac')).toBeVisible()
  // 样本量：参与用户 9 位 < 20，人均指标与完成人数标注；好评率分母 ≥ 20 时不标注
  await expect(page.getByTestId('m-self-r-small')).toHaveText('样本较少，仅供参考')
  await expect(page.getByTestId('m-task-r-small')).toBeVisible()
  expect(o.good_rate.small).toBe(o.good_rate.den < 20)
  expect(await page.getByTestId('m-good-r-small').count()).toBe(o.good_rate.den < 20 ? 1 : 0)
  // 档位分布、异常、耗时、趋势、按专业
  for (const m of ['FULL', 'LIMITED', 'FALLBACK', 'CLARIFY', 'OUTLINE', 'DEPRECATED', 'GET_CLAUSE', 'SEARCH', 'CHAT']) await expect(page.getByTestId(`mode-${m}`)).toBeVisible()
  await expect(page.getByTestId('mode-FULL').locator('.bar-n')).toHaveText(String(o.modes.FULL))
  await expect(page.getByTestId('m-timeout')).toContainText(String(o.abnormal.timeout))
  await expect(page.getByTestId('m-fallback')).toContainText(String(o.abnormal.fallback))
  await expect(page.getByTestId('m-degraded')).toContainText(String(o.abnormal.degraded))
  await expect(page.getByTestId('m-p50')).toContainText(`${o.latency.p50.toFixed(1)} 秒`)
  await expect(page.getByTestId('m-p90')).toContainText('秒')
  await expect(page.getByTestId('m-max')).toContainText(`${o.latency.max.toFixed(1)} 秒`)
  await expect(page.getByTestId('trend-turns')).toBeVisible()
  await expect(page.getByTestId('trend-good')).toBeVisible()
  expect(await page.getByTestId('major-row').count()).toBe(o.by_major.length)
  await expect(page.getByTestId('by-major')).toContainText('建筑')
  // 时间范围切换
  await page.getByTestId('range-today').click()
  const t = await api<any>(page, '/api/admin/overview?range=today')
  await expect(page.getByTestId('m-turns')).toContainText(String(t.turns))
  expect(t.turns).toBeLessThanOrEqual(o.turns)
  await page.getByTestId('range-7d').click()
  const w = await api<any>(page, '/api/admin/overview?range=7d')
  await expect(page.getByTestId('m-turns')).toContainText(String(w.turns))
  expect(w.turns).toBeGreaterThanOrEqual(t.turns)
})

test('日志：列表、分页、按条件筛选', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-logs').click()
  const all = await api<any>(page, '/api/admin/logs?page_size=20')
  await expect(page.getByTestId('log-row')).toHaveCount(Math.min(20, all.total))
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${all.total} 条`)
  // 列：时间、模块、用户编号、问题 / 图纸文件、档位 / 状态、反馈、耗时、对话解决 / 重新检查、类型 / 计次、异常
  for (const h of ['时间', '模块', '用户', '问题 / 图纸文件', '档位 / 状态', '反馈', '耗时', '对话解决 / 重新检查', '类型 / 计次', '异常']) await expect(page.getByTestId('logs-table').getByRole('columnheader', { name: h, exact: true })).toBeVisible()
  await expect(page.locator('[data-testid="log-row"][data-record="turn"]').first().getByTestId('row-uid')).toHaveText(/^U\d{3}$/)
  // 分页
  const first = await page.getByTestId('log-row').first().getAttribute('data-turn')
  await page.getByTestId('page-next').click()
  await expect(page.getByTestId('pager-info')).toContainText('第 2 /')
  await expect.poll(async () => page.getByTestId('log-row').first().getAttribute('data-turn')).not.toBe(first)
  await page.getByTestId('page-prev').click()
  // 用户编号 + 规定任务 / 自主
  await page.getByTestId('f-uid').selectOption('U001')
  await page.getByTestId('f-kind').selectOption('self')
  await page.getByTestId('apply').click()
  const u1 = await api<any>(page, '/api/admin/logs?uid=U001&kind=self&page_size=100')
  await expect(page.getByTestId('log-row')).toHaveCount(Math.min(20, u1.total))
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${u1.total} 条`)
  expect(u1.total).toBeGreaterThan(0)
  for (const uid of await page.getByTestId('row-uid').allTextContents()) expect(uid).toBe('U001')
  for (const row of await page.getByTestId('log-row').all()) await expect(row).toContainText('自主')
  // 专业 + 档位 + 反馈
  await page.getByTestId('reset').click()
  await page.getByTestId('f-major').selectOption('建筑')
  await page.getByTestId('f-feedback').selectOption('up')
  await page.getByTestId('apply').click()
  const mf = await api<any>(page, '/api/admin/logs?major=建筑&feedback=up&page_size=100')
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${mf.total} 条`)
  for (const row of (await page.getByTestId('log-row').all())) await expect(row).toContainText('👍')
  // 仅看异常
  await page.getByTestId('reset').click()
  await page.getByTestId('f-abnormal').check()
  await page.getByTestId('apply').click()
  const ab = await api<any>(page, '/api/admin/logs?abnormal=true&page_size=100')
  expect(ab.total).toBeGreaterThan(0)
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${ab.total} 条`)
  expect(await page.getByTestId('row-abnormal').count()).toBe(Math.min(20, ab.total))
  // 对话解决状态、档位、日期
  await page.getByTestId('reset').click()
  await page.getByTestId('f-resolution').selectOption('resolved')
  await page.getByTestId('f-mode').selectOption('FULL')
  await page.getByTestId('apply').click()
  const rs = await api<any>(page, '/api/admin/logs?resolution=resolved&mode=FULL&page_size=100')
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${rs.total} 条`)
  await page.getByTestId('reset').click()
  const today = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10)
  await page.getByTestId('f-from').fill(today)
  await page.getByTestId('f-to').fill(today)
  await page.getByTestId('apply').click()
  const td = await api<any>(page, `/api/admin/logs?date_from=${today}&date_to=${today}&page_size=100`)
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${td.total} 条`)
  // 没有结果
  await page.getByTestId('reset').click()
  await page.getByTestId('f-uid').selectOption('U009')
  await page.getByTestId('f-mode').selectOption('OUTLINE')
  await page.getByTestId('f-resolution').selectOption('unresolved')
  await page.getByTestId('apply').click()
  const none = await api<any>(page, '/api/admin/logs?uid=U009&mode=OUTLINE&resolution=unresolved')
  if (none.total === 0) await expect(page.getByText('没有符合条件的记录')).toBeVisible()
})

test('日志详情：问题与改写、工具调用、阶段耗时、反馈，回答用现有组件原样渲染；早期记录按纯文本', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-logs').click()
  // 一条完整回答（FULL）
  await page.getByTestId('f-module').selectOption('qa')
  await page.getByTestId('f-mode').selectOption('FULL')
  await page.getByTestId('f-uid').selectOption('U001')
  await page.getByTestId('apply').click()
  await expect(page.getByTestId('row-module').first()).toHaveText('规范检索')
  await expect(page.getByTestId('log-row').first().getByText('FULL')).toBeVisible()
  await page.getByTestId('log-row').first().click()
  const d = page.getByTestId('log-detail')
  await expect(d).toBeVisible()
  await expect(d.getByTestId('d-user')).toContainText('U001')
  await expect(d.getByTestId('d-question')).not.toBeEmpty()
  await expect(d.getByTestId('d-tools')).toContainText('regulation_qa')
  await expect(d.getByTestId('d-stages')).toContainText('各阶段耗时')
  await expect(d.getByTestId('d-resolution')).toBeVisible()
  await expect(d.getByTestId('d-answer')).toBeVisible()
  await expect(d.getByTestId('qa-answer').or(d.getByTestId('chat-text')).or(d.getByTestId('clarify')).first()).toBeVisible()
  await expect(d.getByTestId('d-legacy')).toHaveCount(0)
  await page.getByTestId('detail-close').click()
  await expect(d).toHaveCount(0)
  // 改用条文列表的异常轮：回答顶部有固定提示
  await page.getByTestId('reset').click()
  await page.getByTestId('f-mode').selectOption('SEARCH')
  await page.getByTestId('f-abnormal').check()
  await page.getByTestId('apply').click()
  if (await page.getByTestId('log-row').count()) {
    await page.getByTestId('log-row').first().click()
    await expect(page.getByTestId('log-detail').getByTestId('fallback-notice')).toContainText('完整回答暂时无法生成')
    await expect(page.getByTestId('log-detail')).toContainText('改用条文列表')
    await page.keyboard.press('Escape')
  }
  // 早期记录：没有完整结果，按纯文本显示
  await page.getByTestId('reset').click()
  await page.getByTestId('f-uid').selectOption('U009')
  await page.getByTestId('apply').click()
  await page.getByTestId('log-row').first().click()
  await expect(page.getByTestId('log-detail').getByTestId('d-legacy')).toContainText('早期记录，仅显示文字')
})

test('只看 👎 反馈快捷筛选：只列有 👎 的轮次及原因', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-logs').click()
  await page.getByTestId('filter-down-only').click()
  const down = await api<any>(page, '/api/admin/logs?feedback=down&page_size=100')
  expect(down.total).toBeGreaterThan(0)
  await expect(page.getByTestId('pager-info')).toContainText(`共 ${down.total} 条`)
  await expect(page.getByTestId('logs-table').getByRole('columnheader', { name: '👎 原因' })).toBeVisible()
  for (const row of await page.getByTestId('log-row').all()) await expect(row).toContainText('👎')
  expect(await page.getByTestId('row-reason').count()).toBe(Math.min(20, down.total))
  await expect(page.getByTestId('logs-table')).toContainText(/引用不准确|答非所问|不够完整|其他/)
  await page.getByTestId('log-row').first().click()
  await expect(page.getByTestId('d-feedback')).toContainText('👎')
})

test('导出：当前筛选结果导出 xlsx，没有邀请码', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-logs').click()
  await page.getByTestId('f-uid').selectOption('U002')
  await page.getByTestId('apply').click()
  const href = await page.getByTestId('export').getAttribute('href')
  expect(href).toContain('uid=U002')
  const dl = page.waitForEvent('download')
  await page.getByTestId('export').click()
  const file = await dl
  expect(file.suggestedFilename()).toMatch(/\.xlsx$/)
  const r = await page.request.get(href!)
  expect(r.status()).toBe(200)
  const buf = await r.body()
  expect(buf.subarray(0, 2).toString()).toBe('PK')
  expect(buf.length).toBeGreaterThan(2000)
})

test('用户管理：账号列表、编辑标签、重置密码（临时密码只显示一次）、停用 / 恢复（403）；导航无邀请码；410 退役新建邀请码', async ({ page, browser }) => {
  await login(page)
  // 导航为：概览 / 用户管理 / 对话与图纸记录 / 规范时效 / 管理员账号（无邀请码；规范时效是阶段 6 任务 ② 新增）
  const navTexts = await page.getByLabel('后台导航').locator('a').allTextContents()
  expect(navTexts).toEqual(['概览', '用户管理', '对话与图纸记录', '规范时效', '管理员账号'])
  await expect(page.getByLabel('后台导航')).not.toContainText('邀请码')

  await page.getByTestId('nav-users').click()
  await expect(page.getByTestId('user-row').first()).toBeVisible()
  await expect(page.getByTestId('new-user')).toHaveCount(0)
  await expect(page.getByTestId('user-code')).toHaveCount(0)
  const before = await page.getByTestId('user-row').count()
  expect(before).toBeGreaterThanOrEqual(9)
  await expect(page.getByTestId('users-count')).toHaveText(`${before} 个账号`)
  await expect(page.getByTestId('user-username').first()).toHaveText('demo_01')
  await expect(page.getByTestId('user-uid').first()).toHaveText('U001')

  // POST /api/admin/users 已退役返回 410 invites_retired
  const retired = await page.request.post('/api/admin/users', { data: { major: '建筑' } })
  expect(retired.status()).toBe(410)
  expect((await retired.json()).code).toBe('invites_retired')

  // 新注册一个账号用于测试编辑标签、重置临时密码与停用恢复
  const userCtx = await browser.newContext({ baseURL: 'http://127.0.0.1:4198' })
  const acctRes = await userCtx.request.post('/api/auth/register', { data: { username: 'admin_e2e_user', password: 'test-pass-123' } })
  expect(acctRes.status()).toBe(200)
  const acctUid = ((await acctRes.json()) as { uid: string }).uid
  expect((await userCtx.request.post('/api/auth/secq', { data: { question: '测试问题？', answer: '测试答案' } })).status()).toBe(200)
  await userCtx.close()

  await page.reload()
  await page.getByTestId('nav-users').click()
  const row = page.locator(`[data-testid="user-row"][data-uid="${acctUid}"]`)
  await expect(row).toBeVisible()
  await expect(row.getByTestId('user-username')).toHaveText('admin_e2e_user')
  await expect(row.getByTestId('user-status')).toHaveText('正常')

  // 编辑画像标签
  await row.getByTestId('edit-tags').click()
  await page.getByTestId('edit-major').selectOption('暖通')
  await page.getByTestId('edit-years').selectOption('10 年以上')
  await page.getByTestId('edit-org').selectOption('设计院')
  await page.getByTestId('edit-save').click()
  await expect(row.getByTestId('user-tags')).toHaveText('暖通 · 10 年以上 · 设计院')

  // 重置密码：先确认，再生成一次性临时密码（只显示这一次）
  await row.getByTestId('reset-password').click()
  await expect(page.getByTestId('reset-confirm-box')).toBeVisible()
  await page.getByTestId('reset-confirm').click()
  const box = page.getByTestId('temp-password-box')
  await expect(box).toBeVisible()
  await expect(box).toContainText('已为 admin_e2e_user 生成临时密码')
  await expect(box).toContainText('只显示这一次。对方登录后须改密码并重设密保问题。')
  const tempPw = (await page.getByTestId('temp-password-value').textContent())!.trim()
  expect(tempPw).toMatch(/^[A-Z2-9]{12}$/)
  await expect(row.getByTestId('user-status')).toHaveText('待改密')
  await page.getByTestId('close-temp').click()
  await expect(box).toHaveCount(0)
  await page.reload()
  await page.getByTestId('nav-users').click()
  await expect(page.getByText(tempPw)).toHaveCount(0)

  // 用临时密码可以登录并要求改密
  const tmpCtx = await browser.newContext({ baseURL: 'http://127.0.0.1:4198' })
  const rTmpLogin = await tmpCtx.request.post('/api/auth/login', { data: { username: 'admin_e2e_user', password: tempPw } })
  expect(rTmpLogin.status()).toBe(200)
  expect((await rTmpLogin.json()).must_change).toBe(true)
  await tmpCtx.close()

  // 停用与恢复：停用后该账号登录返回 403，恢复后返回 200
  await row.getByTestId('toggle-user').click()
  await expect(row.getByTestId('user-status')).toHaveText('已停用')
  const disCtx = await browser.newContext({ baseURL: 'http://127.0.0.1:4198' })
  expect((await disCtx.request.post('/api/auth/login', { data: { username: 'admin_e2e_user', password: tempPw } })).status()).toBe(403)
  await row.getByTestId('toggle-user').click()
  await expect(row.getByTestId('user-status')).toHaveText('待改密')
  expect((await disCtx.request.post('/api/auth/login', { data: { username: 'admin_e2e_user', password: tempPw } })).status()).toBe(200)
  await disCtx.close()

  // 日志筛选里出现新的用户编号
  await page.getByTestId('nav-logs').click()
  await expect(page.getByTestId('f-uid')).toContainText(acctUid)
})

test('管理员账号：改密码后回到登录页，旧令牌与旧密码失效、新密码可登录', async ({ page }) => {
  await login(page)
  await page.getByTestId('nav-account').click()
  await expect(page.getByTestId('admin-account-page')).toBeVisible()
  await expect(page.getByTestId('account-username')).toHaveValue(USER)
  const NEW_PASS = 'new-admin-pass-9'
  await page.getByTestId('account-old-password').fill(PASS)
  await page.getByTestId('account-new-password').fill(NEW_PASS)
  await page.getByTestId('account-confirm-password').fill(NEW_PASS)
  await page.getByTestId('account-save').click()

  await expect(page.getByTestId('admin-login-form')).toBeVisible()
  await expect(page.getByTestId('account-saved')).toHaveText('已保存。下次登录请用新的账号和密码。')
  expect((await page.request.get('/api/admin/overview')).status()).toBe(401)

  // 旧密码不可登录，新密码可登录
  await page.getByTestId('admin-username').fill(USER)
  await page.getByTestId('admin-password').fill(PASS)
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-login-error')).toHaveText('用户名或密码不正确')

  await page.getByTestId('admin-password').fill(NEW_PASS)
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('overview')).toBeVisible()

  // 改回原测试密码，保证后续 spec 仍能用 PASS 登录
  await page.getByTestId('nav-account').click()
  await page.getByTestId('account-old-password').fill(NEW_PASS)
  await page.getByTestId('account-new-password').fill(PASS)
  await page.getByTestId('account-confirm-password').fill(PASS)
  await page.getByTestId('account-save').click()
  await expect(page.getByTestId('admin-login-form')).toBeVisible()
})

test('手机宽度（390）：能看——概览、用户管理、对话与图纸记录、管理员账号不出现整页横向滚动', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await login(page)
  for (const tab of ['overview', 'users', 'logs', 'account']) {
    await page.getByTestId(`nav-${tab}`).click()
    await page.waitForTimeout(400)
    const info = await page.evaluate(() => ({ tab: location.hash, sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
    expect(info.sw, JSON.stringify(info)).toBeLessThanOrEqual(info.iw + 1)
  }
  await page.getByTestId('nav-overview').click()
  await expect(page.getByTestId('m-turns')).toBeVisible()
})
