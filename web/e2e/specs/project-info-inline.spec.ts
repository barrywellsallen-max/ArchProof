import { test, expect } from '@playwright/test'
import { login, reset, MOCK, seedDrawing } from '../helpers'
import path from 'node:path'
const shots = path.resolve('../eval/results/ui_screens_项目信息直接编辑_20261129_0200')
test.beforeEach(async ({ request, page }) => {
  await reset(request)
  await request.post(`${MOCK}/__mock/project`, { data: { projects: [{ id: 'inline', name: '格内编辑', info: { 建筑类型: '住宅', 层数: 18 } }], windows: [{ id: 'iw', project_id: 'inline', title: '规范检索' }] } })
  await login(page)
  await page.goto('/#/project/inline')
  await expect(page.getByTestId('ov-层数')).toContainText('18')
})
test('首页回车保存完整六字段与版本，刷新保持；失焦、清除、Esc 与未改值', async ({ page }) => {
  const requests: Record<string, unknown>[] = []
  page.on('request', r => { if (r.method() === 'PATCH' && r.url().endsWith('/api/projects/inline')) requests.push(r.postDataJSON()) })
  await page.screenshot({ path: path.join(shots, '首页_空字段.png') })
  const cell = page.getByTestId('ov-建筑高度'), input = page.getByLabel('建筑高度的值')
  await cell.getByRole('button').click(); await input.fill('54')
  await page.screenshot({ path: path.join(shots, '首页_输入中.png') })
  await input.press('Enter'); await expect(cell).toContainText('54 m')
  expect(requests).toHaveLength(1)
  expect(requests[0].info).toEqual({ 建筑类型: '住宅', 层数: 18, 建筑高度: '54', 用地性质: null, 所在地区: null, 耐火等级: null })
  expect(typeof requests[0].base_updated_at).toBe('number')
  await page.reload(); await expect(cell).toContainText('54 m')
  await page.screenshot({ path: path.join(shots, '首页_已填.png') })
  await cell.getByRole('button').click(); await input.press('Enter'); expect(requests).toHaveLength(1)
  await cell.getByRole('button').click(); await input.fill('99'); await input.press('Escape'); expect(requests).toHaveLength(1)
  await expect(cell).toContainText('54 m')
  await cell.getByRole('button').click(); await input.fill('55'); await page.getByTestId('ph-name').click(); await expect(cell).toContainText('55 m')
  await cell.getByRole('button').click(); await input.fill(''); await input.press('Enter'); await expect(cell).toContainText('—')
  expect((requests.at(-1)!.info as Record<string, unknown>).建筑高度).toBeNull()
  await expect(page.getByTestId('ov-建筑类型')).toContainText('住宅')
  await expect(page.getByTestId('ov-层数')).toContainText('18')
  await page.getByTestId('ph-window').click(); await page.getByTestId('proj-层数').getByRole('button').click(); await page.getByLabel('层数的值').fill('19'); await page.getByLabel('层数的值').press('Enter'); await expect(page.getByTestId('proj-层数')).toContainText('19')
  await page.screenshot({ path: path.join(shots, '窗口侧栏.png') })
})
test('网络失败保留输入并可重试', async ({ page }) => {
  const cell = page.getByTestId('ov-建筑高度'), input = page.getByLabel('建筑高度的值')
  await page.route('**/api/projects/inline', route => route.request().method() === 'PATCH' ? route.fulfill({ status: 500, json: { detail: '保存服务暂不可用' } }) : route.continue())
  await cell.getByRole('button').click(); await input.fill('56'); await input.press('Enter')
  await expect(cell.getByRole('alert')).toContainText('保存服务暂不可用'); await expect(input).toHaveValue('56')
  await page.unroute('**/api/projects/inline'); await input.press('Enter'); await expect(cell).toContainText('56 m')
})

test('数字字段无数字不提交，Esc保留原值；带单位规范化不误报', async ({ page, request }) => {
  await page.request.patch(`${MOCK}/api/projects/inline`, { data: { info: { 建筑高度: 54, 层数: 18 } } })
  await page.reload()
  const cell = page.getByTestId('ov-建筑高度'), input = page.getByLabel('建筑高度的值')
  let patches = 0
  page.on('request', r => { if (r.method() === 'PATCH') patches++ })
  await cell.getByRole('button').click(); await input.fill('abc'); await input.press('Enter')
  await expect(cell.getByRole('alert')).toHaveText('没有识别出有效的建筑高度，请填数字')
  await expect(input).toHaveValue('abc'); expect(patches).toBe(0)
  await input.press('Escape'); await expect(cell).toContainText('54 m')
  await page.reload(); await expect(cell).toContainText('54 m')
  // 模拟真实 PATCH 的数字规范化及基本字段响应。
  await page.route('**/api/projects/inline', async route => {
    if (route.request().method() !== 'PATCH') return route.continue()
    const body = route.request().postDataJSON(); body.info.建筑高度 = Number(String(body.info.建筑高度).match(/[0-9]+/)[0])
    const response = await route.fetch({ postData: JSON.stringify(body) }); await route.fulfill({ response })
  })
  for (const [draft, expected] of [['54米', '54 m'], ['56米', '56 m']]) {
    await cell.getByRole('button').click(); await input.fill(draft); await input.press('Enter')
    await expect(cell).toContainText(expected); await expect(cell.getByRole('alert')).toHaveCount(0)
  }
  await page.getByTestId('ph-window').click()
  await page.getByTestId('proj-层数').getByRole('button').click(); await page.getByLabel('层数的值').fill('十八'); await page.getByLabel('层数的值').press('Enter')
  await expect(page.getByTestId('proj-层数').getByRole('alert')).toHaveText('没有识别出有效的层数，请填数字')
  expect(patches).toBe(2)
})

