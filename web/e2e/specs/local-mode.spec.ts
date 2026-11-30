import { test, expect } from '@playwright/test'
import { reset, askAndWait, openDrawingPage, seedDrawing, MOCK } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request, { local: true }) })

test('本地首次打开直接设置，保存后提问，无登录与后台', async ({ page, request }) => {
  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await expect(page.getByTestId('regulations-status')).toHaveText('当前规范库：内部已校对，13 本中已有 13 本')
  await expect(page.getByTestId('invite-input')).toHaveCount(0)
  await expect(page.getByText('改回百炼时需要')).toBeVisible()
  for (const name of ['DeepSeek', '智谱']) await page.getByLabel(`${name} API Key`, { exact: true }).fill('sk-test-0000')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('已保存，无需重启')).toBeVisible()
  await expect(page.locator('input[type=password]')).toHaveCount(1)
  await page.getByRole('button', { name: '测试连接', exact: true }).click()
  await expect(page.getByText('连接成功', { exact: true })).toHaveCount(2)
  await page.getByTestId('acc-back').click()
  await askAndWait(page, '你好')
  await expect(page.getByTestId('logout')).toHaveCount(0)
  await expect(page.locator('a[href="/admin"]')).toHaveCount(0)
  expect((await request.get(`${MOCK}/api/admin/status`)).status()).toBe(404)
  await page.goto('/admin')
  await expect(page.getByText('本地模式没有管理后台')).toBeVisible()
})

test('设置页显示规范库来源、已有本数与缺本名称', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { regulations: {
    source: '本地生成', books_total: 13, books_ready: 2, missing: ['TEST-3'], missing_names: ['虚构丙规范'], grades: {},
  } } })
  await page.goto('/')
  await expect(page.getByTestId('regulations-status')).toHaveText('当前规范库：本地生成，13 本中已有 2 本；缺少：虚构丙规范')
})

test('缺 Key 时允许浏览，发送与上传提示设置', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await page.getByTestId('input').fill('你好')
  await expect(page.getByTestId('send')).toBeDisabled()
  await expect(page.getByText('请先在设置中填写 API Key', { exact: true })).toBeVisible()
  await openDrawingPage(page)
  await expect(page.getByText('请先在设置中填写 API Key', { exact: true })).toBeVisible()
  await expect(page.getByTestId('start-check')).toBeDisabled()
})

test('只要求当前配置需要的 Key，清除后立即恢复提示', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { keysRequired: ['qwen'] } })
  await page.goto('/')
  await expect(page.getByText(/当前配置不需要/)).toHaveCount(2)
  await page.getByLabel('百炼 API Key', { exact: true }).fill('sk-test-0000')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('已保存，无需重启')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await askAndWait(page, '你好')
  await page.getByTestId('open-settings').click()
  await page.getByRole('button', { name: '清除', exact: true }).click()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('已保存，无需重启')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await expect(page.getByText('请先在设置中填写 API Key', { exact: true })).toBeVisible()
})

test('手机设置单列且无水平溢出', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  const cards = await page.getByTestId('settings-provider').all()
  const bounds = await Promise.all(cards.map(card => card.boundingBox()))
  expect(bounds.every(Boolean)).toBeTruthy()
  expect(bounds[1]!.y).toBeGreaterThanOrEqual(bounds[0]!.y + bounds[0]!.height)
  expect(bounds[2]!.y).toBeGreaterThanOrEqual(bounds[1]!.y + bounds[1]!.height)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
  await expect(page.getByTestId('acc-back')).toBeVisible()
})

test('本地模式：左下角“本地版 · 设置”进入设置页，分区为 API Key 与项目管理（没有账号分区、没有个人中心）', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await expect(page.getByTestId('acc-badge')).toContainText('本地版')
  await expect(page.getByTestId('acc-tab-apikey')).toBeVisible()
  await expect(page.getByTestId('acc-tab-projects')).toBeVisible()
  await expect(page.getByTestId('acc-tab-account')).toHaveCount(0)
  await page.getByTestId('acc-tab-projects').click()
  await expect(page.getByTestId('acc-projects-empty')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await expect(page.getByTestId('sidebar')).toBeVisible()
  await expect(page.getByTestId('open-settings')).toContainText('本地版 · 设置')
  await expect(page.getByTestId('open-account')).toHaveCount(0)
  await page.getByTestId('open-settings').click()
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await page.evaluate(() => { location.hash = '#/account' })           // 本地模式没有个人中心：回到新窗口
  await expect(page.getByTestId('new-window')).toBeVisible()
})

test('本地版项目首页与结果页没有保留期与自动删除字样', async ({ page, request }) => {
  const task = await seedDrawing(request, { name: '本地图纸.dwg', status: 'done' })
  await request.post(`${MOCK}/__mock/project`, { data: {
    projects: [{ id: 'pa', name: '本地项目', info: {} }],
    windows: [{ id: 'wd1', kind: 'drawing', title: '本地图纸.dwg · 第 1 版', project_id: 'pa', drawing_task_id: task, updated: Date.now() / 1000 - 10 }],
  } })
  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await page.goto('/#/project/pa')
  await expect(page.getByTestId('project-home')).toBeVisible()
  await expect(page.getByTestId('ov-retention')).toHaveCount(0)
  await expect(page.getByTestId('project-home')).not.toContainText('保留')
  await expect(page.getByTestId('project-home')).not.toContainText('自动删除')
  await page.goto(`/#/drawing/${task}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('result-meta')).toContainText('处理耗时')
  await expect(page.getByTestId('expires')).toHaveCount(0)
  await expect(page.getByTestId('results-expire')).toHaveCount(0)
  await expect(page.getByTestId('no-auto-delete')).toHaveCount(0)
  await expect(page.getByTestId('drawing-result')).not.toContainText('保留')
  await expect(page.getByTestId('drawing-result')).not.toContainText('自动删除')
})
