import { expect, test } from '@playwright/test'
import { ask, lastAnswer, login, reset, newChat, openHistory } from '../helpers'

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await login(page)
})

test('手机宽度（390）：没有横向滚动，点击引用编号从底部弹出原文', async ({ page }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('qa-answer')).toBeVisible()
  // 没有右侧面板，也没有横向滚动条
  await expect(page.getByTestId('side-panel')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)

  await a.locator('[data-testid^="chip-"]').first().tap()
  const sheet = page.getByTestId('cite-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet).toContainText('引用原文')
  await expect(sheet.getByTestId('quote')).toBeVisible()
  const box = (await sheet.boundingBox())!
  const vh = page.viewportSize()!.height
  expect(box.y + box.height).toBeGreaterThan(vh - 2)               // 贴着屏幕底部
  expect(box.y).toBeGreaterThan(vh * 0.2)                          // 没有铺满整个屏幕（最高约 72%）
  expect(box.width).toBeGreaterThanOrEqual(page.viewportSize()!.width - 1)

  await page.getByTestId('sheet-close').tap()
  await expect(sheet).toHaveCount(0)
  await a.locator('[data-testid^="chip-"]').first().tap()
  await expect(sheet).toBeVisible()
  await page.getByTestId('sheet-backdrop').tap({ position: { x: 190, y: 40 } })   // 点背景也能关闭
  await expect(sheet).toHaveCount(0)
})

test('手机宽度：顶部项目信息按钮展开项目信息，可填写；输入框与发送按钮可用', async ({ page }) => {
  await ask(page, '我在做一个18层住宅')
  await expect(page.getByTestId('proj-chip')).toContainText('住宅 · 18 层')
  await page.getByTestId('proj-chip').tap()
  const drop = page.getByTestId('proj-drop')
  await expect(drop).toBeVisible()
  await expect(drop.getByTestId('proj-层数')).toContainText('18')
  await drop.getByTestId('proj-所在地区').getByRole('button').tap()                      // 触屏没有悬停：填写按钮直接可见
  await page.getByLabel('所在地区的值').fill('上海')
  await page.locator('.proj-input').press('Enter')
  await expect(drop.getByTestId('proj-所在地区')).toContainText('上海')
  await page.getByTestId('proj-chip').tap()
  await expect(drop).toHaveCount(0)
  const send = page.getByTestId('send')
  expect((await send.boundingBox())!.height).toBeGreaterThanOrEqual(44)   // 触控区域不小于 44px
})

test('手机宽度：目录、废止提示与原表截图不撑破页面', async ({ page }) => {
  await ask(page, '建筑防火有哪些要求')
  await expect(page.getByTestId('outline')).toBeVisible()
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  await expect(page.getByTestId('dep-box')).toBeVisible()
  await page.getByTestId('dep-figure').first().scrollIntoViewIfNeeded()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  const w = (await page.getByTestId('dep-figure').first().boundingBox())!.width
  expect(w).toBeLessThanOrEqual(390)
})

test('手机端：规范依据保留"展开原文"（没有右侧面板），展开后显示完整原文', async ({ page }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  const refs = a.getByTestId('refs')
  await expect(refs.getByTestId('toggle-refs')).toHaveText('展开原文')
  await expect(refs.getByTestId('quote')).toHaveCount(0)
  await refs.getByTestId('toggle-refs').tap()
  await expect(refs.getByTestId('quote').first()).toContainText('新建住宅建筑电梯设置应符合下列规定')
})

test('手机端：左侧菜单按钮滑出左栏，切换窗口', async ({ page }) => {
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  await expect(page.getByTestId('dep-box')).toBeVisible()
  await newChat(page, true)
  await ask(page, '我在做一个18层住宅')
  await page.getByTestId('open-drawer').tap()
  const drawer = page.getByTestId('history-drawer')
  await expect(drawer).toBeVisible()
  const box = (await drawer.boundingBox())!
  expect(box.x).toBeLessThanOrEqual(1)                               // 从左侧滑出
  expect(box.width).toBeLessThan(390)
  const items = drawer.getByTestId('history-item')
  await expect(items).toHaveCount(2)
  await expect(items.first()).toHaveAttribute('aria-current', 'true')
  await openHistory(page, items.nth(1), true)               // 切到旧对话：抽屉关闭，内容恢复
  await expect(drawer).toHaveCount(0)
  await expect(page.getByTestId('user-msg')).toHaveText('汽车库和民用建筑的防火间距是多少')
  await expect(page.getByTestId('dep-box')).toBeVisible()
  // 删除窗口走右键菜单，触屏没有右键：阶段 2 只做 PC 端，手机端不测删除
  await page.getByTestId('open-drawer').tap()
  await expect(page.getByTestId('history-drawer').getByTestId('history-item')).toHaveCount(2)
  await page.getByTestId('drawer-backdrop').tap({ position: { x: 360, y: 400 } })
  await expect(page.getByTestId('history-drawer')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
