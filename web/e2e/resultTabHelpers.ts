import { expect, type Page, type Locator } from '@playwright/test'

/** 从版本按钮打开菜单，验证选中项后关闭；保留原有版本切换断言。 */
export async function expectVersion(root: Page | Locator, text: string) {
  const current = root.locator('[data-testid^="revision-"][aria-selected="true"]')
  await expect(current).toHaveAttribute('aria-haspopup', 'menu')
  await expect(current).not.toBeDisabled()
  await current.click()
  await expect(root.locator('[data-testid="version-switch"] [aria-checked="true"]')).toContainText(text)
  await current.click()
  await expect(root.getByTestId('version-current')).toHaveCount(0)
}

export async function showRuleTab(page: Page) {
  if (await page.getByTestId('pill-rules').count()) await page.getByTestId('pill-rules').click()
  else await page.getByTestId('tab-rules').click()
}
