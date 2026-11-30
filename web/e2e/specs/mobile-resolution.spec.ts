// 手机端自愿反馈。
import { expect, test } from '@playwright/test'
import { askAndWait, login, reset } from '../helpers'
test('手机端：直接新建并恢复未反馈对话', async ({ page, request }) => {
 await reset(request); await login(page); await askAndWait(page, '电梯有什么要求')
 for (const v of ['resolved', 'partial', 'unresolved', 'skipped']) expect((await page.getByTestId(`res-${v}`).boundingBox())!.height).toBeGreaterThanOrEqual(44)
 await page.getByTestId('open-drawer').click(); await page.getByTestId('new-chat').click()
 await expect(page.getByTestId('empty-hello')).toBeVisible()
 await page.getByTestId('open-drawer').click()
 await page.getByTestId('history-drawer').getByTestId('history-item').first().getByRole('button').first().click()
 await expect(page.getByTestId('resolution-line')).toHaveAttribute('data-value', '')
})
