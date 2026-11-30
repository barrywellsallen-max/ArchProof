// 规范依据与右侧"引用原文"面板去重（验收整改 7）
import { expect, test } from '@playwright/test'
import { ask, lastAnswer, login, reset } from '../helpers'

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await login(page)
})

test('右侧面板打开时：规范依据只列清单，不显示原文与"展开原文"；点击一条定位并高亮面板里的原文', async ({ page }) => {
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  const a = await lastAnswer(page)
  await expect(page.getByTestId('side-panel')).toBeVisible()
  const refs = a.getByTestId('refs')
  await expect(refs.locator('.ref')).toHaveCount(5)
  await expect(refs.getByTestId('toggle-refs')).toHaveCount(0)
  await expect(refs.getByTestId('quote')).toHaveCount(0)
  await expect(refs.getByTestId('figures')).toHaveCount(0)
  // 一行一条：编号、规范名、规范编号与条文号、PDF 页码、标签
  const row1 = refs.getByTestId('ref-c1')
  await expect(row1).toContainText('[c1]')
  await expect(row1).toContainText('《汽车库、修车库、停车场设计防火规范》')
  await expect(row1).toContainText('GB 50067-2014')
  await expect(row1).toContainText('第 4.2.1 条')
  await expect(row1).toContainText('PDF 第 11、12 页')
  await expect(row1).toContainText('原强制性条文已废止')
  // 点击清单中的一条：与点击要点里的编号一样，右侧面板定位并高亮对应原文
  await refs.getByTestId('ref-c3').click()
  await expect(page.getByTestId('cite-card-c3')).toHaveAttribute('data-active', '1')
  await expect(page.getByTestId('cite-card-c1')).toHaveAttribute('data-active', '0')
  await expect(a.getByTestId('chip-c3')).toHaveClass(/on/)
  await expect(page.getByTestId('cite-card-c3').getByTestId('quote')).toBeVisible()
})

test('含附录的条文在清单里带"含附录"标签', async ({ page }) => {
  await ask(page, '数据中心供配电有什么要求')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('ref-c1').getByTestId('tag-appendix')).toHaveText('含附录')
  await expect(a.getByTestId('ref-c7').getByTestId('tag-figure')).toHaveText('含附图')
})

test('右侧面板收起后：规范依据保留"展开原文"，展开后显示完整原文；再打开面板又只剩清单', async ({ page }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  const refs = a.getByTestId('refs')
  await page.getByTestId('collapse-side').click()
  await expect(page.getByTestId('side-panel')).toHaveCount(0)
  await expect(refs.getByTestId('toggle-refs')).toHaveText('展开原文')
  await refs.getByTestId('toggle-refs').click()
  await expect(refs.getByTestId('quote').first()).toBeVisible()
  await expect(refs.getByTestId('quote').first()).toContainText('新建住宅建筑电梯设置应符合下列规定')
  await expect(refs.getByTestId('toggle-refs')).toHaveText('收起原文')
  await page.getByTestId('expand-side').click()
  await expect(refs.getByTestId('toggle-refs')).toHaveCount(0)
  await expect(refs.getByTestId('quote')).toHaveCount(0)
})
