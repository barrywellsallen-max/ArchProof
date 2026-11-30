import { test, expect } from '@playwright/test'
import { reset, login, askAndWait, newChat } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request) })

test('缺少替代规范时显示说明且不渲染空引文', async ({ page }) => {
  await login(page)
  await askAndWait(page, '本地缺少替代规范')
  const card = page.getByTestId('replacement-card')
  await expect(card).toContainText('本地规范库未包含《虚构丙规范》（GB 90003-2099），原文请查阅该规范')
  await expect(card.locator('blockquote')).toHaveCount(0)
})

test('直查与列表按结构化字段显示机器识别提示及示例库说明', async ({ page }) => {
  await login(page)
  await askAndWait(page, '自建校验直查')
  await expect(page.getByTestId('verification-warning')).toContainText('PDF 第 7 页核对')
  await expect(page.getByTestId('library-notice').last()).toContainText('当前为示例规范库')
  await newChat(page)
  await askAndWait(page, '自建校验直查文字')
  await expect(page.getByTestId('verification-note').first()).toHaveText('本条文字由机器识别，未逐字校对')
  await expect(page.getByTestId('verification-warning')).toHaveCount(0)
  await newChat(page)
  await askAndWait(page, '自建校验列表')
  await expect(page.getByTestId('search-view').getByTestId('verification-note').first()).toBeVisible()
  await expect(page.getByTestId('library-notice').last()).toContainText('regulations/README.md')
})

test('问答正文引用与右侧引用面板都显示机器识别提示', async ({ page }) => {
  await login(page)
  await askAndWait(page, '自建校验问答')
  await expect(page.getByTestId('library-notice')).toContainText('第 1–3 章')
  await expect(page.getByTestId('ref-c1').locator('..').getByTestId('verification-note')).toHaveText('本条文字由机器识别，未逐字校对')
  await page.getByTestId('chip-c1').first().click()
  await expect(page.getByTestId('cite-card-c1').getByTestId('verification-note')).toHaveText('本条文字由机器识别，未逐字校对')
})

test('本地缺本明确说明未提供 PDF，在线页面不显示设置状态', async ({ page }) => {
  await login(page)
  await expect(page.getByTestId('regulations-status')).toHaveCount(0)
  await askAndWait(page, '本地缺本')
  const missing = page.getByTestId('clause-missing')
  await expect(missing).toContainText('未提供该规范的 PDF')
  await expect(missing).not.toContainText('未收录相关规范')
})
