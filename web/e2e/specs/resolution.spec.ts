// 反馈自愿，新建和切换均不拦截。
import { expect, test } from '@playwright/test'
import { MOCK, askAndWait, login, reset } from '../helpers'
test.beforeEach(async ({ page, request }) => { await reset(request); await login(page) })
test('未反馈直接新建和切换；旧对话仍可反馈', async ({ page, request }) => {
 await askAndWait(page, '电梯有什么要求')
 await expect(page.getByTestId('resolution-line')).toBeVisible()
 await page.getByTestId('new-chat').click()
 await expect(page.getByTestId('empty-hello')).toBeVisible()
 await askAndWait(page, '我在做一个18层住宅')
 await page.getByTestId('history-item').nth(1).getByRole('button').first().click()
 await expect(page.getByTestId('user-msg')).toHaveText('电梯有什么要求')
 expect((await (await request.get(`${MOCK}/__mock/state`)).json()).resolutions).toEqual([])
 await expect(page.getByTestId('resolution-line')).toHaveAttribute('data-value', '')
 await page.getByTestId('res-partial').click()
 await expect(page.getByTestId('res-partial')).toHaveAttribute('aria-pressed', 'true')
 await page.getByTestId('res-resolved').click()
 await page.reload()
 await page.getByTestId('history-item').nth(1).getByRole('button').first().click()
 await expect(page.getByTestId('res-resolved')).toHaveAttribute('aria-pressed', 'true')
})
test('接口：他人的会话 403、取值不合法 422、没有回答 409', async ({ page }) => {
  expect((await page.request.post('/api/session/others-session/resolution', { data: { value: 'resolved' } })).status()).toBe(403)
  expect((await page.request.post('/api/session/nobody/resolution', { data: { value: 'maybe' } })).status()).toBe(422)
  expect((await page.request.post('/api/session/nobody/resolution', { data: { value: 'resolved' } })).status()).toBe(409)
})