test('共享项目成员保存基本字段响应后保留成员、角色、记忆及图纸', async ({ page, request }) => {
  const task = await seedDrawing(request, { name: '成员图纸.dwg', status: 'done' })
  await request.post(`${MOCK}/__mock/project`, { data: { projects: [{ id: 'inline', name: '格内编辑', info: { 层数: 18 } }], windows: [{ id: 'dw', project_id: 'inline', kind: 'drawing', title: '成员图纸.dwg', drawing_task_id: task }] } })
  await request.post(`${MOCK}/__mock/stage5`, { data: { projects: [{ project_id: 'inline', role: 'member', members: [{ username: 'zhang_s' }, { username: 'lin_arch' }] }] } })
  await request.post(`${MOCK}/__mock/memory`, { data: { memories: [{ project_id: 'inline', category: '项目事实', text: '标准层一梯两户' }] } })
  await page.reload()
  await expect(page.getByTestId('ov-members-count')).toHaveText('2 人')
  await expect(page.getByTestId('ov-members-manage')).toHaveText('查看成员')
  await expect(page.getByTestId('ov-mem-item')).toContainText('标准层一梯两户')
  await expect(page.getByTestId('ov-drawing')).toContainText('成员图纸.dwg')
  const before = await Promise.all(['ov-members', 'ov-mem', 'ov-dwg'].map(id => page.getByTestId(id).innerText()))
  await page.route('**/api/projects/inline', async route => {
    if (route.request().method() !== 'PATCH') return route.continue()
    const response = await route.fetch(); const d = await response.json()
    const { id, name, description, info, created_at, updated_at } = d
    await route.fulfill({ json: { id, name, description, info, created_at, updated_at } })
  })
  await page.getByTestId('ov-层数').getByRole('button').click(); await page.getByLabel('层数的值').fill('19'); await page.getByLabel('层数的值').press('Enter')
  await expect(page.getByTestId('ov-层数')).toContainText('19')
  expect(await Promise.all(['ov-members', 'ov-mem', 'ov-dwg'].map(id => page.getByTestId(id).innerText()))).toEqual(before)
  await expect(page.getByTestId('ph-shared')).toBeVisible()
})

test('首页共享项目冲突刷新到对方值', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/stale`, { data: { project: { by: 'wang_t', project_id: 'inline', info: { 建筑高度: 99, 层数: 18, 建筑类型: '住宅' } } } })
  await page.getByTestId('ov-建筑高度').getByRole('button').click(); await page.getByLabel('建筑高度的值').fill('82'); await page.getByLabel('建筑高度的值').press('Enter')
  await expect(page.getByTestId('stale-title')).toContainText('wang_t')
  await page.getByTestId('stale-refresh').click(); await expect(page.getByTestId('ov-建筑高度')).toContainText('99 m')
})
test('个人中心分界线跟随宣纸昼夜，宽屏竖线与手机横线', async ({ page }) => {
  await page.goto('/#/account'); await page.getByTestId('acc-tab-appearance').click()
  for (const width of [1440, 390]) for (const mode of ['日间', '夜间']) {
    await page.setViewportSize({ width, height: 900 }); await page.getByRole('button', { name: mode, exact: true }).click()
    const result = await page.evaluate(width => {
      const el = document.querySelector(width === 390 ? '.acc-nav' : '.acc-wrap')!
      const style = getComputedStyle(el, width === 390 ? '::after' : '::before')
      const probe = document.createElement('span'); probe.style.backgroundColor = 'var(--color-divider)'; el.append(probe)
      const color = getComputedStyle(probe).backgroundColor; probe.remove()
      return { color: style.backgroundColor, expected: color, size: width === 390 ? style.height : style.width, content: style.content, overflow: document.documentElement.scrollWidth > innerWidth }
    }, width)
    expect(result.color).toBe(result.expected); expect(result.size).toBe('1px'); expect(result.content).toBe('""'); expect(result.overflow).toBe(false)
    await page.screenshot({ path: path.join(shots, `个人中心_${width}_${mode}.png`) })
  }
})
test('首页390宽度输入没有横向滚动', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByTestId('ov-所在地区').getByRole('button').click(); await page.getByLabel('所在地区的值').fill('上海')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('本地设置页同样具有宣纸昼夜的竖线和横线', async ({ page, request }) => {
  await reset(request, { local: true }); await page.goto('/'); await page.reload(); await page.goto('/#/settings'); await page.getByTestId('acc-tab-appearance').click()
  for (const width of [1440, 390]) for (const mode of ['日间', '夜间']) {
    await page.setViewportSize({ width, height: 900 }); await page.getByRole('button', { name: mode, exact: true }).click()
    const result = await page.evaluate(width => {
      const el = document.querySelector(width === 390 ? '.acc-nav' : '.acc-wrap')!
      const style = getComputedStyle(el, width === 390 ? '::after' : '::before')
      const probe = document.createElement('span'); probe.style.backgroundColor = 'var(--color-divider)'; el.append(probe)
      const expected = getComputedStyle(probe).backgroundColor; probe.remove()
      return { color: style.backgroundColor, expected, size: width === 390 ? style.height : style.width }
    }, width)
    expect(result.color).toBe(result.expected); expect(result.size).toBe('1px')
  }
})
