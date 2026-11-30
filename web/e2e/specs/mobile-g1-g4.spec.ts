// 手机端表单单列与规则弹层。
import { expect, test } from '@playwright/test'
import { login, reset, openDrawingPage } from '../helpers'
test('手机端：规则可展开，表单单列且无横向溢出', async ({ page, request }) => {
 await reset(request); await login(page); await openDrawingPage(page)
 await page.getByTestId('open-drawing-rules').click()
 await expect(page.getByTestId('rule-row')).toHaveCount(15)
 await page.getByTestId('rules-dialog').getByRole('button', { name: '关闭' }).click()
 expect(await page.locator('.premise-row').first().evaluate(e => getComputedStyle(e).gridTemplateColumns.split(' ').length)).toBe(1)
 expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
